(function () {
    'use strict';

    const PARENT_ORIGIN = window.location.origin;
    let currentMemoryFile = null;
    let currentMemoryFingerprint = null;
    let currentMemoryIdentityToken = null;
    let chatData = [];
    let currentCatName = '';
    let memoryFileRequestId = 0;
    let memorySaveRequestId = 0;
    let memoryEditRevision = 0;
    const memoryToggleSettings = [
        { id: 'review', endpoint: '/api/memory/review_config', enabled: null, phase: 'idle', saveFailed: false },
        { id: 'strong-memory', endpoint: '/api/memory/powerful_memory_config', enabled: null, phase: 'idle', saveFailed: false }
    ];
    const MEMORY_TOGGLE_REQUEST_TIMEOUT_MS = 30000;
    let memorySaveInFlight = null;
    let memoryRowExitInProgress = false;
    let memoryRowExitTimer = 0;
    let memoryRowExitOperationId = 0;
    const memoryRowAnimations = new Set();
    const memoryChatRowKeys = new WeakMap();
    let memoryChatRowKeySequence = 0;
    let memorySaveStatusTimer = 0;
    let memorySaveStatusHideTimer = 0;
    let memoryHasUnsavedChanges = false;
    // Read by the opener's terminal-control handover check (app-terminal-control.js).
    Object.defineProperty(window, '_memoryHasUnsavedChanges', { get: () => memoryHasUnsavedChanges });
    try {
        if (typeof BroadcastChannel !== 'undefined') {
            const recentMemoryChannel = new BroadcastChannel('neko_page_channel');
            recentMemoryChannel.onmessage = function (event) {
                const data = event.data;
                if (data && data.action === 'recent_memory_changed' && data.catgirl_name === currentCatName
                        && !memoryHasUnsavedChanges && !memorySaveInFlight && !memoryRowExitInProgress
                        && !window._memoryImportInProgress) {
                    // 正开着一处在改、还没敲字：等他收了手再读，不把输入框换没
                    if (recentEdit || recentMemoEdit) recentRefreshDue = true;
                    else refreshImportedMemoryView(currentCatName).catch(function () {});
                }
            };
            window.addEventListener('pagehide', function (event) {
                if (!event.persisted) recentMemoryChannel.close();
            });
        }
    } catch (error) {
        console.warn('[MemoryBrowser] Recent-memory refresh channel unavailable', error);
    }
    let pendingMemorySelection = null;
    let pendingMemoryClose = false;
    let pendingMemoryRefresh = false;
    let memoryUnsavedSwitchRestoreFocus = null;
    let memoryUnsavedSwitchPositionFrame = 0;
    let memoryUnsavedSwitchBusy = false;
    let memoryUnsavedSwitchSaveError = '';
    let memoryUnloadPromptSuppressed = false;
    let memoryUnloadPromptSuppressionTimer = 0;
    const MEMORY_ROW_EXIT_MS = 160;
    const MEMORY_ROW_REFLOW_MS = 240;
    const MEMORY_ROW_EXIT_STAGGER_MS = 40;
    const MEMORY_ROW_EXIT_MAX_STAGGER_MS = 400;
    const MEMORY_ROW_EXIT_FALLBACK_MS = 260;
    let storageLocationState = {
        bootstrap: null,
        blockingReason: '',
        loadFailed: false,
        limited: false
    };
    let storagePreflightState = null;
    let storagePreflightBusy = false;
    let storageLocationModalOpener = null;
    // 「更改存储位置」弹窗这一次打开的记号，关掉就换新的：预检还在路上时关掉弹窗，回来的结果不再往下走到重启
    let storageLocationSession = {};
    // 重启的请求已经发出去、还没回话：这一小会儿取消不了，弹窗也就关不掉
    let storageRestartRequested = false;
    // 等过了这么久还没回话（后端在等别的存储操作收尾），弹窗就放开让人关。请求不作废：回话再晚也照样往下走
    const STORAGE_RESTART_PATIENCE_MS = 60000;
    // 请求还在路上，不管弹窗放没放开：这时不再发第二个
    let storageRestartInFlight = false;
    const STORAGE_APP_FOLDER_NAME = 'N.E.K.O';
    // 角色列表在任何宽度下都是「点她的名字弹出」；模板把这个条件设成了永远成立。
    // 原来窗口够宽时的常驻角色栏、收起它、碰左缘浮出那一套已经退役。
    const MEMORY_ROLE_COMPACT_MEDIA_QUERY = window.__memoryRoleCompactMediaQuery || 'all';
    const memoryRoleCompactMediaQuery = window.matchMedia
        ? window.matchMedia(MEMORY_ROLE_COMPACT_MEDIA_QUERY)
        : null;
    let memoryRolePanelPositionFrame = 0;
    let memoryRolePanelResizeObserver = null;
    let memoryRolePanelTop = '';
    let memoryRolePanelLeft = '';
    let memoryFloatingPanelTop = '';
    // 角色浮层离名字按钮下沿、离窗口边多远；五个浮动面板的顶边离页头下沿多远
    const MEMORY_ROLE_PANEL_GAP = 8;
    const MEMORY_ROLE_PANEL_EDGE = 12;
    const MEMORY_FLOATING_PANEL_GAP = 12;
    let memoryRolePanelInitialized = false;
    // 她的图：先问哪些角色设了卡面，名单里有的才去取，免得没设卡面的角色每次都报一条 404
    const MEMORY_HER_CARD_FACES_URL = '/api/characters/card-faces';
    // 页面打开以后这么久还没有选中任何角色，小圆像就按「没有图」画
    const MEMORY_HER_FACE_EMPTY_AFTER_MS = 600;
    // 小圆像换图：新图淡入完的事件一直没来时，过这么久也把下面的旧图拿掉
    const MEMORY_HER_FACE_SETTLE_AFTER_MS = 800;
    let memoryHerCardFaces = null;
    let memoryHerFaceToken = 0;
    let memoryRoleListRequestId = 0;
    const MEMORY_AUXILIARY_PANEL_NAMES = ['settings', 'guide', 'import', 'insights', 'visit'];
    let activeMemoryAuxiliaryPanel = '';
    let memoryAuxiliaryPanelOpener = null;
    let repetitionInsightsReport = null;
    let repetitionInsightsBusy = false;
    let repetitionInsightsRequestId = 0;
    let repetitionInsightsStatus = null;
    let repetitionInsightsLanguageTouched = false;
    const repetitionInsightsIgnored = new Set();
    // 检查的时候控件全禁用，原来停在上面的焦点先记着，做完放回去
    let repetitionInsightsHeldFocus = null;
    // 藏着的原生下拉（存值的地方）→ 界面上的那一个
    const repetitionInsightsSelects = new Map();
    const REPETITION_INSIGHTS_SELECT_LABELS = {
        'memory-insights-character-select': 'memory.repetitionInsightsCharacter',
        'memory-insights-language': 'memory.repetitionInsightsLanguage',
        'memory-insights-limit': 'memory.repetitionInsightsRange',
        'memory-insights-coverage-filter': 'memory.repetitionInsightsCoverageFilter',
        'memory-insights-effect-filter': 'memory.repetitionInsightsEffectFilter'
    };
    // 藏着的原生下拉 → 说明它的那一行字。检查过以后那行字收起来了，读屏走到下拉上还念得到
    const REPETITION_INSIGHTS_SELECT_HELP = {
        'memory-insights-language': 'memory-insights-language-help'
    };
    let memoryExportLogsBusy = false;
    let memoryExportLogsStatusTimer = 0;
    const MEMORY_EXPORT_LOGS_SUCCESS_MS = 2600;
    const MEMORY_EXPORT_LOGS_ERROR_MS = 5200;
    // 单一来源：app-storage-location.js 在 memory_browser.html 里先于本文件加载并把常量
    // 挂到 window.appStorageLocation 上；这里直接复用，避免两份字面量随时间漂移。
    const STORAGE_RESTART_MESSAGE_TYPE = (window.appStorageLocation && window.appStorageLocation.STORAGE_RESTART_MESSAGE_TYPE)
        || 'storage_location_restart_initiated';
    const STORAGE_RESTART_CHANNEL = (window.appStorageLocation && window.appStorageLocation.STORAGE_RESTART_CHANNEL)
        || 'neko_storage_location_channel';
    const STORAGE_RESTART_SENDER_ID = window.__nekoStorageLocationPageId || (
        'memory-browser-' + Date.now() + '-' + Math.random().toString(36).slice(2)
    );

    const STORAGE_BLOCKING_STATUS_KEYS = {
        selection_required: 'memory.storageSelectionRequired',
        migration_pending: 'memory.storageMigrationPending',
        recovery_required: 'memory.storageRecoveryRequired'
    };

    // selection_required / recovery_required 这两种阻断态本身就需要用户在存储管理弹窗里
    // 完成确认或重连。如果这里也禁用入口就会变成死锁：主内容被 limited-mode 挡着、
    // 但唯一能解锁的按钮也按不动。
    const RECOVERABLE_STORAGE_BLOCKING_REASONS = new Set([
        'selection_required',
        'recovery_required'
    ]);

    // ── 两个大窗（串门记忆、重复表达）共用的小零件 ──────────────────────────────────────
    // 大窗就是五个浮动面板里的两个：开关、遮罩、关闭键、Tab 循环和焦点归还都归面板共用的那一套。
    // 这里只管窗里面：左栏目录换页、重画时留住焦点、左栏底下浮起来的小张、她的小圆像、空着时的样子。
    // 「口癖压制」「已放行」两页的内容在 memory_habitual_phrases.js，经 window.nekoMemorySheet 用同一套。
    const MEMORY_SHEET_NARROW_QUERY = '(max-width: 1079px)';
    const MEMORY_SHEET_ICONS = {
        flag: ['M7 20.5V3.8', 'M7 4.6l10.2 3.9L7 12.4'],
        next: ['m9 6 6 6-6 6']
    };

    function memorySheetElement(tag, className, text) {
        const el = document.createElement(tag);
        if (className) el.className = className;
        if (text !== undefined && text !== null) el.textContent = String(text);
        return el;
    }

    function memorySheetIcon(name) {
        const ns = 'http://www.w3.org/2000/svg';
        const svg = document.createElementNS(ns, 'svg');
        svg.setAttribute('viewBox', '0 0 24 24');
        svg.setAttribute('class', 'nk-icon nk-icon--sm');
        svg.setAttribute('aria-hidden', 'true');
        MEMORY_SHEET_ICONS[name].forEach(function (d) {
            const path = document.createElementNS(ns, 'path');
            path.setAttribute('d', d);
            svg.appendChild(path);
        });
        return svg;
    }

    function memorySheetButton(variant, label, focusKey, onClick) {
        const button = window.NekoUI.createButton({ variant: variant, size: 'sm', label: label, onClick: onClick });
        button.dataset.sheetFocus = focusKey;
        return button;
    }

    // 秒数写成这个语言里的日子、时刻。fields 是要写哪几样（toLocaleString 的那些键）；今年的不写年份。
    function formatMemorySheetTime(seconds, fields) {
        if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds <= 0) return '';
        const date = new Date(seconds > 1e12 ? seconds : seconds * 1000);
        if (Number.isNaN(date.getTime())) return '';
        const shown = Object.assign({}, fields);
        if (shown.month && date.getFullYear() !== new Date().getFullYear()) shown.year = 'numeric';
        try {
            return date.toLocaleString((window.i18n && window.i18n.language) || undefined, shown);
        } catch (_) {
            return date.toISOString().slice(0, shown.hour ? 16 : 10).replace('T', ' ');
        }
    }

    // 按 data-sheet-focus 找一样现在能停的东西。正在淡出的小张还画着，里面的不算
    function findMemorySheetFocus(root, key) {
        return Array.from(root.querySelectorAll('[data-sheet-focus]')).find(function (node) {
            return (!key || node.dataset.sheetFocus === key) && !node.disabled && !node.closest('[inert]')
                && node.getClientRects().length > 0;
        }) || null;
    }

    function focusMemorySheet(root, key) {
        const target = findMemorySheetFocus(root, key);
        if (target) target.focus({ preventScroll: true });
        return Boolean(target);
    }

    // 重画一块（block 是那一页滚动的那一层）：里面有焦点就放回同一样东西上，滚到的地方、光标的位置也留着。
    // 原来那样东西没了：先给展开着的那一行，再给第一样能停的，都没有就落在这一块自己身上，不掉回页面顶上。
    // onGone：第一样能停的是一颗「一按就动到别人」的按钮时给，没了的由它另外安排去处。
    function repaintMemorySheet(block, paint, onGone) {
        const active = document.activeElement;
        const inside = Boolean(active && active !== document.body && block.contains(active));
        const holder = inside ? active.closest('[data-sheet-focus]') : null;
        const key = holder && block.contains(holder) ? holder.dataset.sheetFocus : '';
        const caret = inside && active.matches('textarea') ? [active.selectionStart, active.selectionEnd] : null;
        const top = block.scrollTop;
        paint();
        block.scrollTop = top;
        if (!inside || block.contains(document.activeElement)) return;
        const current = block.querySelector('.is-current');
        const again = (key && findMemorySheetFocus(block, key)) || (current && findMemorySheetFocus(current));
        if (!again && key && onGone) {
            onGone();
            return;
        }
        const target = again || findMemorySheetFocus(block) || block;
        target.focus({ preventScroll: true });
        if (caret && target.matches('textarea')) target.setSelectionRange(caret[0], caret[1]);
    }

    // 她的小圆像加一句话。图和页头下面那一条的小圆像问的是同一处；没有图是一颗星
    function renderMemorySheetSay(name, text) {
        const row = memorySheetElement('div', 'memory-sheet-say');
        const face = memorySheetElement('span', 'memory-sheet-face');
        face.setAttribute('aria-hidden', 'true');
        face.appendChild(memorySheetElement('i', 'nk-star'));
        Promise.resolve(name ? window.nekoMemoryHer.image(name) : null).then(function (url) {
            if (!url) return;
            const img = new Image();
            img.alt = '';
            img.draggable = false;
            img.addEventListener('load', function () { face.classList.add('has-image'); });
            img.src = url;
            face.appendChild(img);
        }).catch(function () {
            // 取不到图就留着那颗星
        });
        row.appendChild(face);
        row.appendChild(memorySheetElement('span', 'nk-bubble', text));
        return row;
    }

    // 清单空着时这一块写什么。给了 title 或 say 是一整屏（大字、她的一句话、一句小字），只有 note 是一行字。
    // options 为空就收起来。action：{ label, onClick }，后面跟一颗「重试」这样的按钮。
    function fillMemorySheetBlank(host, options) {
        host.textContent = '';
        host.hidden = !options;
        if (!options) return;
        host.classList.toggle('is-line', !options.title && !options.say);
        if (options.title) host.appendChild(memorySheetElement('h5', '', options.title));
        if (options.say) host.appendChild(renderMemorySheetSay(options.name, options.say));
        if (options.note) {
            const note = memorySheetElement('p', 'memory-sheet-hint', options.note);
            if (options.tone) note.classList.add('is-' + options.tone);
            host.appendChild(note);
        }
        if (options.action) {
            host.appendChild(memorySheetButton('secondary', options.action.label, 'blank-action', options.action.onClick));
        }
    }

    // 一个大窗里面的开关。options.onToc(页名)：点了目录里的一项（不给就直接换过去）；
    // options.onEscape()：按 Esc 时窗里自己先收一层，收了就返回 true，没得收再轮到关窗。
    function initMemorySheet(name, options) {
        const settings = options || {};
        const panel = getMemoryAuxiliaryPanel(name);
        const pages = Array.from(panel.querySelectorAll('[data-sheet-page]'));
        const tocs = Array.from(panel.querySelectorAll('[data-sheet-toc]'));
        const first = tocs[0].dataset.sheetToc;
        const offsets = new Map();
        let current = first;
        let openPop = null;

        const scrollerOf = function (page) {
            return panel.querySelector('[data-sheet-page="' + page + '"][data-sheet-scroll], [data-sheet-page="'
                + page + '"] [data-sheet-scroll]');
        };

        // 换一页：每一页都一直在，只换露哪一页，滚到哪、展开了谁都还在。新的一页只动不透明度地进来
        const show = function (page, toc) {
            if (page !== current) {
                offsets.set(current, scrollerOf(current).scrollTop);
                current = page;
                pages.forEach(function (node) { node.hidden = node.dataset.sheetPage !== page; });
                scrollerOf(page).scrollTop = offsets.get(page) || 0;
                const arriving = pages.filter(function (node) { return !node.hidden; });
                arriving.forEach(function (node) { node.classList.add('is-arriving'); });
                void panel.offsetWidth;
                arriving.forEach(function (node) { node.classList.remove('is-arriving'); });
            }
            tocs.forEach(function (node) {
                if (node.dataset.sheetToc === (toc || page)) {
                    node.setAttribute('aria-current', 'true');
                    // 窗口窄时目录是一行，长的语言放不下会横着滚
                    node.scrollIntoView({ block: 'nearest', inline: 'nearest' });
                } else {
                    node.removeAttribute('aria-current');
                }
            });
        };

        const closePop = function (returnFocus) {
            if (!openPop) return;
            const closing = openPop;
            openPop = null;
            closing.trigger.setAttribute('aria-expanded', 'false');
            closing.pop.inert = true;
            window.NekoUI.playLeave(closing.pop, function () {
                closing.pop.hidden = true;
                closing.pop.classList.remove('nk-surface-leave');
            });
            if (returnFocus) closing.trigger.focus({ preventScroll: true });
            if (closing.onClose) closing.onClose();
        };

        // 从左栏底下浮起来的小张：说明、清除全部的确认。一次只开一张，点外面、按 Esc 收起
        const showPop = function (trigger, pop, onClose) {
            closePop(false);
            if (typeof pop._nekoLeaveCancel === 'function') pop._nekoLeaveCancel();
            pop.inert = false;
            pop.hidden = false;
            trigger.setAttribute('aria-expanded', 'true');
            openPop = { trigger: trigger, pop: pop, onClose: onClose || null };
            pop.scrollIntoView({ block: 'nearest' });
        };

        tocs.forEach(function (node) {
            node.addEventListener('click', function () {
                const page = node.dataset.sheetToc;
                if (settings.onToc) settings.onToc(page);
                else show(page);
            });
        });
        panel.querySelectorAll('[data-sheet-pop]').forEach(function (trigger) {
            const pop = document.getElementById(trigger.dataset.sheetPop);
            trigger.addEventListener('click', function () {
                if (openPop && openPop.pop === pop) closePop(false);
                else showPop(trigger, pop);
            });
        });
        document.addEventListener('pointerdown', function (event) {
            if (openPop && !openPop.pop.contains(event.target) && !openPop.trigger.contains(event.target)) closePop(false);
        }, true);
        panel.addEventListener('keydown', function (event) {
            if (event.key !== 'Escape' || event.defaultPrevented) return;
            if (openPop) closePop(true);
            else if (!settings.onEscape || !settings.onEscape()) return;
            event.preventDefault();
            event.stopPropagation();
        });

        // 窗口窄时左栏收成一行，底下那几样挪到第一页的末尾
        const foot = panel.querySelector('.memory-sheet-foot');
        const narrow = window.matchMedia(MEMORY_SHEET_NARROW_QUERY);
        const placeFoot = function () {
            const home = narrow.matches ? scrollerOf(first) : panel.querySelector('.memory-sheet-rail');
            if (foot.parentElement !== home) home.appendChild(foot);
        };
        narrow.addEventListener('change', placeFoot);
        placeFoot();

        return {
            panel: panel,
            page: function () { return current; },
            scroller: scrollerOf,
            show: show,
            // 重新打开这个窗：回到第一页的顶上，浮着的小张收掉
            reset: function () {
                closePop(false);
                offsets.clear();
                show(first);
                scrollerOf(first).scrollTop = 0;
            },
            showPop: showPop,
            closePop: closePop,
            popOpen: function (pop) { return Boolean(openPop && openPop.pop === pop); }
        };
    }

    window.nekoMemorySheet = {
        element: memorySheetElement,
        button: memorySheetButton,
        time: formatMemorySheetTime,
        repaint: repaintMemorySheet,
        focus: focusMemorySheet
    };

    // ── 串门记忆面板（docs/design/visit-infrastructure.md §5 PR-15、§3.7.5~3.7.7）──────────
    // 界面只显示 display_name 与 6 位短码（short_id / peer_short_code）。完整 peer_uid 只留在内存里
    // 的行对象上，作为「清除这个人 / 拉黑」请求体的参数，不写进任何可见文本、title、aria-* 或 data-*。
    // 所有动态文本一律 textContent 写入。只清本机；不做记忆查看 / 编辑 / 回滚（一期一会）。
    const VISIT_PEERS_URL = '/api/visit/memory/peers';
    const VISIT_FORGET_URL = '/api/visit/memory/forget';
    const VISIT_FORGET_ALL_URL = '/api/visit/memory/forget_all';
    const VISIT_DISCARD_UNREADABLE_URL = '/api/visit/memory/forget/discard_unreadable';
    const VISIT_FORGET_RECORD_UNREADABLE = 'forget_record_unreadable';
    const VISIT_BLOCK_URL = '/api/visit/contacts/block';
    const VISIT_HISTORY_URL = '/api/visit/history';
    const VISIT_REPORT_URL = '/api/visit/report';
    const VISIT_REPORT_REASONS = ['harassment', 'sexual', 'privacy', 'spam', 'other'];
    const VISIT_REPORT_NOTE_MAX_CHARS = 500;
    let visitSheet = null;
    const visitMemoryState = {
        catgirl: '',
        peers: [],
        peersPhase: 'idle',
        peersError: '',
        peersRequestId: 0,
        // 「串过门的人」里展开着的那一位（就是 peers 里的那个对象）
        openPeer: null,
        // 这一次重画是刚点开的：展开的那一块落下来一次。重取数据引起的重画不重播
        entering: false,
        busy: false,
        // 处理中按钮全禁用，原来停在上面的焦点先记着，做完放回去。null 是没记着
        heldFocus: null,
        pendingAction: null,
        history: [],
        historyCursor: '',
        historyPhase: 'idle',
        historyError: '',
        historyRequestId: 0,
        reportOpenFor: '',
        reportStates: new Map(),
        reportMessages: new Map(),
        // 举报表单草稿（按场次）：提交失败后重建表单时回填，成功 / 排队 / 取消时丢掉
        reportDrafts: new Map(),
        // 正在提交的举报（按场次）：期间表单被重建（刷新列表等）也不能再提交一次
        reportInFlight: new Set(),
        details: null,
        detailsRequestId: 0
    };
    let visitCsrfToken = '';
    // 焦点认人，不认第几行：少了一个人，后面的行都往前挪。编号只在这一页里有用，完整的 peer_uid 不写到页面上
    const visitPeerNumbers = new Map();

    function visitPeerFocusKey(peer) {
        if (!visitPeerNumbers.has(peer.peer_uid)) visitPeerNumbers.set(peer.peer_uid, visitPeerNumbers.size + 1);
        return String(visitPeerNumbers.get(peer.peer_uid));
    }

    function visitText(key, fallback, options) {
        return translate('memory.visit.' + key, fallback, options);
    }

    function formatVisitDay(ts) {
        return formatMemorySheetTime(ts, { month: 'short', day: 'numeric' });
    }

    function formatVisitDateTime(ts) {
        return formatMemorySheetTime(ts, {
            month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
        });
    }

    function visitCount(value) {
        return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? Math.floor(value) : 0;
    }

    function setVisitStatus(id, text, tone) {
        const el = document.getElementById(id);
        if (!el) return;
        el.textContent = text || '';
        el.classList.toggle('is-error', tone === 'error');
        el.classList.toggle('is-success', tone === 'success');
    }

    function createVisitElement(tag, className, text) {
        const el = document.createElement(tag);
        if (className) el.className = className;
        if (text !== undefined && text !== null) el.textContent = String(text);
        return el;
    }

    // CSRF token 与 voice_identity.js / app-prompt-shared.js 同一来源：page_config 的
    // autostart_csrf_token。/api/visit/* 的读写端点都过 local_guard.http_denied →
    // _validate_local_mutation_request，GET 也要带 X-CSRF-Token 头。
    async function loadVisitCsrfToken() {
        const response = await fetch('/api/config/page_config', {
            cache: 'no-store',
            credentials: 'same-origin'
        });
        if (!response.ok) throw new Error('page_config_unavailable');
        const payload = await response.json();
        visitCsrfToken = payload && typeof payload.autostart_csrf_token === 'string'
            ? payload.autostart_csrf_token
            : '';
        return visitCsrfToken;
    }

    async function visitRequest(url, options) {
        const config = options || {};
        async function sendOnce() {
            if (!visitCsrfToken) await loadVisitCsrfToken();
            const headers = { 'X-CSRF-Token': visitCsrfToken };
            const init = {
                method: config.method || 'GET',
                headers: headers,
                cache: 'no-store',
                credentials: 'same-origin'
            };
            if (config.body !== undefined) {
                headers['Content-Type'] = 'application/json';
                init.body = JSON.stringify(config.body);
            }
            const response = await fetch(url, init);
            let payload = null;
            try {
                payload = await response.json();
            } catch (_) {
                payload = null;
            }
            return {
                status: response.status,
                payload: payload && typeof payload === 'object' && !Array.isArray(payload) ? payload : {}
            };
        }
        let result = await sendOnce();
        if (result.status === 403 && result.payload.error_code === 'csrf_validation_failed') {
            // token 过期（后端重启换了 token）：重新取一次再试一次
            visitCsrfToken = '';
            result = await sendOnce();
        }
        return result;
    }

    function visitResultCode(result) {
        const payload = result && result.payload ? result.payload : {};
        if (typeof payload.code === 'string') return payload.code;
        if (typeof payload.error_code === 'string') return payload.error_code;
        return '';
    }

    function visitErrorText(result) {
        if (!result) {
            return visitText('errorNetwork', '连接本机服务失败，请稍后重试');
        }
        const code = visitResultCode(result);
        if (isVisitForgetRecordUnreadable(result)) {
            // 读不出的清除记录挡住了清除：重试永远失败，出口是丢弃它（见 showVisitDiscardEntry）
            return visitText('errorForgetRecordUnreadable',
                '有一份损坏的清除记录挡住了清除，重试也不会成功。可以先丢弃这份损坏记录，再重新清除。');
        }
        if (code === 'visit_active') {
            return visitText('errorVisitActive', '正在串门中，请先结束这场串门再操作');
        }
        if (code === 'VISIT_LOGIN_REQUIRED') {
            return visitText('errorLoginRequired', '请先登录社区账号');
        }
        if (code === 'forget_pending') {
            return visitText('errorForgetPending', '清除已经开始但还没全部完成，稍后会自动补完；也可以稍后再试一次');
        }
        if (code === 'blocklist_unavailable') {
            return visitText('errorBlocklistUnavailable', '黑名单暂时读写不了，请稍后重试');
        }
        if (code === 'servers_unreachable') {
            return visitText('errorServersUnreachable', '暂时连不上串门服务器，请稍后重试');
        }
        if (code === 'unknown_catgirl') {
            return visitText('errorUnknownCatgirl', '找不到这个角色，请刷新后重试');
        }
        if (code === 'not_participant') {
            return visitText('errorNotParticipant', '当前社区账号不是这一场的参与者，无法查看');
        }
        if (code === 'unknown_visit') {
            return visitText('errorUnknownVisit', '服务器上找不到这一场（可能已过保留期）');
        }
        if (result.status === 503) {
            // 503 {retry:true}：记忆服务 / 信赖池还没加载好（fail closed）
            return visitText('errorRetryLater', '记忆服务暂时不可用（可能还在加载），请稍后重试');
        }
        if (result.status === 403) {
            return visitText('errorForbidden', '请求没有通过本机校验：串门记忆只能在这台电脑上打开的页面里管理。请刷新页面后重试。');
        }
        return visitText('errorGeneric', '操作失败，请稍后重试');
    }

    function isVisitForgetRecordUnreadable(result) {
        return !!(result && result.payload && result.payload.reason === VISIT_FORGET_RECORD_UNREADABLE);
    }

    function showVisitDiscardEntry(show) {
        const button = document.getElementById('memory-visit-discard-unreadable');
        if (button) button.hidden = !show;
    }

    function visitPeerLabel(peer) {
        const rawName = peer && typeof peer.display_name === 'string' ? peer.display_name.trim() : '';
        const code = peer && typeof peer.short_id === 'string' ? peer.short_id : '';
        return { name: rawName || visitText('speakerPeerCat', '对方猫娘'), code: code };
    }

    function visitPeerCatGroups(peer) {
        // 按 pair 分组，组内按对方猫娘去重
        const groups = [];
        const byPair = new Map();
        (Array.isArray(peer && peer.chars) ? peer.chars : []).forEach(function (row) {
            if (!row || typeof row !== 'object') return;
            const pairKey = typeof row.pair_id === 'string' ? row.pair_id : '';
            let group = byPair.get(pairKey);
            if (!group) {
                group = { cats: [] };
                byPair.set(pairKey, group);
                groups.push(group);
            }
            group.cats.push(row);
        });
        return groups;
    }

    function visitPeerCatCount(peer) {
        const seen = new Set();
        (Array.isArray(peer && peer.chars) ? peer.chars : []).forEach(function (row) {
            if (row && typeof row.peer_char_id === 'string' && row.peer_char_id) seen.add(row.peer_char_id);
        });
        return seen.size;
    }

    function setVisitBusy(busy) {
        visitMemoryState.busy = !!busy;
        const panel = document.getElementById('memory-visit-panel');
        if (!panel) return;
        const active = document.activeElement;
        // 停着焦点的按钮一禁用，焦点就掉到页面上了：先挪到面板自己身上，做完再放回原来那一颗
        if (visitMemoryState.busy && visitMemoryState.heldFocus === null
            && panel.contains(active) && active.classList.contains('memory-visit-mutation')) {
            visitMemoryState.heldFocus = active.dataset.sheetFocus || '';
            panel.focus({ preventScroll: true });
        }
        panel.querySelectorAll('.memory-visit-mutation').forEach(function (button) {
            button.disabled = visitMemoryState.busy;
        });
        if (!visitMemoryState.busy && visitMemoryState.heldFocus !== null) {
            const key = visitMemoryState.heldFocus;
            visitMemoryState.heldFocus = null;
            if (document.activeElement === panel || document.activeElement === document.body) {
                if (!focusMemorySheet(panel, key)) focusVisitToc();
            }
        }
    }

    // 没有更近的去处时，焦点给目录里当前那一项
    function focusVisitToc() {
        const toc = document.querySelector('#memory-visit-panel [data-sheet-toc][aria-current="true"]');
        if (toc) toc.focus({ preventScroll: true });
    }

    // ── 串过门的人 / 黑名单 ──

    async function loadVisitPeers() {
        const catgirl = currentCatName || '';
        const requestId = ++visitMemoryState.peersRequestId;
        // 还是这一位：手上的名单留着，等新的到了再换，不整块消失再回来。换了人才清空
        if (catgirl !== visitMemoryState.catgirl) {
            visitMemoryState.peers = [];
            visitMemoryState.openPeer = null;
        }
        visitMemoryState.catgirl = catgirl;
        visitMemoryState.peersError = '';
        visitMemoryState.peersPhase = catgirl ? 'loading' : 'idle';
        renderVisitPeers();
        if (!catgirl) return;
        let result = null;
        try {
            result = await visitRequest(VISIT_PEERS_URL + '?catgirl=' + encodeURIComponent(catgirl));
        } catch (error) {
            console.warn('[MemoryBrowser] visit peers request failed:', error);
        }
        if (requestId !== visitMemoryState.peersRequestId) return;
        if (result && result.status === 200 && Array.isArray(result.payload.peers)) {
            // 按社区账号分区由后端做：未登录社区账号时后端返回空列表
            const peers = result.payload.peers.filter(function (peer) {
                return peer && typeof peer === 'object' && typeof peer.peer_uid === 'string' && peer.peer_uid;
            });
            // 展开着的、正等确认的那一位换成新名单里的同一个人；名单里没有他了就收起来
            const renewed = function (peer) {
                return (peer && peers.find(function (next) { return next.peer_uid === peer.peer_uid; })) || null;
            };
            visitMemoryState.openPeer = renewed(visitMemoryState.openPeer);
            if (visitMemoryState.pendingAction && visitMemoryState.pendingAction.peer) {
                visitMemoryState.pendingAction.peer = renewed(visitMemoryState.pendingAction.peer);
                if (!visitMemoryState.pendingAction.peer) visitMemoryState.pendingAction = null;
            }
            visitMemoryState.peers = peers;
            visitMemoryState.peersPhase = 'ready';
        } else {
            visitMemoryState.peersPhase = 'error';
            visitMemoryState.peersError = visitErrorText(result);
        }
        renderVisitPeers();
    }

    // 清单还没有东西可列时写什么；有东西列就返回 null
    function visitBlankFor(phase, error, retry) {
        if (!visitMemoryState.catgirl) {
            return { note: visitText('noCharacter', '先在左上角选一位角色') };
        }
        if (phase === 'loading' || phase === 'idle') {
            return { note: visitText('loading', '加载中…') };
        }
        if (phase === 'error') {
            return { note: error, tone: 'error', action: { label: translate('common.retry', '重试'), onClick: retry } };
        }
        return null;
    }

    // 标题右边那一行小字：平时是 text；有旧名单时，正在重取、没取回来也写在这里
    function setVisitNote(id, phase, error, text) {
        const note = document.getElementById(id);
        if (!note) return;
        note.textContent = phase === 'loading' ? visitText('loading', '加载中…') : phase === 'error' ? error : text;
        note.classList.toggle('is-error', phase === 'error');
    }

    function renderVisitPeers() {
        const list = document.getElementById('memory-visit-peers');
        const empty = document.getElementById('memory-visit-peers-empty');
        const blockList = document.getElementById('memory-visit-blocklist-list');
        const blockEmpty = document.getElementById('memory-visit-blocklist-empty');
        if (!list || !empty || !blockList || !blockEmpty) return;
        const catgirl = visitMemoryState.catgirl;
        const phase = visitMemoryState.peersPhase;
        const peers = catgirl ? visitMemoryState.peers : [];
        const blocked = peers.filter(function (peer) { return peer.blocked === true; });
        const nobody = !peers.length && phase === 'ready' && !!catgirl;

        repaintMemorySheet(list.parentElement, function () {
            list.textContent = '';
            peers.forEach(function (peer) {
                list.appendChild(renderVisitPeerRow(peer));
            });
            fillMemorySheetBlank(empty, peers.length ? null : visitBlankFor(phase, visitMemoryState.peersError, loadVisitPeers) || {
                title: visitText('peersEmptyTitle', '还没有和别人串过门'),
                name: catgirl,
                say: visitText('peersEmptySay', '等有人来敲门，我就把他们一个个记在这里'),
                note: visitText('peersEmptyNote', '没登录社区账号的时候，这里也是空的'),
                action: { label: visitText('refresh', '刷新'), onClick: refreshVisitMemory }
            });
        });
        // 黑名单里能停的只有一行一颗「解除拉黑」：刚解除的那个人没了，焦点给目录，不落到下一个人的那一颗上
        repaintMemorySheet(blockList.parentElement, function () {
            blockList.textContent = '';
            blocked.forEach(function (peer) {
                blockList.appendChild(renderVisitBlockRow(peer));
            });
            const waiting = peers.length || nobody ? null : visitBlankFor(phase, visitMemoryState.peersError, loadVisitPeers);
            fillMemorySheetBlank(blockEmpty, blocked.length ? null : waiting || {
                title: visitText('blocklistEmptyTitle', '没有拉黑谁'),
                note: peers.length
                    ? visitText('blocklistEmptyNote', '要拉黑谁，在「串过门的人」里点开 TA')
                    : visitText('peersEmptyNote', '没登录社区账号的时候，这里也是空的')
            });
        }, focusVisitToc);
        visitMemoryState.entering = false;

        // 空着时大字就是这一页的标题，上面那一行标题和「认识了几位」收起来
        document.getElementById('memory-visit-peers-title').closest('.memory-sheet-head').classList.toggle('is-blank', nobody);
        document.getElementById('memory-visit-blocklist-title').closest('.memory-sheet-head')
            .classList.toggle('is-blank', !blocked.length && (nobody || peers.length > 0));
        setVisitNote('memory-visit-peers-note', peers.length ? phase : '', visitMemoryState.peersError, peers.length
            ? visitText('peopleCount', '{{name}}认识了 {{count}} 位', { name: catgirl, count: peers.length })
            : '');
        setElementText('memory-visit-peers-count', peers.length || '');
        setElementText('memory-visit-blocklist-count', blocked.length || '');
        const forgetAll = document.getElementById('memory-visit-forget-all');
        if (forgetAll) forgetAll.hidden = !catgirl;
        setVisitBusy(visitMemoryState.busy);
    }

    function createVisitNameBlock(name, code, row) {
        const who = createVisitElement('span', 'memory-visit-who');
        const text = createVisitElement('span', 'memory-visit-name', name);
        window.NekoUI.attachMarquee(text, row);
        who.appendChild(text);
        if (code) who.appendChild(createVisitElement('span', 'memory-visit-code', code));
        return who;
    }

    function renderVisitPeerRow(peer) {
        const label = visitPeerLabel(peer);
        const open = visitMemoryState.openPeer === peer;
        const item = createVisitElement('li', 'memory-sheet-item');
        item.classList.toggle('is-current', open);
        item.classList.toggle('is-quiet', peer.blocked === true);
        const toggle = createVisitElement('button', 'memory-visit-person');
        toggle.type = 'button';
        toggle.dataset.sheetFocus = 'peer:' + visitPeerFocusKey(peer);
        toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
        const who = createVisitNameBlock(label.name, label.code, toggle);
        if (peer.blocked === true) who.appendChild(createVisitElement('span', 'nk-chip', visitText('blockedBadge', '已拉黑')));
        toggle.appendChild(who);
        const cats = visitPeerCatCount(peer);
        toggle.appendChild(createVisitElement('span', 'memory-sheet-meta',
            cats ? visitText('catCount', '{{count}} 只猫娘', { count: cats }) : ''));
        const lastSeen = formatVisitDay(peer.last_seen);
        toggle.appendChild(createVisitElement('span', 'memory-sheet-meta',
            lastSeen ? visitText('lastSeen', '最近 {{date}}', { date: lastSeen }) : ''));
        const caret = createVisitElement('i', 'memory-sheet-caret');
        caret.setAttribute('aria-hidden', 'true');
        toggle.appendChild(caret);
        toggle.addEventListener('click', function () {
            toggleVisitPeer(peer);
        });
        item.appendChild(toggle);
        if (open) item.appendChild(renderVisitPeerDetails(peer));
        return item;
    }

    function toggleVisitPeer(peer) {
        visitMemoryState.openPeer = visitMemoryState.openPeer === peer ? null : peer;
        visitMemoryState.entering = true;
        // 正等确认的是那一行里的事，行收起来就当没点过
        if (visitMemoryState.pendingAction && visitMemoryState.pendingAction.peer) visitMemoryState.pendingAction = null;
        renderVisitPeers();
        const current = document.querySelector('#memory-visit-peers > .is-current');
        if (current) current.scrollIntoView({ block: 'nearest' });
    }

    function renderVisitPeerDetails(peer) {
        const details = createVisitElement('div', 'memory-sheet-open memory-visit-open');
        details.classList.toggle('is-entering', visitMemoryState.entering);
        const figures = createVisitElement('dl', 'memory-visit-figures');
        [
            [visitText('visitsLabel', '次串门'), visitCount(peer.visits)],
            [visitText('factsLabel', '条记忆'), visitCount(peer.fact_count)]
        ].forEach(function (figure) {
            const pair = createVisitElement('div');
            pair.appendChild(createVisitElement('dt', '', figure[0]));
            pair.appendChild(createVisitElement('dd', '', figure[1]));
            figures.appendChild(pair);
        });
        details.appendChild(figures);
        const firstSeen = formatVisitDay(peer.first_seen);
        if (firstSeen) {
            details.appendChild(createVisitElement('p', 'memory-sheet-meta memory-visit-first',
                visitText('firstSeen', '首次 {{date}}', { date: firstSeen })));
        }
        const groups = visitPeerCatGroups(peer);
        if (!groups.length) {
            details.appendChild(createVisitElement('p', 'memory-sheet-hint', visitText('charsEmpty', '还没有记下对方的猫娘')));
        }
        groups.forEach(function (group, groupIndex) {
            const cats = createVisitElement('dl', 'memory-visit-cats');
            cats.appendChild(createVisitElement('dt', '', groups.length > 1
                ? visitText('pairTitle', '第 {{index}} 组串门关系', { index: groupIndex + 1 })
                : visitText('theirCats', 'TA 家的')));
            group.cats.forEach(function (cat) {
                const row = createVisitElement('dd');
                row.appendChild(createVisitElement('b', '', typeof cat.display_name === 'string' && cat.display_name.trim()
                    ? cat.display_name.trim()
                    : visitText('unnamed', '未命名')));
                row.appendChild(createVisitElement('span', 'memory-sheet-meta',
                    visitText('factCount', '{{count}} 条记忆', { count: visitCount(cat.fact_count) })));
                const catLast = formatVisitDay(cat.last_visit_at);
                row.appendChild(createVisitElement('span', 'memory-sheet-meta',
                    catLast ? visitText('lastSeen', '最近 {{date}}', { date: catLast }) : ''));
                cats.appendChild(row);
            });
            details.appendChild(cats);
        });
        const action = visitMemoryState.pendingAction;
        details.appendChild(action && action.peer === peer
            ? renderVisitConfirm(action)
            : renderVisitPeerActions(peer));
        return details;
    }

    function renderVisitPeerActions(peer) {
        const acts = createVisitElement('div', 'memory-sheet-acts');
        const focusKey = 'peer:' + visitPeerFocusKey(peer);
        const blocked = peer.blocked === true;
        const block = memorySheetButton('secondary',
            blocked ? visitText('unblock', '解除拉黑') : visitText('block', '拉黑'),
            focusKey + ':block',
            function () {
                if (blocked) submitVisitBlock(peer, false);
                else requestVisitBlock(peer);
            });
        const forget = memorySheetButton('danger', visitText('forgetPerson', '清除这个人'), focusKey + ':forget',
            function () {
                requestVisitForgetPerson(peer);
            });
        block.classList.add('memory-visit-mutation');
        forget.classList.add('memory-visit-mutation', 'memory-sheet-acts-end');
        acts.appendChild(block);
        acts.appendChild(forget);
        return acts;
    }

    function renderVisitBlockRow(peer) {
        const label = visitPeerLabel(peer);
        const item = createVisitElement('li', 'memory-sheet-item');
        const row = createVisitElement('div', 'memory-visit-person is-flat');
        row.appendChild(createVisitNameBlock(label.name, label.code, row));
        const lastSeen = formatVisitDay(peer.last_seen);
        row.appendChild(createVisitElement('span', 'memory-sheet-meta',
            lastSeen ? visitText('lastSeen', '最近 {{date}}', { date: lastSeen }) : ''));
        const button = memorySheetButton('secondary', visitText('unblock', '解除拉黑'), 'blocked:' + visitPeerFocusKey(peer), function () {
            submitVisitBlock(peer, false);
        });
        button.classList.add('memory-visit-mutation');
        row.appendChild(button);
        item.appendChild(row);
        return item;
    }

    // ── 就地确认（清除这个人 / 拉黑在那一行里，清除全部浮在左栏底下，丢弃损坏记录在那次失败的提示旁边）：
    //    确认之前不发任何请求 ──

    function openVisitConfirm(action) {
        // 取消以后焦点回到刚才点的那一颗
        const active = document.activeElement;
        action.returnTo = (active && active.dataset && active.dataset.sheetFocus) || '';
        closeVisitConfirm();
        visitMemoryState.pendingAction = action;
        renderVisitConfirmPlaces();
        const panel = document.getElementById('memory-visit-panel');
        const box = panel.querySelector('.memory-sheet-confirm');
        if (box) box.scrollIntoView({ block: 'nearest' });
        focusMemorySheet(panel, 'confirm-cancel');
    }

    function closeVisitConfirm(returnFocus) {
        const action = visitMemoryState.pendingAction;
        visitMemoryState.pendingAction = null;
        if (!action) return;
        renderVisitConfirmPlaces();
        if (returnFocus && !focusMemorySheet(document.getElementById('memory-visit-panel'), action.returnTo)) focusVisitToc();
    }

    // 把等着确认的那一件画到它该在的地方，别的地方收掉
    function renderVisitConfirmPlaces() {
        const action = visitMemoryState.pendingAction;
        const kind = action ? action.kind : '';
        const pop = document.getElementById('memory-visit-forget-all-confirm');
        const discard = document.getElementById('memory-visit-discard-confirm');
        if (visitSheet && pop) {
            if (kind === 'forget_all') {
                pop.textContent = '';
                pop.appendChild(renderVisitConfirm(action));
                if (!visitSheet.popOpen(pop)) {
                    visitSheet.showPop(document.getElementById('memory-visit-forget-all'), pop, function () { closeVisitConfirm(); });
                }
            } else if (visitSheet.popOpen(pop)) {
                visitSheet.closePop(false);
            }
        }
        if (discard) {
            discard.textContent = '';
            discard.hidden = kind !== 'discard_unreadable';
            if (!discard.hidden) discard.appendChild(renderVisitConfirm(action));
        }
        renderVisitPeers();
    }

    function renderVisitConfirm(action) {
        let ask = '';
        let lines = [];
        let okText = visitText('confirmForget', '确认清除');
        let only = null;
        if (action.kind === 'forget') {
            const label = visitPeerLabel(action.peer);
            ask = visitText('forgetPersonAsk', '让{{catgirl}}忘掉和{{name}}串过门的事？', { catgirl: action.catgirl, name: label.name });
            lines = [
                visitText('forgetPersonWhat', '名册、上次串门摘要、留下的共同经历一起清掉'),
                visitText('forgetPersonKeeps', '其他角色记得的、{{name}}那边留着的、已存的对话和黑名单不动', { name: label.name })
            ];
        } else if (action.kind === 'forget_all') {
            ask = visitText('forgetAllAsk', '清除全部串门记忆？');
            lines = [visitText('forgetAllWhat',
                '串过门的人、上次串门摘要、留下的共同经历都会清掉。对方那边留着的、已存的对话和黑名单不动')];
            if (action.catgirl) {
                only = window.NekoUI.createCheck({
                    id: 'memory-visit-confirm-scope-checkbox',
                    title: visitText('forgetAllOnlyCurrent', '只清{{name}}的', { name: action.catgirl }),
                    hint: visitText('forgetAllOnlyCurrentHint', '不勾就清掉这台电脑上所有角色的'),
                    checked: action.onlyCurrent,
                    onChange: function (checked) { action.onlyCurrent = checked; }
                });
            }
        } else if (action.kind === 'discard_unreadable') {
            ask = visitText('discardAsk', '丢弃损坏的清除记录？');
            lines = [
                visitText('discardWhat', '读不出的清除记录会挪进隔离目录，文件不删'),
                visitText('discardKeeps', '那次清除可能没做完，需要的话丢弃后再清一次')
            ];
            okText = visitText('confirmDiscard', '确认丢弃');
        } else if (action.kind === 'block') {
            ask = visitText('blockAsk', '拉黑{{name}}？', { name: visitPeerLabel(action.peer).name });
            lines = [
                visitText('blockWhat', '对方不能再和这台电脑上的猫娘串门，正在进行的串门会立刻结束'),
                visitText('blockKeeps', '串门记忆还留着')
            ];
            okText = visitText('confirmBlock', '确认拉黑');
        }
        const box = createVisitElement('div', 'memory-sheet-confirm');
        box.setAttribute('role', 'group');
        box.setAttribute('aria-label', ask);
        const text = createVisitElement('div');
        text.appendChild(createVisitElement('h5', '', ask));
        lines.forEach(function (line) {
            text.appendChild(createVisitElement('p', '', line));
        });
        box.appendChild(text);
        if (only) box.appendChild(only.element);
        const acts = createVisitElement('div', 'memory-sheet-acts');
        acts.appendChild(memorySheetButton('ghost', visitText('cancel', '取消'), 'confirm-cancel', function () {
            closeVisitConfirm(true);
        }));
        const ok = memorySheetButton('danger', okText, 'confirm-ok', confirmVisitAction);
        ok.classList.add('memory-visit-mutation');
        ok.disabled = visitMemoryState.busy;
        acts.appendChild(ok);
        box.appendChild(acts);
        return box;
    }

    function requestVisitForgetPerson(peer) {
        if (visitMemoryState.busy || !visitMemoryState.catgirl) return;
        openVisitConfirm({ kind: 'forget', peer: peer, catgirl: visitMemoryState.catgirl });
    }

    function requestVisitForgetAll() {
        if (visitMemoryState.busy) return;
        const action = visitMemoryState.pendingAction;
        if (action && action.kind === 'forget_all') {
            closeVisitConfirm(true);
            return;
        }
        openVisitConfirm({ kind: 'forget_all', catgirl: visitMemoryState.catgirl, onlyCurrent: true });
    }

    function requestVisitDiscardUnreadable() {
        if (visitMemoryState.busy) return;
        openVisitConfirm({ kind: 'discard_unreadable' });
    }

    function requestVisitBlock(peer) {
        if (visitMemoryState.busy) return;
        openVisitConfirm({ kind: 'block', peer: peer });
    }

    async function confirmVisitAction() {
        const action = visitMemoryState.pendingAction;
        if (!action || visitMemoryState.busy) return;
        closeVisitConfirm(true);
        if (action.kind === 'forget') {
            await submitVisitForget(action);
        } else if (action.kind === 'forget_all') {
            await submitVisitForgetAll(action.onlyCurrent ? action.catgirl : '');
        } else if (action.kind === 'block') {
            await submitVisitBlock(action.peer, true);
        } else if (action.kind === 'discard_unreadable') {
            await submitVisitDiscardUnreadable();
        }
    }

    async function submitVisitForget(action) {
        const peer = action.peer;
        if (!action.catgirl || action.catgirl !== visitMemoryState.catgirl) return;
        setVisitBusy(true);
        setVisitStatus('memory-visit-status', visitText('working', '处理中…'));
        let result = null;
        try {
            result = await visitRequest(VISIT_FORGET_URL, {
                method: 'POST',
                body: { catgirl: action.catgirl, peer_uid: peer.peer_uid }
            });
        } catch (error) {
            console.warn('[MemoryBrowser] visit forget request failed:', error);
        }
        setVisitBusy(false);
        showVisitDiscardEntry(isVisitForgetRecordUnreadable(result));
        if (result && result.status === 200 && result.payload.ok === true) {
            setVisitStatus('memory-visit-status', visitText('forgetPersonDone', '已清除她对这个人的串门记忆（只清本机）'), 'success');
            // 已经清掉的人先从手上的名单里拿走：重取没成时也不能还列着他
            // （等结果的这一会儿可能换了角色：名单已经是另一位的了，不动它）
            if (action.catgirl === visitMemoryState.catgirl) {
                dropVisitPeers(function (listed) { return listed.peer_uid === peer.peer_uid; });
            }
        } else {
            setVisitStatus('memory-visit-status', visitErrorText(result), 'error');
        }
        await loadVisitPeers();
    }

    async function submitVisitForgetAll(catgirl) {
        setVisitBusy(true);
        setVisitStatus('memory-visit-status', visitText('working', '处理中…'));
        let result = null;
        try {
            result = await visitRequest(VISIT_FORGET_ALL_URL, {
                method: 'POST',
                body: catgirl ? { catgirl: catgirl } : {}
            });
        } catch (error) {
            console.warn('[MemoryBrowser] visit forget_all request failed:', error);
        }
        setVisitBusy(false);
        showVisitDiscardEntry(isVisitForgetRecordUnreadable(result));
        if (result && result.status === 200 && result.payload.ok === true) {
            setVisitStatus('memory-visit-status', visitText('forgetAllDone', '已清除 {{count}} 人的串门记忆（只清本机）',
                { count: visitCount(result.payload.forgotten) }), 'success');
            if (!catgirl || catgirl === visitMemoryState.catgirl) dropVisitPeers(function () { return true; });
        } else {
            setVisitStatus('memory-visit-status', visitErrorText(result), 'error');
        }
        await loadVisitPeers();
    }

    function dropVisitPeers(gone) {
        visitMemoryState.peers = visitMemoryState.peers.filter(function (peer) { return !gone(peer); });
        if (visitMemoryState.openPeer && gone(visitMemoryState.openPeer)) visitMemoryState.openPeer = null;
    }

    async function submitVisitDiscardUnreadable() {
        if (visitMemoryState.busy) return;
        setVisitBusy(true);
        setVisitStatus('memory-visit-status', visitText('working', '处理中…'));
        let result = null;
        try {
            result = await visitRequest(VISIT_DISCARD_UNREADABLE_URL, {
                method: 'POST',
                body: { confirm: true }
            });
        } catch (error) {
            console.warn('[MemoryBrowser] visit discard_unreadable request failed:', error);
        }
        const discarded = result && result.status === 200 && result.payload.ok === true;
        if (discarded) showVisitDiscardEntry(false);
        setVisitBusy(false);
        if (discarded) {
            setVisitStatus('memory-visit-status', visitText('discardDone', '已丢弃 {{count}} 份损坏的清除记录，可以重新清除了',
                { count: visitCount(result.payload.discarded) }), 'success');
        } else if (result && visitResultCode(result) === 'discard_failed') {
            setVisitStatus('memory-visit-status', visitText('errorDiscardFailed', '有损坏记录没能挪走（已挪走 {{count}} 份），请稍后再试',
                { count: visitCount(result.payload.discarded) }), 'error');
        } else {
            setVisitStatus('memory-visit-status', visitErrorText(result), 'error');
        }
        await loadVisitPeers();
    }

    async function submitVisitBlock(peer, blocked) {
        if (visitMemoryState.busy) return;
        setVisitBusy(true);
        setVisitStatus('memory-visit-status', visitText('working', '处理中…'));
        let result = null;
        try {
            result = await visitRequest(VISIT_BLOCK_URL, {
                method: 'POST',
                body: { peer_uid: peer.peer_uid, blocked: blocked }
            });
        } catch (error) {
            console.warn('[MemoryBrowser] visit block request failed:', error);
        }
        setVisitBusy(false);
        if (result && result.status === 200 && result.payload.ok === true) {
            let message = blocked ? visitText('blockDone', '已拉黑') : visitText('unblockDone', '已解除拉黑');
            if (blocked && result.payload.ended === false) {
                message = visitText('blockEndFailed', '已拉黑，但正在进行的串门没能自动结束，请手动结束');
            }
            setVisitStatus('memory-visit-status', message, 'success');
            visitMemoryState.peers.forEach(function (listed) {
                if (listed.peer_uid === peer.peer_uid) listed.blocked = blocked;
            });
        } else {
            setVisitStatus('memory-visit-status', visitErrorText(result), 'error');
        }
        await loadVisitPeers();
    }

    // ── 每场记录：只取本机代理 GET /api/visit/history（代转 Servers），不从本机数据拼 ──

    async function loadVisitHistory(append) {
        const requestId = ++visitMemoryState.historyRequestId;
        const cursor = append ? visitMemoryState.historyCursor : '';
        if (!append) visitMemoryState.reportOpenFor = '';
        visitMemoryState.historyPhase = 'loading';
        visitMemoryState.historyError = '';
        renderVisitHistory();
        let result = null;
        try {
            result = await visitRequest(VISIT_HISTORY_URL + (cursor ? '?cursor=' + encodeURIComponent(cursor) : ''));
        } catch (error) {
            console.warn('[MemoryBrowser] visit history request failed:', error);
        }
        if (requestId !== visitMemoryState.historyRequestId) return;
        if (result && result.status === 200 && Array.isArray(result.payload.items)) {
            const items = result.payload.items.filter(function (item) {
                return item && typeof item === 'object' && typeof item.visit_id === 'string' && item.visit_id;
            });
            visitMemoryState.history = append ? visitMemoryState.history.concat(items) : items;
            const next = result.payload.next_cursor;
            visitMemoryState.historyCursor = typeof next === 'string' && next ? next : '';
            visitMemoryState.historyPhase = 'ready';
        } else if (visitResultCode(result) === 'VISIT_LOGIN_REQUIRED') {
            // 登录没了：手上的是上一个账号的场次，不留。正看着的那一场也是，连同在路上的那一页一起收掉
            visitMemoryState.history = [];
            visitMemoryState.historyCursor = '';
            visitMemoryState.historyPhase = 'login';
            visitMemoryState.reportOpenFor = '';
            const active = document.activeElement;
            const reading = Boolean(active && active.closest('[data-sheet-page="session"]'));
            closeVisitDetails();
            if (reading && !focusMemorySheet(visitSheet.scroller('sessions'), 'blank-action')) focusVisitToc();
        } else {
            visitMemoryState.historyPhase = 'error';
            visitMemoryState.historyError = visitErrorText(result);
        }
        renderVisitHistory();
    }

    function visitRoleLabel(role) {
        if (role === 'host') return visitText('roleHost', '接待');
        if (role === 'guest') return visitText('roleGuest', '做客');
        return '';
    }

    function visitHistoryName(item) {
        const rawName = typeof item.peer_display_name === 'string' ? item.peer_display_name.trim() : '';
        const shortCode = typeof item.peer_short_code === 'string' ? item.peer_short_code : '';
        return rawName
            || (shortCode
                ? visitText('speakerPeerCat', '对方猫娘') + ' ' + shortCode
                : visitText('unnamed', '未命名'));
    }

    function renderVisitHistory() {
        const list = document.getElementById('memory-visit-history');
        const empty = document.getElementById('memory-visit-history-empty');
        const more = document.getElementById('memory-visit-history-more');
        if (!list || !empty || !more) return;
        const phase = visitMemoryState.historyPhase;
        const listed = visitMemoryState.history.length > 0;
        const settled = !listed && (phase === 'ready' || phase === 'login');
        repaintMemorySheet(list.parentElement, function () {
            list.textContent = '';
            // 一个月一段：月份在左边，这个月的场次在右边，一场一行
            let month = null;
            let rows = null;
            visitMemoryState.history.forEach(function (item) {
                const label = formatMemorySheetTime(item.started_at, { month: 'long' });
                if (!rows || label !== month) {
                    month = label;
                    const block = createVisitElement('li', 'memory-visit-month');
                    block.appendChild(createVisitElement('h5', '', label));
                    rows = createVisitElement('ul', 'memory-sheet-list memory-visit-sessions');
                    block.appendChild(rows);
                    list.appendChild(block);
                }
                rows.appendChild(renderVisitHistoryRow(item));
            });
            let blank = null;
            if (settled) {
                blank = {
                    title: phase === 'login'
                        ? visitText('historyLoginRequired', '登录社区账号，就能看每场记录')
                        : visitText('historyEmpty', '还没有串门记录'),
                    note: phase === 'login' ? '' : visitText('historyNote', '只留保留期内的场次'),
                    action: { label: visitText('refresh', '刷新'), onClick: refreshVisitMemory }
                };
            } else if (!listed) {
                blank = phase === 'error'
                    ? {
                        note: visitMemoryState.historyError,
                        tone: 'error',
                        action: { label: translate('common.retry', '重试'), onClick: function () { loadVisitHistory(false); } }
                    }
                    : { note: visitText('loading', '加载中…') };
            }
            fillMemorySheetBlank(empty, blank);
            more.hidden = !visitMemoryState.historyCursor || phase === 'login' || !listed;
            more.disabled = phase === 'loading';
        });
        visitMemoryState.entering = false;
        document.getElementById('memory-visit-history-title').closest('.memory-sheet-head').classList.toggle('is-blank', settled);
        setVisitNote('memory-visit-history-note', listed ? phase : '', visitMemoryState.historyError,
            visitText('historyNote', '只留保留期内的场次'));
        setElementText('memory-visit-history-count',
            listed ? visitMemoryState.history.length + (visitMemoryState.historyCursor ? '+' : '') : '');
    }

    function renderVisitHistoryRow(item) {
        const visitId = item.visit_id;
        const reporting = visitMemoryState.reportOpenFor === visitId && !visitMemoryState.reportStates.get(visitId);
        const li = createVisitElement('li', 'memory-sheet-item memory-visit-session');
        li.classList.toggle('is-current', reporting);
        const rawName = typeof item.peer_display_name === 'string' ? item.peer_display_name.trim() : '';
        const shortCode = typeof item.peer_short_code === 'string' ? item.peer_short_code : '';
        const detailsButton = createVisitElement('button', 'memory-visit-session-open');
        detailsButton.type = 'button';
        detailsButton.dataset.sheetFocus = 'visit:' + visitId;
        const time = createVisitElement('span', 'memory-visit-time', formatMemorySheetTime(item.started_at, {
            day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
        }));
        time.title = formatVisitDateTime(item.started_at);
        detailsButton.appendChild(time);
        // 没有名字的和「串过门的人」里一样写：「对方猫娘」后面跟短码，短码不跟着名字一起被省略
        const name = rawName || (shortCode ? visitText('speakerPeerCat', '对方猫娘') : visitText('unnamed', '未命名'));
        detailsButton.appendChild(createVisitNameBlock(name, shortCode, detailsButton));
        detailsButton.appendChild(createVisitElement('span', 'memory-visit-role', visitRoleLabel(item.role)));
        detailsButton.appendChild(memorySheetIcon('next'));
        detailsButton.addEventListener('click', function () {
            openVisitDetails(visitId);
        });
        li.appendChild(detailsButton);
        li.appendChild(renderVisitReportButton(visitId, 'visit:' + visitId + ':report'));
        // 看着这一场的对话时，表单画在那一页上，这里不再画一份
        if (!visitMemoryState.details) appendVisitReport(li, visitId);
        return li;
    }

    // ── 举报 ──

    // 行尾的「举报」平时不露（样式表管，指到那一行或键盘走到才出）；举报过的一直写着结果，不能再点
    function renderVisitReportButton(visitId, focusKey) {
        const reportState = visitMemoryState.reportStates.get(visitId) || '';
        let reportText = visitText('report', '举报');
        if (reportState === 'queued') reportText = visitText('reportQueuedButton', '已排队');
        if (reportState === 'sent') reportText = visitText('reportSentButton', '已举报');
        const reportButton = createVisitElement('button', 'memory-visit-flag');
        reportButton.type = 'button';
        reportButton.dataset.sheetFocus = focusKey;
        reportButton.appendChild(memorySheetIcon('flag'));
        reportButton.appendChild(createVisitElement('span', '', reportText));
        reportButton.disabled = !!reportState;
        if (!reportState) {
            reportButton.setAttribute('aria-expanded', visitMemoryState.reportOpenFor === visitId ? 'true' : 'false');
        }
        reportButton.addEventListener('click', function () {
            visitMemoryState.reportOpenFor = visitMemoryState.reportOpenFor === visitId ? '' : visitId;
            visitMemoryState.entering = true;
            renderVisitReports();
        });
        return reportButton;
    }

    // 上一次举报的结果，和正填着的表单
    function appendVisitReport(host, visitId) {
        const message = visitMemoryState.reportMessages.get(visitId);
        if (message) {
            const status = createVisitElement('p', 'memory-sheet-status memory-visit-report-result', message.text);
            status.classList.toggle('is-error', message.tone === 'error');
            status.classList.toggle('is-success', message.tone === 'success');
            status.setAttribute('role', message.tone === 'error' ? 'alert' : 'status');
            host.appendChild(status);
        }
        if (visitMemoryState.reportOpenFor === visitId && !visitMemoryState.reportStates.get(visitId)) {
            host.appendChild(renderVisitReportForm(visitId));
        }
    }

    // 清单和「看一场」里都有举报：两处一起重画
    function renderVisitReports() {
        const entering = visitMemoryState.entering;
        renderVisitHistory();
        visitMemoryState.entering = entering;
        renderVisitDetails();
        visitMemoryState.entering = false;
        const form = document.querySelector('#memory-visit-panel .memory-visit-report');
        if (entering && form) form.scrollIntoView({ block: 'nearest' });
    }

    function closeVisitReport(visitId) {
        visitMemoryState.reportOpenFor = '';
        renderVisitReports();
        focusMemorySheet(document.getElementById('memory-visit-panel'), 'visit:' + visitId + ':report');
    }

    function renderVisitReportForm(visitId) {
        const form = createVisitElement('form', 'memory-sheet-open memory-visit-report');
        form.classList.toggle('is-entering', visitMemoryState.entering);
        const draft = visitMemoryState.reportDrafts.get(visitId);
        const saveDraft = function () {
            visitMemoryState.reportDrafts.set(visitId, {
                reason: reason.getValue(),
                note: note.value,
                include_transcript: include.input.checked
            });
        };
        const reasonText = visitText('reportReason', '举报原因');
        const reason = window.NekoUI.createSelect({
            options: VISIT_REPORT_REASONS.map(function (value) {
                return { value: value, label: visitText('reportReasons.' + value, value) };
            }),
            value: draft && VISIT_REPORT_REASONS.indexOf(draft.reason) !== -1 ? draft.reason : VISIT_REPORT_REASONS[0],
            ariaLabel: reasonText,
            onChange: saveDraft
        });
        reason.element.dataset.sheetFocus = 'report-reason';
        form.appendChild(createVisitElement('span', 'memory-visit-report-label', reasonText));
        form.appendChild(reason.element);
        const noteText = visitText('reportNote', '补充说明（可选）');
        const note = window.NekoUI.createTextArea({
            rows: 2,
            maxLength: VISIT_REPORT_NOTE_MAX_CHARS,
            value: draft ? draft.note : '',
            ariaLabel: noteText,
            onInput: saveDraft
        }).input;
        note.dataset.sheetFocus = 'report-note';
        form.appendChild(createVisitElement('span', 'memory-visit-report-label is-top', noteText));
        form.appendChild(note);
        const include = window.NekoUI.createCheck({
            title: visitText('reportIncludeTranscript', '把这一场双方存下的对话交给服务器参考'),
            checked: draft ? draft.include_transcript : true,
            onChange: saveDraft
        });
        include.input.dataset.sheetFocus = 'report-include';
        form.appendChild(include.element);
        const actions = createVisitElement('div', 'memory-sheet-acts');
        const cancel = memorySheetButton('ghost', visitText('cancel', '取消'), 'report-cancel', function () {
            visitMemoryState.reportDrafts.delete(visitId);
            closeVisitReport(visitId);
        });
        const submit = memorySheetButton('primary', visitText('reportSubmit', '提交举报'), 'report-submit');
        submit.type = 'submit';
        // 正在提交：不用 disabled，焦点还停在这一颗上；再点一下由 submitVisitReport 挡住
        submit.setAttribute('aria-busy', visitMemoryState.reportInFlight.has(visitId) ? 'true' : 'false');
        actions.appendChild(cancel);
        actions.appendChild(submit);
        form.appendChild(actions);
        form.addEventListener('submit', function (event) {
            event.preventDefault();
            submit.setAttribute('aria-busy', 'true');
            saveDraft();
            submitVisitReport(visitId, visitMemoryState.reportDrafts.get(visitId));
        });
        return form;
    }

    async function submitVisitReport(visitId, fields) {
        if (visitMemoryState.reportInFlight.has(visitId)) return;
        visitMemoryState.reportInFlight.add(visitId);
        let result = null;
        try {
            result = await visitRequest(VISIT_REPORT_URL, {
                method: 'POST',
                body: {
                    visit_id: visitId,
                    reason: fields.reason,
                    note: fields.note,
                    include_transcript: fields.include_transcript
                }
            });
        } catch (error) {
            console.warn('[MemoryBrowser] visit report request failed:', error);
        } finally {
            visitMemoryState.reportInFlight.delete(visitId);
        }
        // 等结果的时候又点开了别的一场：那一场的表单不动
        const closeForm = function () {
            if (visitMemoryState.reportOpenFor === visitId) visitMemoryState.reportOpenFor = '';
        };
        const code = visitResultCode(result);
        if (result && result.status === 202 && result.payload.queued === true) {
            // 202 {queued:true} 不是错误：举报已进本机待提交队列，后台与下次启动会重试
            visitMemoryState.reportStates.set(visitId, 'queued');
            visitMemoryState.reportMessages.set(visitId, {
                text: visitText('reportQueued', '举报已记录，网络恢复后自动提交'),
                tone: 'success'
            });
            closeForm();
            visitMemoryState.reportDrafts.delete(visitId);
        } else if (result && result.status === 200 && result.payload.ok === true) {
            visitMemoryState.reportStates.set(visitId, 'sent');
            visitMemoryState.reportMessages.set(visitId, { text: visitText('reportSent', '举报已提交'), tone: 'success' });
            closeForm();
            visitMemoryState.reportDrafts.delete(visitId);
        } else if (code === 'VISIT_LOGIN_REQUIRED' && result.payload.queued === true) {
            // 举报已进本机队列，只是登录失效传不上去：按已排队显示，原账号登录后由后台接着提交
            visitMemoryState.reportStates.set(visitId, 'queued');
            visitMemoryState.reportMessages.set(visitId, {
                text: visitText('reportQueuedLogin', '举报已记录；重新登录社区账号后会自动提交'),
                tone: 'success'
            });
            closeForm();
            visitMemoryState.reportDrafts.delete(visitId);
        } else if (code === 'already_queued') {
            visitMemoryState.reportStates.set(visitId, 'queued');
            visitMemoryState.reportMessages.set(visitId, {
                text: visitText('reportAlreadyQueued', '这一场的举报已经在排队，网络恢复后自动提交'),
                tone: 'success'
            });
            closeForm();
            visitMemoryState.reportDrafts.delete(visitId);
        } else if (code === 'report_persist_failed') {
            visitMemoryState.reportMessages.set(visitId, {
                text: visitText('reportPersistFailed', '举报没能保存到本机，请重试'),
                tone: 'error'
            });
        } else {
            visitMemoryState.reportMessages.set(visitId, { text: visitErrorText(result), tone: 'error' });
        }
        const active = document.activeElement;
        const filling = Boolean(active && active.closest('.memory-visit-report'));
        renderVisitReports();
        // 表单收起来了：焦点给这一场的那一行；正看着这一场时给「回到清单」
        if (filling && !document.querySelector('#memory-visit-panel .memory-visit-report')
            && !focusMemorySheet(document.getElementById('memory-visit-panel'), 'visit:' + visitId)) {
            document.getElementById('memory-visit-details-back').focus({ preventScroll: true });
        }
    }

    // ── 看一场的对话：点开某一场才调 GET /api/visit/details/{visit_id}，按 next_cursor 翻页 ──

    function openVisitDetails(visitId) {
        if (!visitSheet) return;
        const item = visitMemoryState.history.find(function (listed) { return listed.visit_id === visitId; }) || {};
        visitMemoryState.details = {
            visitId: visitId, item: item, cursors: [''], page: 0, nextCursor: '', data: null, phase: 'loading', error: '',
            usageOpen: false
        };
        visitSheet.show('session', 'sessions');
        visitSheet.scroller('session').scrollTop = 0;
        renderVisitHistory();
        const back = document.getElementById('memory-visit-details-back');
        if (back) back.focus({ preventScroll: true });
        loadVisitDetailsPage();
    }

    // 回到清单：滚到的地方还在，焦点回到刚才点开的那一场
    function closeVisitDetails(returnFocus) {
        const details = visitMemoryState.details;
        visitMemoryState.details = null;
        visitMemoryState.detailsRequestId++;
        if (!details || !visitSheet) return;
        if (visitSheet.page() === 'session') visitSheet.show('sessions');
        renderVisitHistory();
        if (returnFocus) focusMemorySheet(visitSheet.scroller('sessions'), 'visit:' + details.visitId);
    }

    async function loadVisitDetailsPage() {
        const details = visitMemoryState.details;
        if (!details) return;
        const requestId = ++visitMemoryState.detailsRequestId;
        const cursor = details.cursors[details.page] || '';
        details.phase = 'loading';
        details.error = '';
        renderVisitDetails();
        let result = null;
        try {
            result = await visitRequest('/api/visit/details/' + encodeURIComponent(details.visitId)
                + (cursor ? '?cursor=' + encodeURIComponent(cursor) : ''));
        } catch (error) {
            console.warn('[MemoryBrowser] visit details request failed:', error);
        }
        if (requestId !== visitMemoryState.detailsRequestId || visitMemoryState.details !== details) return;
        if (result && result.status === 200 && result.payload.visit_id === details.visitId) {
            details.data = result.payload;
            const next = result.payload.next_cursor;
            details.nextCursor = typeof next === 'string' && next ? next : '';
            details.phase = 'ready';
        } else {
            details.data = null;
            details.nextCursor = '';
            details.phase = 'error';
            details.error = visitErrorText(result);
        }
        renderVisitDetails();
        if (visitSheet && visitSheet.page() === 'session') visitSheet.scroller('session').scrollTop = 0;
    }

    function stepVisitDetailsPage(delta) {
        const details = visitMemoryState.details;
        if (!details || details.phase === 'loading') return;
        if (delta > 0) {
            if (!details.nextCursor) return;
            details.cursors[details.page + 1] = details.nextCursor;
            details.page += 1;
        } else {
            if (details.page <= 0) return;
            details.page -= 1;
        }
        return loadVisitDetailsPage();
    }

    // 谁说的。本机这边是哪一位猫娘，接口没有给（场次是按社区账号记的，不分角色），只能写「我方猫娘」；
    // 对方那边的人写接口给的名字
    function visitSpeaker(uploaderRole, from, requesterRole, peerName) {
        const otherRole = uploaderRole === 'host' ? 'guest' : 'host';
        let side = '';
        let kind = '';
        if (from === 'own_cat') { side = uploaderRole; kind = 'cat'; }
        if (from === 'own_human') { side = uploaderRole; kind = 'human'; }
        if (from === 'peer_cat') { side = otherRole; kind = 'cat'; }
        if (from === 'peer_human') { side = otherRole; kind = 'human'; }
        if (!side) return { label: visitText('speakerUnknown', '未知'), mine: false, cat: false };
        const mine = side === requesterRole;
        if (kind === 'cat') {
            return { label: mine ? visitText('speakerOwnCat', '我方猫娘') : visitText('speakerPeerCat', '对方猫娘'), mine: mine, cat: true };
        }
        return {
            label: mine ? visitText('speakerOwnHuman', '我') : peerName || visitText('speakerPeerHuman', '对方'),
            mine: mine,
            cat: false
        };
    }

    function renderVisitTranscriptHalf(half, tag, className) {
        const body = createVisitElement(tag, className);
        body.appendChild(createVisitElement('span', 'memory-visit-line-body', typeof half.text === 'string' ? half.text : ''));
        return body;
    }

    // 一句一行：左边是谁说的，右边是话，猫娘的话用手写体。两边记的不一样、只有一边有记录、被截断，写在话下面
    function renderVisitTranscriptLine(line, requesterRole, peerName) {
        const peerRole = requesterRole === 'host' ? 'guest' : 'host';
        const mine = line[requesterRole] && typeof line[requesterRole] === 'object' ? line[requesterRole] : null;
        const theirs = line[peerRole] && typeof line[peerRole] === 'object' ? line[peerRole] : null;
        const half = mine || theirs;
        if (!half) return null;
        const speaker = visitSpeaker(mine ? requesterRole : peerRole, half.from, requesterRole, peerName);
        const li = createVisitElement('li', 'memory-visit-line');
        li.classList.toggle('is-ours', speaker.mine);
        const who = createVisitElement('span', 'memory-visit-line-speaker', speaker.label);
        window.NekoUI.attachMarquee(who, li);
        li.appendChild(who);
        const said = createVisitElement('div');
        said.appendChild(renderVisitTranscriptHalf(half, 'p', speaker.cat ? 'nk-voice' : ''));
        const marks = [];
        if (line.status === 'only_host' || line.status === 'only_guest') {
            marks.push(line.status === 'only_' + requesterRole
                ? visitText('statusOnlyMine', '仅我方有记录')
                : visitText('statusOnlyPeer', '仅对方有记录'));
        }
        if (half.truncated === true) marks.push(visitText('truncated', '被截断'));
        if (marks.length) {
            const mark = createVisitElement('p', 'memory-visit-mark');
            mark.appendChild(createVisitElement('span', 'memory-visit-line-flag', marks.join(' · ')));
            said.appendChild(mark);
        }
        if (line.status === 'differ' && mine && theirs) {
            const other = visitSpeaker(peerRole, theirs.from, requesterRole, peerName);
            const mark = createVisitElement('p', 'memory-visit-mark is-differ');
            const text = createVisitElement('span');
            text.appendChild(createVisitElement('b', 'memory-visit-line-flag', visitText('statusDiffer', '双方记录不一致')));
            // 两边连是谁说的都对不上时，把对方那边记的说话人也写出来
            text.appendChild(createVisitElement('span', 'memory-visit-line-version',
                [visitText('versionPeer', '对方那边记的是'), other.label === speaker.label ? '' : other.label].filter(Boolean).join(' · ')));
            text.appendChild(renderVisitTranscriptHalf(theirs, 'q', ''));
            if (theirs.truncated === true) {
                text.appendChild(createVisitElement('span', 'memory-visit-line-version', visitText('truncated', '被截断')));
            }
            mark.appendChild(text);
            said.appendChild(mark);
        }
        li.appendChild(said);
        return li;
    }

    function renderVisitDetailsHead(details) {
        const name = visitHistoryName(details.item);
        const role = details.item.role || (details.data && details.data.requester_role);
        setElementText('memory-visit-details-title', role === 'guest'
            ? visitText('sessionVisited', '去{{name}}家做客', { name: name })
            : visitText('sessionHosted', '{{name}}来做客', { name: name }));
        const report = document.getElementById('memory-visit-details-report');
        report.textContent = '';
        report.appendChild(renderVisitReportButton(details.visitId, 'visit:' + details.visitId + ':report'));
        const summary = document.getElementById('memory-visit-details-summary');
        summary.textContent = '';
        const data = details.data;
        const started = formatVisitDateTime(data ? data.started_at : details.item.started_at);
        if (started) summary.appendChild(createVisitElement('span', '', started));
        if (!data) return;
        const duration = visitCount(data.duration_s);
        summary.appendChild(createVisitElement('span', '', visitText('detailsDurationValue', '聊了 {{minutes}} 分 {{seconds}} 秒',
            { minutes: Math.floor(duration / 60), seconds: duration % 60 })));
        summary.appendChild(createVisitElement('span', '', visitText('detailsFreeMinutes', '扣掉 {{count}} 分钟免费时长',
            { count: visitCount(data.free_minutes_deducted) })));
        const usage = data.usage && typeof data.usage === 'object' ? data.usage : null;
        if (!usage) {
            summary.appendChild(createVisitElement('span', '', visitText('detailsUsagePending', '用量等本机记录上传后才看得到')));
            return;
        }
        // 平时只写语音次数；点一下（键盘、触屏也行）换成全的，连文字的读入、写出
        const brief = visitText('detailsVoice', '语音 {{count}} 次', { count: visitCount(usage.tts_requests) });
        const voice = createVisitElement('button', 'memory-visit-usage');
        voice.type = 'button';
        voice.setAttribute('data-sheet-focus', 'visit:' + details.visitId + ':usage');
        voice.title = visitText('detailsUsageValue', '文字读入 {{input}}、写出 {{output}}，语音 {{tts}} 次（{{chars}} 字）', {
            input: visitCount(usage.llm_input_tokens),
            output: visitCount(usage.llm_output_tokens),
            tts: visitCount(usage.tts_requests),
            chars: visitCount(usage.tts_chars)
        });
        // 展没展开记在这一场上：举报有了结果会重画这一块，正看着的数不能收回去
        const write = function () {
            voice.setAttribute('aria-expanded', details.usageOpen ? 'true' : 'false');
            voice.textContent = details.usageOpen ? voice.title : brief;
        };
        voice.addEventListener('click', function () {
            details.usageOpen = !details.usageOpen;
            write();
        });
        write();
        summary.appendChild(voice);
    }

    function renderVisitDetails() {
        const details = visitMemoryState.details;
        const lines = document.getElementById('memory-visit-details-lines');
        const form = document.getElementById('memory-visit-details-form');
        const prev = document.getElementById('memory-visit-details-prev');
        const next = document.getElementById('memory-visit-details-next');
        const page = document.getElementById('memory-visit-details-page');
        if (!details || !lines || !form || !prev || !next || !page) return;
        repaintMemorySheet(document.getElementById('memory-visit-details-title').closest('.memory-sheet-head'), function () {
            renderVisitDetailsHead(details);
        });
        repaintMemorySheet(lines.parentElement, function () {
            if (details.phase === 'loading') {
                setVisitStatus('memory-visit-details-status', visitText('loading', '加载中…'));
            } else if (details.phase === 'error') {
                setVisitStatus('memory-visit-details-status', details.error, 'error');
            } else {
                setVisitStatus('memory-visit-details-status', '');
            }
            document.getElementById('memory-visit-details-retry').hidden = details.phase !== 'error';
            form.textContent = '';
            appendVisitReport(form, details.visitId);
            lines.textContent = '';
            const data = details.data;
            if (data) {
                const requesterRole = data.requester_role === 'guest' ? 'guest' : 'host';
                const peerName = typeof details.item.peer_display_name === 'string' ? details.item.peer_display_name.trim() : '';
                (Array.isArray(data.lines) ? data.lines : []).forEach(function (line) {
                    if (!line || typeof line !== 'object') return;
                    const li = renderVisitTranscriptLine(line, requesterRole, peerName);
                    if (li) lines.appendChild(li);
                });
                if (!lines.childElementCount) {
                    lines.appendChild(createVisitElement('li', 'memory-sheet-hint',
                        visitText('detailsTranscriptEmpty', '这一页没有对话')));
                }
            }
            const paged = details.page > 0 || Boolean(details.nextCursor);
            document.getElementById('memory-visit-details-pager').hidden = !paged;
            prev.hidden = details.page <= 0;
            next.hidden = !details.nextCursor;
            prev.disabled = details.phase === 'loading';
            next.disabled = details.phase === 'loading';
            page.textContent = paged ? visitText('detailsPage', '第 {{page}} 页', { page: details.page + 1 }) : '';
        });
    }

    // ── 面板生命周期 ──

    function syncVisitMemoryTrigger() {
        const trigger = document.getElementById('memory-visit-trigger');
        if (trigger) trigger.disabled = !currentCatName;
        if (activeMemoryAuxiliaryPanel === 'visit' && visitMemoryState.catgirl !== (currentCatName || '')) {
            closeVisitConfirm();
            loadVisitPeers();
        }
    }

    function refreshVisitMemory() {
        loadVisitPeers();
        loadVisitHistory(false);
    }

    function openVisitMemoryPanel() {
        closeVisitDetails();
        closeVisitConfirm();
        visitMemoryState.openPeer = null;
        if (visitSheet) visitSheet.reset();
        showVisitDiscardEntry(false);
        setVisitStatus('memory-visit-status', '');
        loadVisitPeers();
        loadVisitHistory(false);
    }

    function renderVisitMemoryPanel() {
        renderVisitConfirmPlaces();
        renderVisitHistory();
        if (visitMemoryState.details) renderVisitDetails();
    }

    function initVisitMemoryPanel() {
        const panel = document.getElementById('memory-visit-panel');
        if (!panel || !window.NekoUI) return;
        const bind = function (id, handler) {
            const el = document.getElementById(id);
            if (el) el.addEventListener('click', handler);
        };
        visitSheet = initMemorySheet('visit', {
            onToc: function (page) {
                // 「每场记录」记得自己正看着哪一场：从别的页回来还是那一场，已经在看的时候再点才回到清单
                if (page === 'sessions' && visitMemoryState.details) {
                    if (visitSheet.page() === 'session') closeVisitDetails();
                    else visitSheet.show('session', 'sessions');
                    return;
                }
                visitSheet.show(page);
            },
            // 一次只收一层：正等确认的、正填着的举报（写了的字还留着），都没有才轮到关窗
            onEscape: function () {
                if (visitMemoryState.pendingAction) {
                    closeVisitConfirm(true);
                    return true;
                }
                if (visitMemoryState.reportOpenFor && /^sessions?$/.test(visitSheet.page())) {
                    closeVisitReport(visitMemoryState.reportOpenFor);
                    return true;
                }
                return false;
            }
        });
        panel.querySelectorAll('[data-visit-refresh]').forEach(function (button) {
            button.addEventListener('click', refreshVisitMemory);
        });
        bind('memory-visit-forget-all', requestVisitForgetAll);
        bind('memory-visit-discard-unreadable', requestVisitDiscardUnreadable);
        bind('memory-visit-history-more', async function () {
            const before = visitMemoryState.history.length;
            await loadVisitHistory(true);
            // 这一颗在加载时不能点，焦点掉了：接到新出来的第一场上
            const added = visitMemoryState.history[before];
            if (added && document.activeElement === document.body) focusMemorySheet(panel, 'visit:' + added.visit_id);
        });
        bind('memory-visit-details-back', function () {
            closeVisitDetails(true);
        });
        bind('memory-visit-details-retry', loadVisitDetailsPage);
        const turnPage = async function (delta) {
            await stepVisitDetailsPage(delta);
            // 翻页的两颗在加载时不能点，焦点掉了：落到这一页的开头，接着往下读
            if (document.activeElement === document.body) visitSheet.scroller('session').focus({ preventScroll: true });
        };
        bind('memory-visit-details-prev', function () {
            turnPage(-1);
        });
        bind('memory-visit-details-next', function () {
            turnPage(1);
        });
        syncVisitMemoryTrigger();
    }

    function interpolateText(text, options) {
        const values = options && typeof options === 'object' ? options : {};
        return String(text || '').replace(/\{\{\s*([\w.-]+)\s*\}\}/g, function (match, name) {
            if (!Object.prototype.hasOwnProperty.call(values, name)) return match;
            const value = values[name];
            return value === undefined || value === null ? '' : String(value);
        });
    }

    function translate(key, fallback, options) {
        let text = fallback;
        if (window.t) {
            const translated = window.t(key, options || {});
            if (typeof translated === 'string' && translated && translated !== key) {
                text = translated;
            }
        }
        return interpolateText(text, options);
    }

    function setElementText(id, text) {
        const el = document.getElementById(id);
        if (el) {
            el.textContent = text;
        }
    }

    function canExportDesktopLogs() {
        return Boolean(window.nekoHost && typeof window.nekoHost.exportLogs === 'function');
    }

    function clearMemoryExportLogsStatusTimer() {
        if (!memoryExportLogsStatusTimer) return;
        window.clearTimeout(memoryExportLogsStatusTimer);
        memoryExportLogsStatusTimer = 0;
    }

    function getMemoryExportLogsButtonLabel(state) {
        if (state === 'pending') {
            return translate('memory.exportLogsPendingShort', 'Exporting…');
        }
        if (state === 'success') {
            return translate('memory.exportLogsSuccessShort', 'Exported');
        }
        if (state === 'error') {
            return translate('memory.exportLogsErrorShort', 'Failed');
        }
        return translate('memory.exportLogs', 'Export logs');
    }

    function setMemoryExportLogsStatus(message, state, dismissAfterMs) {
        const status = document.getElementById('memory-export-logs-status');
        if (!status) return;
        clearMemoryExportLogsStatusTimer();
        status.textContent = String(message || '');
        status.dataset.state = state || '';
        syncMemoryExportLogsCapability();
        if (dismissAfterMs > 0) {
            memoryExportLogsStatusTimer = window.setTimeout(function () {
                memoryExportLogsStatusTimer = 0;
                setMemoryExportLogsStatus('', '');
            }, dismissAfterMs);
        }
    }

    function syncMemoryExportLogsCapability() {
        const trigger = document.getElementById('memory-export-logs-trigger');
        if (!trigger) return;
        const label = trigger.querySelector('[data-memory-export-label]');
        const status = document.getElementById('memory-export-logs-status');
        const statusState = status ? String(status.dataset.state || '') : '';
        const statusMessage = status ? String(status.textContent || '') : '';
        const available = canExportDesktopLogs();
        trigger.disabled = memoryExportLogsBusy || !available;
        trigger.setAttribute('aria-busy', memoryExportLogsBusy ? 'true' : 'false');
        trigger.dataset.exportState = statusState;
        if (label) label.textContent = getMemoryExportLogsButtonLabel(statusState);
        if (available) {
            trigger.title = statusMessage || translate(
                    'memory.exportLogsReview',
                    'Logs are automatically redacted. Review them before sharing.'
                );
            trigger.setAttribute(
                'aria-label',
                statusMessage || translate('memory.exportLogsAria', 'Export logs')
            );
        } else {
            trigger.title = translate(
                'memory.exportLogsDesktopOnly',
                'Local logs can only be exported from the desktop app.'
            );
            trigger.setAttribute('aria-label', translate(
                'memory.exportLogsDesktopOnlyAria',
                'Export logs (desktop app only)'
            ));
        }
    }

    async function handleMemoryExportLogs() {
        if (memoryExportLogsBusy || !canExportDesktopLogs()) return;
        memoryExportLogsBusy = true;
        setMemoryExportLogsStatus(
            translate('memory.exportLogsPending', 'Preparing logs…'),
            'pending'
        );

        try {
            const result = await window.nekoHost.exportLogs();
            if (result && result.ok && result.cancelled) {
                setMemoryExportLogsStatus('', '');
            } else if (result && result.ok && result.empty) {
                setMemoryExportLogsStatus(
                    translate('memory.exportLogsEmpty', 'No logs were found. A diagnostics note was exported.'),
                    'success',
                    MEMORY_EXPORT_LOGS_SUCCESS_MS
                );
            } else if (result && result.ok) {
                setMemoryExportLogsStatus(
                    translate('memory.exportLogsSuccess', 'Logs exported'),
                    'success',
                    MEMORY_EXPORT_LOGS_SUCCESS_MS
                );
            } else if (result && result.code === 'EXPORT_WRITE_FAILED') {
                setMemoryExportLogsStatus(
                    translate('memory.exportLogsWriteError', 'Could not save to that location. Choose another location and try again.'),
                    'error',
                    MEMORY_EXPORT_LOGS_ERROR_MS
                );
            } else {
                setMemoryExportLogsStatus(
                    translate('memory.exportLogsPackageError', 'Could not package logs. Try again.'),
                    'error',
                    MEMORY_EXPORT_LOGS_ERROR_MS
                );
            }
        } catch (_) {
            setMemoryExportLogsStatus(
                translate('memory.exportLogsPackageError', 'Could not package logs. Try again.'),
                'error',
                MEMORY_EXPORT_LOGS_ERROR_MS
            );
        } finally {
            memoryExportLogsBusy = false;
            syncMemoryExportLogsCapability();
        }
    }

    function initMemoryExportLogs() {
        const trigger = document.getElementById('memory-export-logs-trigger');
        if (!trigger) return;
        trigger.addEventListener('click', handleMemoryExportLogs);
        window.addEventListener('localechange', syncMemoryExportLogsCapability);
        window.addEventListener('pagehide', clearMemoryExportLogsStatusTimer);
        window.addEventListener('beforeunload', clearMemoryExportLogsStatusTimer);
        syncMemoryExportLogsCapability();
    }

    function getTutorialResetNoticeTitle() {
        return translate('memory.tutorialReset', 'Tutorial');
    }

    // 正开着的那一张重置结果提示，没有时是 null
    let openTutorialResetNotice = null;

    // 新手引导重置的结果提示：用全站共用的弹窗（common_dialogs.js 的 showAlert，日夜的样子都归样式库）。
    // 同一时刻只留一张：后来的把前一张关掉，前一张的 Promise 照样有结果，焦点最后回到最早点的那颗按钮上。
    function showTutorialResetNotice(message, options) {
        const title = (options && options.title) || getTutorialResetNoticeTitle();
        const previous = openTutorialResetNotice;
        const focusOrigin = previous ? previous.focusOrigin : document.activeElement;
        if (previous) {
            // 点遮罩就是「不按按钮地关掉」。它自己还要淡出一会儿：先把它从页面上拿掉，两层遮罩不叠着
            // （共用弹窗收尾时会先看它还在不在页面里，前一张的 Promise 照样给结果）
            previous.overlay.click();
            previous.overlay.remove();
            // 共用弹窗关掉时把焦点还给它打开那一刻焦点所在的地方：先放回最早那颗按钮，不然会还给前一张里已经没了的「确定」
            if (focusOrigin && focusOrigin.isConnected) focusOrigin.focus({ preventScroll: true });
        }
        const closed = window.showAlert(String(message || ''), title);
        // 上一句返回时弹窗已经挂进页面，是最后一个
        const notice = { overlay: document.body.lastElementChild, focusOrigin: focusOrigin };
        openTutorialResetNotice = notice;
        return closed.then(function (result) {
            if (openTutorialResetNotice === notice) openTutorialResetNotice = null;
            return result;
        });
    }

    function isCompactRolePanelMode() {
        return memoryRoleCompactMediaQuery ? memoryRoleCompactMediaQuery.matches : true;
    }

    function syncMemoryRoleTriggerLabel() {
        const trigger = document.getElementById('memory-role-panel-trigger');
        const node = document.getElementById('memory-compact-current-role-name');
        if (!trigger) return;
        const libraryLabel = translate('memory.compactLibraryLabel', '角色列表');
        const roleName = node ? String(node.textContent || '').trim() : '';
        const label = roleName ? `${libraryLabel} · ${roleName}` : libraryLabel;
        trigger.setAttribute('aria-label', label);
    }

    function setMemoryCurrentRoleName(name) {
        const normalized = String(name || '');
        const node = document.getElementById('memory-compact-current-role-name');
        if (node) node.textContent = normalized;
        syncMemoryRoleTriggerLabel();
        renderMemoryHerFace(normalized);
    }

    function loadMemoryHerCardFaces() {
        if (!memoryHerCardFaces) {
            const request = fetch(MEMORY_HER_CARD_FACES_URL)
                .then(function (response) {
                    if (!response.ok) throw new Error('card faces: ' + response.status);
                    return response.json();
                })
                .then(function (data) {
                    if (!data || !data.success || !Array.isArray(data.names)) throw new Error('card faces: no list');
                    return new Set(data.names);
                })
                .catch(function (error) {
                    // 名单没取到：不记住这一回，下一次再问。错照样往外抛：没取到不等于「这位没有卡面」，
                    // 问的人这一回先摆占位，但不要把它当成结果记下来
                    if (memoryHerCardFaces === request) memoryHerCardFaces = null;
                    throw error;
                });
            memoryHerCardFaces = request;
        }
        return memoryHerCardFaces;
    }

    // 她的图从哪来，能换的一处：给名字，交回一个 Promise，结果是图的地址，没有图是 null。
    // 名单没取到时这个 Promise 是失败的（不是 null）：只有名单取到了、里面确实没有这一位，才算没有图。
    // 默认是这位角色的卡面。页头下面那一条里的小圆像问它，印记面板里的大卡面也问它；
    // 换掉 window.nekoMemoryHer.image 就换了图的来源。
    function resolveMemoryHerImage(name) {
        const catName = String(name || '');
        if (!catName) return Promise.resolve(null);
        return loadMemoryHerCardFaces().then(function (names) {
            return names.has(catName)
                ? '/api/characters/catgirl/' + encodeURIComponent(catName) + '/card-face'
                : null;
        });
    }

    window.nekoMemoryHer = { image: resolveMemoryHerImage };

    function renderMemoryHerFace(name) {
        const face = document.getElementById('memory-her-face');
        if (!face) return;
        // 每换一次图领一个号。后面的每一步（地址问到了、图加载好了、淡入完了）都先看自己还是不是最新的号：
        // 不是了就什么都不碰。圆里的图只归最新的那一次管，早先那几次留下的回调动不了它。
        const token = ++memoryHerFaceToken;
        const isLatest = function () {
            return token === memoryHerFaceToken;
        };
        // 圆里只留这一张（null：一张都不留）
        const keepOnly = function (keep) {
            Array.from(face.querySelectorAll('img')).forEach(function (img) {
                if (img !== keep) img.remove();
            });
        };
        const showEmpty = function () {
            keepOnly(null);
            face.dataset.state = 'empty';
        };
        Promise.resolve()
            .then(function () {
                return name ? window.nekoMemoryHer.image(name) : null;
            })
            .catch(function () {
                return null;
            })
            .then(function (url) {
                if (!isLatest()) return;
                if (!url) {
                    showEmpty();
                    return;
                }
                // 要的这一张已经在圆里了（上面可能还盖着一张正在淡入的别人的图）：留它，别的都拿掉，不重新加载
                const shown = Array.from(face.querySelectorAll('img')).find(function (img) {
                    return img.dataset.herImage === url;
                });
                if (shown) {
                    keepOnly(shown);
                    face.dataset.state = 'image';
                    return;
                }
                // 新图到了才换：旧图一直留在下面，中间不露空白
                const next = new Image();
                next.alt = '';
                next.draggable = false;
                next.dataset.herImage = url;
                next.addEventListener('load', function () {
                    if (!isLatest()) return;
                    const hadImage = Boolean(face.querySelector('img'));
                    face.appendChild(next);
                    face.dataset.state = 'image';
                    const reducedMotion = Boolean(
                        window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches
                    );
                    if (!hadImage || reducedMotion) {
                        keepOnly(next);
                        return;
                    }
                    // 新图淡入完了，把下面的旧图拿掉。淡入完的事件没来时由定时器兜底：
                    // 先到的那一个收尾，并把另一个撤掉
                    let fallback = 0;
                    const settle = function () {
                        window.clearTimeout(fallback);
                        next.removeEventListener('animationend', settle);
                        if (isLatest()) keepOnly(next);
                    };
                    next.addEventListener('animationend', settle);
                    fallback = window.setTimeout(settle, MEMORY_HER_FACE_SETTLE_AFTER_MS);
                });
                next.addEventListener('error', function () {
                    if (isLatest()) showEmpty();
                });
                next.src = String(url);
            });
    }

    function syncMemoryRolePanelPosition() {
        // 五个浮动面板的顶边：贴着页头下沿
        const header = document.querySelector('.container-header');
        if (header) {
            const floatingTop = Math.ceil(header.getBoundingClientRect().bottom) + MEMORY_FLOATING_PANEL_GAP + 'px';
            if (memoryFloatingPanelTop !== floatingTop) {
                memoryFloatingPanelTop = floatingTop;
                document.body.style.setProperty('--memory-floating-panel-top', floatingTop);
            }
        }
        // 角色浮层：贴着名字按钮的下沿，左边和它对齐
        const panel = document.getElementById('memory-role-panel');
        const trigger = document.getElementById('memory-role-panel-trigger');
        if (!panel || !trigger) return;
        const bounds = trigger.getBoundingClientRect();
        const nextTop = Math.ceil(bounds.bottom) + MEMORY_ROLE_PANEL_GAP + 'px';
        const nextLeft = Math.max(MEMORY_ROLE_PANEL_EDGE, Math.floor(bounds.left)) + 'px';
        if (memoryRolePanelTop !== nextTop) {
            memoryRolePanelTop = nextTop;
            panel.style.setProperty('--memory-role-panel-top', nextTop);
        }
        if (memoryRolePanelLeft !== nextLeft) {
            memoryRolePanelLeft = nextLeft;
            panel.style.setProperty('--memory-role-panel-left', nextLeft);
        }
    }

    function scheduleMemoryRolePanelPositionSync() {
        if (memoryRolePanelPositionFrame) return;
        memoryRolePanelPositionFrame = window.requestAnimationFrame(function () {
            memoryRolePanelPositionFrame = 0;
            syncMemoryRolePanelPosition();
        });
    }

    function teardownMemoryRolePanelPositionSync() {
        if (memoryRolePanelPositionFrame) {
            window.cancelAnimationFrame(memoryRolePanelPositionFrame);
            memoryRolePanelPositionFrame = 0;
        }
        if (memoryRolePanelResizeObserver) {
            memoryRolePanelResizeObserver.disconnect();
            memoryRolePanelResizeObserver = null;
        }
    }

    // 浮在页面上的东西出现和收起：五个浮动面板和它们的遮罩、更改存储位置、角色列表、「记忆管理」菜单，
    // 还有印记脚本管的边窗和来由抽屉，都走下面两个函数。出现是样式库的 .nk-surface-enter，收起是 NekoUI.playLeave。
    // hidden 在点下去的那一刻就改好：测试、页面引导、别的脚本都靠它判断开没开。淡出的那一小会儿靠
    // memory_browser_panels.css 里 [hidden].nk-surface-leave 那一条还画着，点不到，也聚焦不进去。
    const memorySurfaceLeaves = new WeakMap();

    function showMemorySurface(element) {
        if (!element) return;
        const leaving = memorySurfaceLeaves.get(element);
        if (!element.hidden && !leaving) return;
        if (leaving) leaving.cancel();
        memorySurfaceLeaves.delete(element);
        // 收到一半又打开：直接站住，不从头再进一次场
        element.classList.toggle('nk-surface-enter', !leaving);
        element.inert = false;
        element.hidden = false;
    }

    // atOnce：不淡出，当场让开（同一个位置上马上要换上另一张面板）
    function hideMemorySurface(element, atOnce) {
        if (!element) return;
        const ui = window.NekoUI;
        if (atOnce || !ui || typeof ui.playLeave !== 'function') {
            const leaving = memorySurfaceLeaves.get(element);
            if (leaving) leaving.cancel();
            memorySurfaceLeaves.delete(element);
            element.inert = false;
            element.hidden = true;
            return;
        }
        if (element.hidden) return;
        element.style.setProperty('--memory-surface-display', window.getComputedStyle(element).display);
        element.hidden = true;
        element.inert = true;
        let gone = false;
        const leaving = ui.playLeave(element, function () {
            gone = true;
            memorySurfaceLeaves.delete(element);
            element.classList.remove('nk-surface-leave');
            element.inert = false;
        });
        // 减少动效时上一句当场就收完了
        if (!gone) memorySurfaceLeaves.set(element, leaving);
    }

    window.nekoMemorySurface = { show: showMemorySurface, hide: hideMemorySurface };

    function setMemoryRolePanelOpen(open, restoreFocus) {
        const trigger = document.getElementById('memory-role-panel-trigger');
        const panel = document.getElementById('memory-role-panel');
        if (!trigger || !panel) return;

        syncMemoryRolePanelPosition();
        const shouldOpen = Boolean(open && isCompactRolePanelMode());
        // 收起以前键盘的焦点还在列表里（用键盘选了一位，选完列表收起）：列表一藏焦点就没处落了，交回名字那颗按钮。
        // 焦点不在列表里的收起不动焦点：页面刚打开时的自动选中、导入以后的后台选中、点了别处。
        const active = document.activeElement;
        const keyboardFocusInside = !shouldOpen && !!active && panel.contains(active) && active.matches(':focus-visible');
        if (shouldOpen) showMemorySurface(panel);
        else hideMemorySurface(panel);
        panel.classList.toggle('is-open', shouldOpen);
        trigger.setAttribute('aria-expanded', shouldOpen ? 'true' : 'false');
        document.body.classList.toggle('memory-role-panel-open', shouldOpen);
        if (!shouldOpen && (restoreFocus || keyboardFocusInside)) {
            trigger.focus();
        }
    }

    function initMemoryRolePanel() {
        const trigger = document.getElementById('memory-role-panel-trigger');
        const panel = document.getElementById('memory-role-panel');
        if (!trigger || !panel || memoryRolePanelInitialized) return;
        memoryRolePanelInitialized = true;

        document.body.dataset.memoryLayout = 'compact';
        setMemoryRolePanelOpen(false, false);
        window.addEventListener('resize', scheduleMemoryRolePanelPositionSync);
        window.addEventListener('localechange', scheduleMemoryRolePanelPositionSync);
        if (window.ResizeObserver) {
            memoryRolePanelResizeObserver = new ResizeObserver(
                scheduleMemoryRolePanelPositionSync
            );
            // 页头变高、页头下面那一条变了样（窗口变窄折成两行、换语言、名字变长），两处顶边都要重量
            [
                document.querySelector('.container-header'),
                document.getElementById('memory-bar'),
            ].forEach(function (node) {
                if (node) memoryRolePanelResizeObserver.observe(node);
            });
        }
        trigger.addEventListener('click', function () {
            setMemoryRolePanelOpen(trigger.getAttribute('aria-expanded') !== 'true', false);
        });
        document.addEventListener('keydown', function (event) {
            if (event.key === 'Escape' && trigger.getAttribute('aria-expanded') === 'true') {
                event.preventDefault();
                setMemoryRolePanelOpen(false, true);
            }
        });
        document.addEventListener('click', function (event) {
            const unsavedSwitchDialog = document.getElementById('memory-unsaved-switch-dialog');
            if (
                trigger.getAttribute('aria-expanded') === 'true'
                && !document.body.classList.contains('is-memory-switch-confirming')
                && !document.body.classList.contains('page-tutorial-running')
                && !trigger.contains(event.target)
                && !panel.contains(event.target)
                && (!unsavedSwitchDialog || !unsavedSwitchDialog.contains(event.target))
            ) {
                setMemoryRolePanelOpen(false, false);
            }
        });
        syncMemoryRoleTriggerLabel();
        // 名字只占一行：这一条放不下时截断，指针移到这颗按钮上（或键盘聚焦）时滚动着露出后半截
        if (window.NekoUI && typeof window.NekoUI.attachMarquee === 'function') {
            window.NekoUI.attachMarquee(document.getElementById('memory-compact-current-role-name'), trigger);
        }
        window.setTimeout(function () {
            const face = document.getElementById('memory-her-face');
            if (face && face.dataset.state === 'pending') renderMemoryHerFace(currentCatName);
        }, MEMORY_HER_FACE_EMPTY_AFTER_MS);
    }

    // 「记忆管理」：页头下面那一条右端的按钮，点了在它下方弹出一张小菜单。
    // 菜单里的四行就是原来的入口按钮，各自的脚本照旧管它们点了做什么；最下面的 #memory-manage-extra 是留给
    // 当前页签的空位（页签的脚本往里放自己的按钮，离开时拿走）。这里只管菜单的开合和焦点。
    function initMemoryManageMenu() {
        const trigger = document.getElementById('memory-manage-trigger');
        const menu = document.getElementById('memory-manage-menu');
        const sidePanel = document.getElementById('memory-side-panel');
        if (!trigger || !menu) return;

        const isOpen = function () {
            return !menu.hidden;
        };
        // 菜单最高到窗口下沿，底下留的空和它离按钮的那一点空一样多：还剩多高告诉样式表，
        // 窗口矮得放不下时菜单在自己里面滚，最后一行也够得着
        const fitToWindow = function () {
            if (!isOpen()) return;
            const gap = menu.offsetTop - trigger.offsetHeight;
            const top = menu.offsetParent.getBoundingClientRect().top + menu.offsetTop;
            const room = Math.max(0, Math.floor(window.innerHeight - top - gap));
            menu.style.setProperty('--memory-manage-menu-room', room + 'px');
        };
        const setOpen = function (open, restoreFocus) {
            if (open) showMemorySurface(menu);
            else hideMemorySurface(menu);
            trigger.setAttribute('aria-expanded', open ? 'true' : 'false');
            fitToWindow();
            if (!open && restoreFocus) trigger.focus({ preventScroll: true });
        };
        // 焦点没落在一个看得见的控件上：掉到了页面上（原来聚焦的那一行被重画掉了），或者还留在收起来的菜单里
        const focusIsAdrift = function () {
            const active = document.activeElement;
            return !active || active === document.body || menu.contains(active);
        };

        trigger.addEventListener('click', function () {
            setOpen(!isOpen(), false);
        });
        window.addEventListener('resize', fitToWindow);
        // 行自己的点击处理先跑完（它们直接挂在按钮上），这里再把菜单收起来
        menu.addEventListener('click', function (event) {
            const item = event.target.closest('button');
            if (!item || item.disabled) return;
            setOpen(false, false);
            if (sidePanel && item.getAttribute('aria-controls') === sidePanel.id && !sidePanel.hidden) {
                // 边窗（记忆保险箱、角色初始设定）打开以后把焦点放进去，Escape 能照旧收起它
                sidePanel.focus({ preventScroll: true });
            } else if (focusIsAdrift()) {
                // 这一行自己没把焦点带到别处（打开浮动面板的那几行会带进面板里）：交回「记忆管理」
                trigger.focus({ preventScroll: true });
            }
        });
        document.addEventListener('click', function (event) {
            if (isOpen() && !menu.contains(event.target) && !trigger.contains(event.target)) setOpen(false, false);
        });
        // 抢在别的 Escape 处理前面：菜单开着时先收菜单，一次只关一层
        document.addEventListener('keydown', function (event) {
            if (event.key !== 'Escape' || !isOpen()) return;
            event.preventDefault();
            event.stopPropagation();
            setOpen(false, true);
        }, true);
        menu.addEventListener('focusout', function (event) {
            const next = event.relatedTarget;
            if (isOpen() && next && !menu.contains(next) && !trigger.contains(next)) setOpen(false, false);
        });

        // 边窗收起来以后，原来的入口按钮在收着的菜单里聚不了焦：焦点交给「记忆管理」
        if (sidePanel && window.MutationObserver) {
            let sideWasOpen = !sidePanel.hidden;
            new MutationObserver(function () {
                if (!sidePanel.hidden) {
                    sideWasOpen = true;
                    return;
                }
                if (!sideWasOpen) return;
                sideWasOpen = false;
                if (focusIsAdrift() || sidePanel.contains(document.activeElement)) {
                    trigger.focus({ preventScroll: true });
                }
            }).observe(sidePanel, { attributes: true, attributeFilter: ['hidden'] });
        }
    }

    function getMemoryAuxiliaryPanel(name) {
        return document.getElementById('memory-' + name + '-panel');
    }

    function repetitionInsightLanguageFromLocale() {
        const raw = String(
            (window.i18n && window.i18n.language)
            || document.documentElement.lang
            || 'en'
        ).replace('_', '-').toLowerCase();
        if (raw === 'zh-tw' || raw === 'zh-hant') return 'zh-TW';
        if (raw === 'zh' || raw === 'zh-cn' || raw === 'zh-hans') return 'zh-CN';
        const base = raw.split('-')[0];
        return ['en', 'es', 'pt', 'ru', 'ja', 'ko'].includes(base) ? base : 'en';
    }

    function repetitionInsightUsableMessageCount(summary) {
        // The local analysis budget can narrow the selected range, so
        // `assistant_message_count` is what the user asked for while
        // `analyzed_message_count` is what was actually mined. Minimum-sample
        // checks must use the latter: narrowed to one or two replies the
        // three-message threshold is impossible to satisfy, and reporting
        // "no candidates found" would read as an absence rather than as a
        // sample too small to evaluate.
        const source = summary || {};
        const analyzed = source.analyzed_message_count;
        if (analyzed !== undefined && analyzed !== null) return Number(analyzed) || 0;
        return Number(source.assistant_message_count || 0) || 0;
    }

    function repetitionInsightCandidateKey(candidate) {
        return String(candidate.language || '') + '\u0000' + String(candidate.normalized_phrase || '');
    }

    function repetitionInsightAssociations(candidate) {
        if (!repetitionInsightsReport || !Array.isArray(repetitionInsightsReport.associations)) {
            return [];
        }
        const key = repetitionInsightCandidateKey(candidate);
        return repetitionInsightsReport.associations.filter(function (association) {
            return repetitionInsightCandidateKey(association) === key;
        });
    }

    function setRepetitionInsightsStatus(key, fallback, kind, options) {
        repetitionInsightsStatus = key
            ? { key: key, fallback: fallback, kind: kind || '', options: options || {} }
            : null;
        refreshRepetitionInsightsStatus();
    }

    function refreshRepetitionInsightsStatus() {
        const status = document.getElementById('memory-insights-status');
        if (!status) return;
        status.textContent = repetitionInsightsStatus
            ? translate(
                repetitionInsightsStatus.key,
                repetitionInsightsStatus.fallback,
                repetitionInsightsStatus.options
            )
            : '';
        status.className = 'memory-insights-status'
            + (repetitionInsightsStatus && repetitionInsightsStatus.kind
                ? ' is-' + repetitionInsightsStatus.kind
                : '');
    }

    // The recent-memory buttons only cover characters that have a recent.json.
    // A configured character, or one restored from a cloud snapshot carrying
    // time-indexed history without the optional recent file, is analyzable but
    // has no button, so the identity list has to supply it.
    let repetitionInsightExtraCharacters = [];
    // IN FLIGHT, not "has ever succeeded". Latching a successful load for
    // the life of the page meant a character created, renamed, restored or
    // deleted while this window stayed open never reached the selector --
    // permanently, since nothing cleared it. That is the ordinary case in
    // the Electron multi-window flow, where the window that edits
    // characters is not the window showing this panel.
    let repetitionInsightCharactersInFlight = false;
    // When the list last loaded. Zero means never.
    let repetitionInsightCharactersLoadedAt = 0;
    // Retry a failed identity load, but rate-limit it: the loader runs on every
    // panel sync, so a dead endpoint would be re-hit on each character switch
    // and each analyze start/stop. A time window rather than an attempt count --
    // an attempt count is spent by the three syncs that fire during bootstrap,
    // ~126ms apart, so a momentary blip at page load would give up permanently.
    let repetitionInsightCharacterThrottleUntil = 0;
    const REPETITION_INSIGHT_CHARACTER_THROTTLE_MS = 5000;
    // How long a loaded list is trusted before the next panel sync
    // refetches it. Short enough that an identity change shows up on the
    // next look, long enough that repeated syncs do not each hit the
    // endpoint.
    const REPETITION_INSIGHT_CHARACTER_TTL_MS = 30000;

    // The panel analyses a CHARACTER; the editor opens a FILE. Those are the
    // same identity for anyone with a recent.json, and the panel piggybacked on
    // `currentCatName` on that assumption. The identity list breaks it: a
    // configured or imported character with time-indexed history and no
    // recent.json is analysable but has no file to open, so picking it used to
    // leave `currentCatName` untouched and silently analyse whatever the editor
    // still had open. The panel keeps its own target for exactly that case.
    let repetitionInsightsCharacterOverride = '';
    // A range change that FAILED still counts as "the user asked for a report".
    // Dropping the stale report on error is right, but it also made the next
    // range change take the no-report path -- which issues no request and
    // silently wipes the red error, so the selector stopped being a retry.
    let repetitionInsightsRangeRetryPending = false;
    // Storage not settled (selection required, migration pending, recovery).
    // The insights panel used to be disarmed by accident: the limited state
    // blanks `currentCatName`, and every insights control gated on it. A
    // panel-owned target re-arms them, so the lockdown has to be explicit --
    // "clear anti-repeat statistics" writes to disk, and must not run while a
    // migration is still in flight.
    // Starts LOCKED: the flag is lowered only once the storage bootstrap has
    // reported a settled root. Starting unlocked left the whole await window --
    // during which the panel is already interactive -- outside the lockdown.
    let memoryStorageLimited = true;

    function repetitionInsightsTarget() {
        return repetitionInsightsCharacterOverride || currentCatName || '';
    }

    async function loadRepetitionInsightCharacters() {
        // Not before storage settles. `initRepetitionInsights` runs BEFORE
        // `await initStorageLocationPanel()`, so a request issued here would
        // answer for the PRE-settle root -- and the latch below only clears on
        // failure, so a successful stale load would stick for the life of the
        // page, hiding every character in the settled root that has no
        // `recent.json` to fall back on.
        if (memoryStorageLimited) return;
        if (repetitionInsightCharactersInFlight) return;
        if (Date.now() < repetitionInsightCharacterThrottleUntil) return;
        // A bounded TTL rather than a permanent latch. Overlapping syncs
        // still collapse into one request through the in-flight flag,
        // and this is not a poll: the fetch only happens when something
        // syncs the panel, which is the same action that would reveal a
        // stale list.
        if (repetitionInsightCharactersLoadedAt
            && Date.now() - repetitionInsightCharactersLoadedAt
                < REPETITION_INSIGHT_CHARACTER_TTL_MS) return;
        repetitionInsightCharactersInFlight = true;
        let loaded = false;
        try {
            const response = await fetch('/api/memory/insight_characters');
            if (!response.ok) return;
            const data = await response.json();
            if (!data || !Array.isArray(data.characters)) return;
            repetitionInsightExtraCharacters = data.characters
                .map(function (name) { return String(name || '').trim(); })
                .filter(Boolean);
            loaded = true;
            syncRepetitionInsightsCharacterSelect();
        } catch (error) {
            // Best effort: the button-derived list still works without it.
            console.error('Failed to load analyzable characters:', error);
        } finally {
            // Latch a SUCCESSFUL load. The flag stays set across the await, so
            // overlapping syncs still collapse into one request, but a transient
            // failure must not silence the selector for the rest of the window's
            // life -- the identities it carries have no file-list button to fall
            // back on.
            //
            // This is a THROTTLE, not a scheduled retry, and the name says so.
            // Nothing sets a timer here, deliberately: opening the insights
            // panel calls syncRepetitionInsightsControls, and the selector is
            // only visible inside that panel -- so the action that would reveal
            // a stale list is the same action that reloads it. A timer would
            // instead poll a dead endpoint every few seconds for the life of an
            // idle tab, logging each failure. The throttle keeps a persistently
            // dead endpoint down to one request every few seconds rather than
            // one per sync.
            repetitionInsightCharactersInFlight = false;
            if (loaded) {
                repetitionInsightCharactersLoadedAt = Date.now();
            } else {
                repetitionInsightCharacterThrottleUntil = Date.now()
                    + REPETITION_INSIGHT_CHARACTER_THROTTLE_MS;
            }
        }
    }

    function repetitionInsightCharacterEntries() {
        const entries = Array.from(document.querySelectorAll('#memory-file-list .cat-btn[data-filename]'))
            .map(function (button) {
                return {
                    name: String(button.dataset.catname || '').trim(),
                    filename: String(button.dataset.filename || '').trim()
                };
            })
            .filter(function (entry) { return entry.name && entry.filename; });
        const seen = new Set(entries.map(function (entry) { return entry.name; }));
        repetitionInsightExtraCharacters.forEach(function (name) {
            if (!name || seen.has(name)) return;
            seen.add(name);
            // No filename: the selector already handles that shape -- it is how
            // the current character is added -- and only switching the editor
            // needs a file.
            entries.push({ name: name, filename: '' });
        });
        return entries;
    }

    function syncRepetitionInsightsCharacterSelect() {
        const select = document.getElementById('memory-insights-character-select');
        if (!select) return;
        const entries = repetitionInsightCharacterEntries();
        const target = repetitionInsightsTarget();
        if (target && !entries.some(function (entry) { return entry.name === target; })) {
            entries.unshift({ name: target, filename: '' });
        }
        const noCharacterLabel = translate(
            'memory.repetitionInsightsNoCharacter',
            'No character selected'
        );
        const signature = JSON.stringify({ entries: entries, noCharacterLabel: noCharacterLabel });
        if (select.dataset.entries !== signature) {
            select.textContent = '';
            if (!target) {
                const placeholder = document.createElement('option');
                placeholder.value = '';
                placeholder.textContent = noCharacterLabel;
                placeholder.disabled = true;
                select.appendChild(placeholder);
            }
            entries.forEach(function (entry) {
                const option = document.createElement('option');
                option.value = entry.name;
                option.dataset.filename = entry.filename;
                option.textContent = entry.name;
                select.appendChild(option);
            });
            select.dataset.entries = signature;
        }
        select.value = target;
        select.disabled = repetitionInsightsBusy || memoryStorageLimited
            || !!window._memoryImportInProgress || !entries.length;
        syncRepetitionInsightsSelects();
    }

    // 读值、改值、能不能点都还认藏着的原生下拉；界面上的是样式库的下拉，在那里选了就改原生的值、发 change
    function wearRepetitionInsightsSelect(host) {
        const native = document.getElementById(host.dataset.insightsSelect);
        const worn = window.NekoUI.createSelect({
            options: [],
            value: native.value,
            ariaLabelKey: REPETITION_INSIGHTS_SELECT_LABELS[native.id],
            onChange: function (value) {
                native.value = value;
                native.dispatchEvent(new Event('change', { bubbles: true }));
            }
        });
        const help = REPETITION_INSIGHTS_SELECT_HELP[native.id];
        if (help) worn.element.setAttribute('aria-describedby', help);
        host.appendChild(worn.element);
        repetitionInsightsSelects.set(native, { worn: worn, signature: '' });
    }

    // 原生的变了（选项、文字、值、能不能点），抄给界面上的那一个
    function syncRepetitionInsightsSelects() {
        repetitionInsightsSelects.forEach(function (entry, native) {
            const options = Array.from(native.options).map(function (option) {
                return { value: option.value, label: option.textContent };
            });
            const signature = JSON.stringify(options);
            if (signature !== entry.signature) {
                entry.signature = signature;
                entry.worn.setOptions(options);
            }
            if (entry.worn.getValue() !== native.value) entry.worn.setValue(native.value);
            entry.worn.setDisabled(native.disabled);
        });
    }

    function syncRepetitionInsightsControls() {
        loadRepetitionInsightCharacters();
        const analyze = document.getElementById('memory-insights-analyze');
        const clear = document.getElementById('memory-insights-clear');
        const exportButton = document.getElementById('memory-insights-export');
        const resetEffects = document.getElementById('memory-insights-reset-effects');
        const filterIds = [
            'memory-insights-query',
            'memory-insights-coverage-filter',
            'memory-insights-effect-filter'
        ];
        const scopeIds = [
            'memory-insights-language',
            'memory-insights-limit'
        ];
        // Same three locks the character dropdown carries. Analyze reads from the
        // store and "clear anti-repeat statistics" WRITES to it, so neither may
        // run while an import is replacing the very files they touch.
        const ready = !memoryStorageLimited && !window._memoryImportInProgress
            && !!repetitionInsightsTarget();
        const asked = Boolean(repetitionInsightsReport);
        if (analyze) {
            // 检查过一次就不再是这一屏最要紧的那一颗：换成次按钮「重新检查」
            const label = analyze.querySelector('span');
            const key = asked ? 'memory.repetitionInsightsAnalyzeAgain' : 'memory.repetitionInsightsAnalyze';
            label.setAttribute('data-i18n', key);
            label.textContent = translate(key, asked ? 'Check again' : 'Check');
            analyze.classList.toggle('nk-btn--primary', !asked);
            analyze.classList.toggle('nk-btn--secondary', asked);
            analyze.classList.toggle('nk-btn--sm', asked);
            analyze.setAttribute('aria-busy', repetitionInsightsBusy ? 'true' : 'false');
            analyze.disabled = repetitionInsightsBusy || !ready;
        }
        if (clear) clear.disabled = repetitionInsightsBusy || !repetitionInsightsReport;
        if (exportButton) exportButton.disabled = repetitionInsightsBusy || !repetitionInsightsReport;
        [clear, exportButton].forEach(function (button) {
            if (button) button.hidden = !asked;
        });
        if (resetEffects) {
            resetEffects.disabled = repetitionInsightsBusy || !ready;
        }
        filterIds.forEach(function (id) {
            const control = document.getElementById(id);
            if (control) control.disabled = repetitionInsightsBusy || !repetitionInsightsReport;
        });
        scopeIds.forEach(function (id) {
            const control = document.getElementById(id);
            // Changing the scope re-runs the analysis, so it belongs behind the
            // same lock as the Analyze button rather than staying live while
            // everything around it is disabled.
            if (control) control.disabled = repetitionInsightsBusy || !ready;
        });
        // 没挑过语言、也还没有结果时跟着界面语言。首次打开时 localechange 可能比监听挂上得早，这里再对一次
        const language = document.getElementById('memory-insights-language');
        if (language && !repetitionInsightsLanguageTouched && !asked && !repetitionInsightsBusy) {
            language.value = repetitionInsightLanguageFromLocale();
        }
        syncRepetitionInsightsCharacterSelect();
        renderRepetitionInsightsInvite();
        notifyHabitualPhrasePanel(false);
    }

    // The habitual-phrase section (memory_habitual_phrases.js) follows the same
    // target and the same storage / import locks as the analyzer around it.
    // `reload` asks it to refetch even when neither changed: the panel opened.
    function notifyHabitualPhrasePanel(reload) {
        document.dispatchEvent(new CustomEvent('neko:habitual-phrases-target', {
            detail: {
                name: repetitionInsightsTarget(),
                ready: !memoryStorageLimited && !window._memoryImportInProgress,
                reload: !!reload
            }
        }));
    }

    function setRepetitionInsightsBusy(busy) {
        const panel = document.getElementById('memory-insights-panel');
        const active = document.activeElement;
        if (busy && !repetitionInsightsBusy && panel && active !== panel && panel.contains(active)) {
            repetitionInsightsHeldFocus = active;
        }
        repetitionInsightsBusy = !!busy;
        syncRepetitionInsightsControls();
        const held = repetitionInsightsHeldFocus;
        if (!held) return;
        if (busy) {
            // 停着焦点的那一样禁用了：先挪到面板自己身上，Esc 和 Tab 还归这个窗
            if (held.disabled) panel.focus({ preventScroll: true });
            return;
        }
        repetitionInsightsHeldFocus = null;
        if (document.activeElement === panel && !held.disabled) held.focus({ preventScroll: true });
    }

    function appendRepetitionInsightsEmptyState(container, key, fallback) {
        container.appendChild(memorySheetElement('p', 'memory-sheet-hint', translate(key, fallback)));
    }

    function exportableRepetitionInsightCandidates() {
        if (!repetitionInsightsReport || !Array.isArray(repetitionInsightsReport.candidates)) {
            return [];
        }
        return repetitionInsightsReport.candidates.filter(function (candidate) {
            return candidate
                && candidate.status === 'pending'
                && !repetitionInsightsIgnored.has(repetitionInsightCandidateKey(candidate));
        });
    }

    function visibleRepetitionInsightCandidates() {
        const queryControl = document.getElementById('memory-insights-query');
        const coverageControl = document.getElementById('memory-insights-coverage-filter');
        const effectControl = document.getElementById('memory-insights-effect-filter');
        const query = String(queryControl ? queryControl.value : '').trim().toLocaleLowerCase();
        const coverage = coverageControl ? coverageControl.value : 'all';
        const effectStatus = effectControl ? effectControl.value : 'all';
        return exportableRepetitionInsightCandidates().filter(function (candidate) {
            const rules = Array.isArray(candidate.covered_by_rule_ids)
                ? candidate.covered_by_rule_ids.filter(Boolean)
                : [];
            if (coverage === 'covered' && !rules.length) return false;
            if (coverage === 'uncovered' && rules.length) return false;
            const processed = repetitionInsightAssociations(candidate).length > 0;
            if (effectStatus === 'processed' && !processed) return false;
            if (effectStatus === 'residual' && processed) return false;
            if (!query) return true;
            return [candidate.phrase, candidate.normalized_phrase].concat(rules)
                .some(function (value) {
                    return String(value || '').toLocaleLowerCase().includes(query);
                });
        });
    }

    function appendRepetitionEffectMetric(container, value, key, fallback, options) {
        const settings = options || {};
        const metric = memorySheetElement('div', 'memory-insights-effect-metric');
        if (settings.highlight) metric.classList.add('is-highlight');
        if (settings.warning) metric.classList.add('is-warning');
        metric.appendChild(memorySheetElement('dt', '', translate(key, fallback, settings.translationOptions || {})));
        metric.appendChild(memorySheetElement('dd', '', settings.displayValue === undefined
            ? String(Number(value || 0))
            : settings.displayValue));
        container.appendChild(metric);
        return metric;
    }

    function renderRepetitionInsightsEffectiveness() {
        const container = document.getElementById('memory-insights-effectiveness');
        if (!container) return;
        container.textContent = '';
        if (!repetitionInsightsReport) return;
        const effects = repetitionInsightsReport.effectiveness || {};
        const parameters = repetitionInsightsReport.parameters || {};
        // Two scopes reach this panel. Message-scoped aggregates exist only when
        // the persisted replies carried runtime response IDs; otherwise the
        // backend answers with the day-scoped aggregate, which must not be
        // labelled "the latest N replies".
        const messageScoped = effects.scope_type === 'assistant_messages';
        const title = memorySheetElement('h5', 'memory-insights-section-title');
        if (messageScoped) {
            const scopeLimit = Number(
                effects.assistant_message_limit
                || parameters.assistant_message_limit
                || 0
            );
            title.textContent = translate(
                'memory.repetitionInsightsEffectivenessTitle',
                'Anti-repeat handling in the latest {{count}} replies',
                { count: scopeLimit }
            );
        } else {
            title.textContent = translate(
                'memory.repetitionInsightsEffectivenessTitleDays',
                'Anti-repeat handling over the last {{count}} days',
                { count: Number(effects.period_days || 0) }
            );
        }
        container.appendChild(title);
        if (effects.query_failed === true) {
            appendRepetitionInsightsEmptyState(
                container,
                'memory.repetitionInsightsEffectsUnavailable',
                'Anti-repeat records could not be read. Try checking again.'
            );
            return;
        }
        if (effects.source_available === false) {
            appendRepetitionInsightsEmptyState(
                container,
                messageScoped
                    ? 'memory.repetitionInsightsNoEffects'
                    : 'memory.repetitionInsightsNoEffectsDays',
                messageScoped
                    ? 'No linked anti-repeat records are available for these replies.'
                    : 'No anti-repeat records have been kept for this period yet.'
            );
            return;
        }
        const totals = effects.totals || {};
        const reportSummary = repetitionInsightsReport.summary || {};
        const bm25 = effects.bm25 || {};
        const comparableRewrites = Number(bm25.pair_count || 0);
        // Classify on the RAW ratio and round only for display. Math.round of a
        // ratio in (-0.005, 0) yields -0, and `-0 < 0` is false, so a genuine
        // repetition increase used to be labelled a reduction.
        const reductionRatio = comparableRewrites > 0
            ? Number(bm25.reduction_ratio || 0)
            : null;
        const reductionPercent = reductionRatio === null
            ? null
            : Math.round(reductionRatio * 100);
        const repetitionIncreased = reductionRatio !== null && reductionRatio < 0;
        const summary = memorySheetElement('dl', 'memory-insights-effect-summary');
        appendRepetitionEffectMetric(
            summary,
            reportSummary.candidate_count,
            'memory.repetitionInsightsRemaining',
            'Repeated expressions still found in final replies'
        );
        appendRepetitionEffectMetric(
            summary,
            totals.detected,
            'memory.repetitionInsightsDetected',
            'Repeated drafts detected'
        );
        appendRepetitionEffectMetric(
            summary,
            totals.regen_guard_passed,
            'memory.repetitionInsightsPassed',
            'Rewrites that passed the checks'
        );
        if (reductionPercent !== null) {
            appendRepetitionEffectMetric(
                summary,
                0,
                repetitionIncreased
                    ? 'memory.repetitionInsightsIncrease'
                    : 'memory.repetitionInsightsReduction',
                repetitionIncreased
                    ? 'Average repetition increase across {{count}} comparable rewrites'
                    : 'Average repetition reduction across {{count}} comparable rewrites',
                {
                    displayValue: Math.abs(reductionPercent) + '%',
                    highlight: true,
                    warning: repetitionIncreased,
                    translationOptions: { count: comparableRewrites }
                }
            );
        }
        container.appendChild(summary);
    }

    function renderRepetitionInsightsResults() {
        const report = document.getElementById('memory-insights-report');
        if (!report) return;
        // 检查之前是她的一句话，检查之后换成结果
        const asked = Boolean(repetitionInsightsReport);
        report.hidden = !asked;
        document.getElementById('memory-insights-language-help').hidden = asked;
        renderRepetitionInsightsInvite();
        setElementText('memory-insights-count', asked ? exportableRepetitionInsightCandidates().length || '' : '');
        repaintMemorySheet(report.parentElement, renderRepetitionInsightsReport);
    }

    // 检查之前她说的那一句。打开窗、换角色、换语言都会走到这里：人和话都没变就不重画，小圆像不闪
    function renderRepetitionInsightsInvite() {
        const invite = document.getElementById('memory-insights-invite');
        if (!invite) return;
        const name = repetitionInsightsTarget();
        const say = translate('memory.repetitionInsightsInvite', 'Press "Check" and see which lines I repeat too much');
        const signature = repetitionInsightsReport ? '' : JSON.stringify([name, say]);
        if (invite.dataset.said === signature) return;
        invite.dataset.said = signature;
        fillMemorySheetBlank(invite, signature ? { name: name, say: say } : null);
    }

    function renderRepetitionInsightsReport() {
        const results = document.getElementById('memory-insights-results');
        const visibleCount = document.getElementById('memory-insights-visible-count');
        results.textContent = '';
        if (visibleCount) visibleCount.textContent = '';
        renderRepetitionInsightsEffectiveness();
        if (!repetitionInsightsReport) return;

        const summary = repetitionInsightsReport.summary || {};
        if (summary.source_available === false) {
            appendRepetitionInsightsEmptyState(
                results,
                'memory.repetitionInsightsNoSource',
                'No persisted assistant history is available for this character.'
            );
            return;
        }
        if (summary.content_truncated === true) {
            appendRepetitionInsightsEmptyState(
                results,
                'memory.repetitionInsightsReplyClipped',
                'One reply was too long to analyze in full; only its beginning was checked.'
            );
        }
        if (summary.messages_truncated === true) {
            // The local budget narrowed the window instead of failing; say so,
            // otherwise the counts silently describe fewer replies than asked for.
            //
            // Not "the LATEST n": the fair-share eviction drops the oldest
            // message that is itself over budget, which can be an interior
            // one, so four replies can analyze source lines [1, 3, 4]. The
            // count is honest; the ordering claim was not.
            results.appendChild(memorySheetElement('p', 'memory-sheet-hint', translate(
                'memory.repetitionInsightsScopeTrimmed',
                'These replies were long, so only {{analyzed}} of {{total}} fit the local analysis budget.',
                {
                    analyzed: Number(summary.analyzed_message_count || 0),
                    total: Number(summary.assistant_message_count || 0)
                }
            )));
        }

        // After the truncation note, so a narrowed window explains itself
        // instead of showing a bare "not enough history".
        if (repetitionInsightUsableMessageCount(summary) < 3) {
            appendRepetitionInsightsEmptyState(
                results,
                'memory.repetitionInsightsInsufficient',
                'At least three persisted assistant messages are required.'
            );
            return;
        }

        const visibleCandidates = visibleRepetitionInsightCandidates();
        const exportableCandidates = exportableRepetitionInsightCandidates();
        if (visibleCount) {
            visibleCount.textContent = translate(
                'memory.repetitionInsightsVisibleCount',
                'Showing {{visible}} of {{total}} final residual fragments',
                {
                    visible: visibleCandidates.length,
                    total: exportableCandidates.length
                }
            );
        }
        if (!visibleCandidates.length) {
            const query = document.getElementById('memory-insights-query');
            const coverage = document.getElementById('memory-insights-coverage-filter');
            const effect = document.getElementById('memory-insights-effect-filter');
            const hasActiveFilter = Boolean(query && query.value.trim())
                || Boolean(coverage && coverage.value !== 'all')
                || Boolean(effect && effect.value !== 'all');
            appendRepetitionInsightsEmptyState(
                results,
                hasActiveFilter
                    ? 'memory.repetitionInsightsNoFilterMatches'
                    : repetitionInsightsIgnored.size
                    ? 'memory.repetitionInsightsAllIgnored'
                    : 'memory.repetitionInsightsNoCandidates',
                hasActiveFilter
                    ? 'No final residual fragments match the current filters.'
                    : repetitionInsightsIgnored.size
                    ? 'All candidates in this result have been ignored.'
                    : 'No repeated-expression candidates were found.'
            );
            return;
        }

        const list = memorySheetElement('ul', 'memory-sheet-list memory-insights-found');
        visibleCandidates.forEach(function (candidate, index) {
            list.appendChild(renderRepetitionInsightRow(candidate, index));
        });
        results.appendChild(list);
    }

    // 一条一行：说法（她的字体）、有没有规则管着、出现了多少、以前处理过几次、行尾的「隐藏」
    function renderRepetitionInsightRow(candidate, index) {
        const row = memorySheetElement('li', 'memory-sheet-item memory-insights-item');
        const phrase = memorySheetElement('span', 'memory-sheet-phrase nk-voice', candidate.phrase || '');
        window.NekoUI.attachMarquee(phrase, row);
        row.appendChild(phrase);
        const coveredBy = Array.isArray(candidate.covered_by_rule_ids)
            ? candidate.covered_by_rule_ids.filter(Boolean)
            : [];
        const rules = memorySheetElement('span', 'memory-sheet-meta memory-insights-rules', coveredBy.length
            ? translate('memory.repetitionInsightsFilterCovered', 'Covered')
            : '');
        if (coveredBy.length) {
            rules.title = translate(
                'memory.repetitionInsightsCoveredBy',
                'Covered by rules: {{rules}}',
                { rules: coveredBy.join(', ') }
            );
        }
        row.appendChild(rules);
        row.appendChild(memorySheetElement('span', 'memory-sheet-meta', [
            translate('memory.repetitionInsightsOccurrences', '{{count}} occurrences',
                { count: Number(candidate.occurrence_count || 0) }),
            translate('memory.repetitionInsightsMessages', '{{count}} messages',
                { count: Number(candidate.message_count || 0) })
        ].join(' · ')));
        const associations = repetitionInsightAssociations(candidate);
        const handled = associations.reduce(function (sum, association) {
            sum.detected += Number(association.detected_count || 0);
            sum.passed += Number(association.regen_guard_passed_count || 0);
            return sum;
        }, { detected: 0, passed: 0 });
        row.appendChild(memorySheetElement('span', 'memory-sheet-meta memory-insights-handled', associations.length
            ? translate('memory.repetitionInsightsResidualEffect', 'Past handling: detected {{detected}} · rewrites passed {{passed}}', handled)
            : ''));
        const ignore = memorySheetButton(
            'secondary',
            translate('memory.repetitionInsightsIgnore', 'Hide from this result'),
            'found:' + index,
            function () {
                repetitionInsightsIgnored.add(repetitionInsightCandidateKey(candidate));
                renderRepetitionInsightsResults();
            }
        );
        ignore.classList.add('memory-insights-ignore');
        row.appendChild(ignore);
        return row;
    }

    function resetRepetitionInsightsState() {
        repetitionInsightsRequestId++;
        repetitionInsightsReport = null;
        repetitionInsightsRangeRetryPending = false;
        repetitionInsightsIgnored.clear();
        repetitionInsightsStatus = null;
        const query = document.getElementById('memory-insights-query');
        const coverage = document.getElementById('memory-insights-coverage-filter');
        const effect = document.getElementById('memory-insights-effect-filter');
        if (query) query.value = '';
        if (coverage) coverage.value = 'all';
        if (effect) effect.value = 'all';
        setRepetitionInsightsBusy(false);
        refreshRepetitionInsightsStatus();
        renderRepetitionInsightsResults();
        syncRepetitionInsightsControls();
    }

    function refreshRepetitionInsightsAfterRangeChange() {
        if (repetitionInsightsReport || repetitionInsightsRangeRetryPending) {
            // Keep the existing cards up WHILE the replacement loads, but a
            // FAILED replacement must not leave them standing under a range they
            // were never mined from: the selector already shows the new limit, so
            // the pane and an enabled Export would describe a scope the data does
            // not have, and only a red status line would contradict them.
            analyzeRepetitionInsights({ dropReportOnError: true });
            return;
        }
        resetRepetitionInsightsState();
    }

    async function analyzeRepetitionInsights(options) {
        if (memoryStorageLimited) return;
        if (!repetitionInsightsTarget() || repetitionInsightsBusy) return;
        const languageSelect = document.getElementById('memory-insights-language');
        const limitSelect = document.getElementById('memory-insights-limit');
        if (!languageSelect || !limitSelect) return;

        const targetCharacter = repetitionInsightsTarget();
        // Captured, not watched. The analysis language is written by more than
        // one listener -- i18next dispatches `localechange` synchronously from
        // inside its FIRST `languageChanged` subscriber, so a bump added to the
        // later listener never runs: the value is already updated by then.
        // Comparing at the single point of consumption cannot be defeated by
        // listener order, or by a writer added later.
        const requestedLanguage = languageSelect.value;
        const requestId = ++repetitionInsightsRequestId;
        setRepetitionInsightsBusy(true);
        setRepetitionInsightsStatus(
            'memory.repetitionInsightsLoading',
            'Analyzing persisted assistant messages locally...'
        );
        try {
            const response = await fetch('/api/memory/repetition_insights', {
                method: 'POST',
                cache: 'no-store',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    character_name: targetCharacter,
                    language: languageSelect.value,
                    assistant_message_limit: Number(limitSelect.value)
                })
            });
            const report = await response.json();
            if (requestId !== repetitionInsightsRequestId
                || repetitionInsightsTarget() !== targetCharacter) return;
            if (languageSelect.value !== requestedLanguage) {
                // The app locale re-selected the analysis language while this was
                // in flight, so this response describes a language the panel no
                // longer claims. Returning bare left the loading status latched
                // forever -- the finally only clears the busy flag -- and it was
                // re-translated into every locale the user visited afterwards.
                //
                // Clear the STATUS only. A full reset is too broad here: it also
                // clears the pending range retry, which would leave the range
                // selector inert, and wipes the query and filters the user typed.
                // Nothing else needs clearing -- the locale sync that triggers
                // this only fires when there is no report to begin with.
                repetitionInsightsStatus = null;
                refreshRepetitionInsightsStatus();
                return;
            }
            if (!response.ok || !report || !Array.isArray(report.candidates)) {
                throw new Error('local analysis unavailable');
            }
            repetitionInsightsReport = report;
            repetitionInsightsIgnored.clear();
            repetitionInsightsRangeRetryPending = false;
            renderRepetitionInsightsResults();
            const summary = report.summary || {};
            if (summary.source_available === false) {
                setRepetitionInsightsStatus(
                    'memory.repetitionInsightsNoSource',
                    'No persisted assistant history is available for this character.'
                );
            } else if (repetitionInsightUsableMessageCount(summary) < 3) {
                setRepetitionInsightsStatus(
                    'memory.repetitionInsightsInsufficient',
                    'At least three persisted assistant messages are required.'
                );
            } else {
                const candidatesTruncated = summary.candidates_truncated === true;
                setRepetitionInsightsStatus(
                    candidatesTruncated
                        ? 'memory.repetitionInsightsFoundTruncated'
                        : 'memory.repetitionInsightsFound',
                    candidatesTruncated
                        ? 'Found {{count}} repeated fragments; showing the top {{shown}}.'
                        : 'Found {{count}} repeated fragments.',
                    '',
                    {
                        count: Number(summary.candidate_count || 0),
                        shown: Number(summary.returned_candidate_count || report.candidates.length)
                    }
                );
            }
        } catch (error) {
            if (requestId !== repetitionInsightsRequestId) return;
            if (languageSelect.value !== requestedLanguage) {
                // Same stale-language discard as the success path. A network
                // failure or a non-JSON body throws before that check runs, and
                // reporting the error would attach it to a language the panel no
                // longer claims -- and leave the loading status latched behind it.
                repetitionInsightsStatus = null;
                refreshRepetitionInsightsStatus();
                return;
            }
            if (options && options.dropReportOnError) {
                repetitionInsightsReport = null;
                repetitionInsightsIgnored.clear();
                repetitionInsightsRangeRetryPending = true;
                renderRepetitionInsightsResults();
            }
            setRepetitionInsightsStatus(
                'memory.repetitionInsightsError',
                'Local analysis is unavailable. Please try again.',
                'error'
            );
        } finally {
            if (requestId === repetitionInsightsRequestId) setRepetitionInsightsBusy(false);
        }
    }

    async function resetRepetitionEffectRecords() {
        // Writes to disk. Never on an unsettled storage root -- a migration may
        // still be moving the very directory this would clear.
        if (memoryStorageLimited) return;
        if (!repetitionInsightsTarget() || repetitionInsightsBusy) return;
        const targetCharacter = repetitionInsightsTarget();
        const confirmed = await window.showConfirm(
            translate(
                'memory.repetitionInsightsResetConfirm',
                'This character\'s anti-repeat statistics will be cleared. Saved replies and the expressions found this time are not deleted.'
            ),
            translate('memory.repetitionInsightsResetAsk', 'Clear the anti-repeat statistics?'),
            { okText: translate('memory.repetitionInsightsResetEffects', 'Clear statistics'), danger: true }
        );
        // 问的这一会儿里角色、存储位置都可能变了：点头的是当时的那一位，变了就不清
        if (!confirmed || memoryStorageLimited || window._memoryImportInProgress || repetitionInsightsBusy
            || repetitionInsightsTarget() !== targetCharacter) return;
        const requestId = ++repetitionInsightsRequestId;
        setRepetitionInsightsBusy(true);
        try {
            const response = await fetch('/api/memory/repetition_effects/reset', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ character_name: targetCharacter })
            });
            const result = await response.json();
            if (requestId !== repetitionInsightsRequestId
                || repetitionInsightsTarget() !== targetCharacter) return;
            if (!response.ok || !result || result.success !== true) {
                throw new Error('effect reset unavailable');
            }
            if (repetitionInsightsReport) {
                // Keep whatever scope the report already had; fabricating a
                // message-scoped shell over a day-scoped report would relabel the
                // panel "the latest N replies" after a reset.
                const previousEffects = repetitionInsightsReport.effectiveness || {};
                const clearedEffects = {
                    source_available: false,
                    totals: {},
                    reason_counts: {},
                    bm25: {},
                    patterns: []
                };
                if (previousEffects.scope_type === 'assistant_messages') {
                    clearedEffects.scope_type = 'assistant_messages';
                    clearedEffects.assistant_message_limit = Number(
                        previousEffects.assistant_message_limit
                        || document.getElementById('memory-insights-limit')?.value
                        || 100
                    );
                    clearedEffects.linked_message_count = 0;
                } else {
                    clearedEffects.period_days = Number(previousEffects.period_days || 30);
                }
                repetitionInsightsReport.effectiveness = clearedEffects;
                repetitionInsightsReport.associations = [];
            }
            renderRepetitionInsightsResults();
            setRepetitionInsightsStatus(
                'memory.repetitionInsightsResetDone',
                'Runtime anti-repeat effect statistics were cleared. Saved replies were not changed.',
                'success'
            );
        } catch (error) {
            if (requestId !== repetitionInsightsRequestId) return;
            setRepetitionInsightsStatus(
                'memory.repetitionInsightsResetError',
                'Could not clear runtime anti-repeat effect statistics. Please try again.',
                'error'
            );
        } finally {
            if (requestId === repetitionInsightsRequestId) setRepetitionInsightsBusy(false);
        }
    }

    function sortRepetitionInsightsJson(value) {
        if (Array.isArray(value)) return value.map(sortRepetitionInsightsJson);
        if (!value || typeof value !== 'object') return value;
        return Object.keys(value).sort().reduce(function (sorted, key) {
            sorted[key] = sortRepetitionInsightsJson(value[key]);
            return sorted;
        }, {});
    }

    async function exportRepetitionInsights() {
        const report = repetitionInsightsReport;
        const candidates = exportableRepetitionInsightCandidates();
        if (!repetitionInsightsReport || !candidates.length) {
            setRepetitionInsightsStatus(
                'memory.repetitionInsightsExportEmpty',
                'There are no candidates to export.'
            );
            return;
        }
        const confirmed = await window.showConfirm(
            translate(
                'memory.repetitionInsightsExportWarning',
                'This optional feedback file may contain private wording. Exporting it will not change future replies. Review it before sharing.'
            ),
            translate('memory.repetitionInsightsExportAsk', 'Export these results?'),
            { okText: translate('memory.repetitionInsightsExport', 'Export') }
        );
        // 问的这一会儿里结果换了（换了角色、重新检查过）：点头的不是这一份，不导出
        if (!confirmed || repetitionInsightsReport !== report) return;

        const summary = Object.assign({}, repetitionInsightsReport.summary || {}, {
            exported_candidate_count: candidates.length
        });
        const artifact = {
            artifact_type: repetitionInsightsReport.artifact_type,
            candidates: candidates,
            character_name: repetitionInsightsReport.character_name,
            language: repetitionInsightsReport.language,
            parameters: repetitionInsightsReport.parameters,
            schema_version: repetitionInsightsReport.schema_version,
            summary: summary
        };
        const serialized = JSON.stringify(sortRepetitionInsightsJson(artifact), null, 2) + '\n';
        const blob = new Blob([serialized], { type: 'application/json;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const safeCharacter = String(repetitionInsightsTarget() || 'character')
            .normalize('NFKC')
            .replace(/[<>:"/\\|?*\u0000-\u001f]/g, '-')
            .replace(/\s+/g, '-')
            .slice(0, 48) || 'character';
        const link = document.createElement('a');
        link.href = url;
        link.download = 'natural-expression-candidates-'
            + safeCharacter + '-' + String(repetitionInsightsReport.language || 'unknown') + '.json';
        link.hidden = true;
        document.body.appendChild(link);
        link.click();
        link.remove();
        window.setTimeout(function () { URL.revokeObjectURL(url); }, 0);
        setRepetitionInsightsStatus(
            'memory.repetitionInsightsExported',
            'Candidates exported. Future replies were not changed.',
            'success'
        );
    }

    function initRepetitionInsights() {
        const panel = document.getElementById('memory-insights-panel');
        if (!panel || !window.NekoUI) return;
        initMemorySheet('insights');
        panel.querySelectorAll('[data-insights-select]').forEach(wearRepetitionInsightsSelect);
        const character = document.getElementById('memory-insights-character-select');
        const language = document.getElementById('memory-insights-language');
        const limit = document.getElementById('memory-insights-limit');
        const analyze = document.getElementById('memory-insights-analyze');
        const clear = document.getElementById('memory-insights-clear');
        const exportButton = document.getElementById('memory-insights-export');
        const resetEffects = document.getElementById('memory-insights-reset-effects');
        const query = document.getElementById('memory-insights-query');
        const coverage = document.getElementById('memory-insights-coverage-filter');
        const effectFilter = document.getElementById('memory-insights-effect-filter');
        if (!character || !language || !limit || !analyze || !clear
            || !exportButton || !resetEffects || !query || !coverage || !effectFilter) return;
        character.addEventListener('change', function () {
            const option = character.options[character.selectedIndex];
            const name = String(character.value || '');
            const filename = option ? String(option.dataset.filename || '') : '';
            const button = filename ? findMemoryRoleButton(filename) : null;
            const listItem = button ? button.closest('li') : null;
            if (name === repetitionInsightsTarget()) {
                syncRepetitionInsightsControls();
                return;
            }
            if (name === currentCatName) {
                // The editor is ALREADY on this character; only the panel needs
                // re-coupling. Routing this through requestMemoryFileSelection
                // opened the unsaved-switch dialog for the file already in the
                // editor, and "discard" then reloaded it from disk -- destroying
                // the user's unsaved edits for something that was never a switch.
                repetitionInsightsCharacterOverride = '';
                resetRepetitionInsightsState();
                return;
            }
            if (button && listItem) {
                // A different character that has an editor file: switch to it,
                // which resets the panel and clears any override on the way
                // through selectMemoryFile.
                requestMemoryFileSelection(filename, listItem, name);
                syncRepetitionInsightsControls();
                return;
            }
            // No editor file for this identity. Dropping the selection here left
            // the previous character as the analysis target while the dropdown
            // snapped back -- so Analyze silently reported on the wrong
            // character. Take the selection as the panel's own target instead.
            repetitionInsightsCharacterOverride = name;
            resetRepetitionInsightsState();
        });
        language.value = repetitionInsightLanguageFromLocale();
        language.addEventListener('change', function () {
            repetitionInsightsLanguageTouched = true;
            resetRepetitionInsightsState();
        });
        limit.addEventListener('change', refreshRepetitionInsightsAfterRangeChange);
        // Wrapped, not passed directly: the handler now takes an options object,
        // and a click listener would hand it the Event instead.
        analyze.addEventListener('click', function () {
            analyzeRepetitionInsights();
        });
        clear.addEventListener('click', function () {
            resetRepetitionInsightsState();
            // 这一颗跟着结果一起收走了：焦点给「检查」
            analyze.focus({ preventScroll: true });
        });
        exportButton.addEventListener('click', exportRepetitionInsights);
        resetEffects.addEventListener('click', resetRepetitionEffectRecords);
        query.addEventListener('input', renderRepetitionInsightsResults);
        coverage.addEventListener('change', renderRepetitionInsightsResults);
        effectFilter.addEventListener('change', renderRepetitionInsightsResults);
        syncRepetitionInsightsControls();
        renderRepetitionInsightsResults();
    }

    function getMemoryAuxiliaryTrigger(name) {
        return document.getElementById('memory-' + name + '-trigger');
    }

    function getMemoryPanelFocusableElements(panel) {
        if (!panel) return [];
        return Array.from(panel.querySelectorAll(
            'button:not([disabled]), input:not([disabled]):not([type="hidden"]), '
            + 'select:not([disabled]), textarea:not([disabled]), a[href], summary, [tabindex]:not([tabindex="-1"])'
        )).filter(function (element) {
            if (element.closest('[hidden], [inert], [aria-hidden="true"], details:not([open]) > :not(summary)')) return false;
            const style = window.getComputedStyle(element);
            return style.display !== 'none'
                && style.visibility !== 'hidden'
                && element.getClientRects().length > 0;
        });
    }

    function restoreMemoryAuxiliaryPanelFocus(element, showFocusRing) {
        if (!element || !document.contains(element) || element.disabled) return;
        // 串门记忆、导入记忆的入口在「记忆管理」菜单里，菜单收起来以后它们聚不了焦：交给菜单的按钮
        const manageMenu = element.closest('#memory-manage-menu');
        if (manageMenu && manageMenu.hidden) {
            element = document.getElementById('memory-manage-trigger') || element;
        }
        element.classList.toggle('is-pointer-focus-restored', !showFocusRing);
        element.focus({ preventScroll: true });
        if (showFocusRing) return;

        const clearPointerFocusState = function () {
            element.classList.remove('is-pointer-focus-restored');
        };
        element.addEventListener('blur', clearPointerFocusState, { once: true });
        element.addEventListener('keydown', clearPointerFocusState, { once: true });
    }

    function closeMemoryAuxiliaryPanel(restoreFocus, showFocusRing) {
        if (!activeMemoryAuxiliaryPanel) return;
        if (activeMemoryAuxiliaryPanel === 'import' && window._memoryImportInProgress) return;

        const closingName = activeMemoryAuxiliaryPanel;
        const opener = memoryAuxiliaryPanelOpener;
        activeMemoryAuxiliaryPanel = '';
        memoryAuxiliaryPanelOpener = null;
        MEMORY_AUXILIARY_PANEL_NAMES.forEach(function (name) {
            const panel = getMemoryAuxiliaryPanel(name);
            const trigger = getMemoryAuxiliaryTrigger(name);
            hideMemorySurface(panel);
            if (trigger) trigger.setAttribute('aria-expanded', 'false');
        });
        hideMemorySurface(document.getElementById('memory-aux-panel-backdrop'));
        document.body.classList.remove('memory-aux-panel-open');

        if (restoreFocus && opener && document.contains(opener) && !opener.disabled) {
            restoreMemoryAuxiliaryPanelFocus(opener, showFocusRing);
        } else if (restoreFocus) {
            const fallback = getMemoryAuxiliaryTrigger(closingName);
            restoreMemoryAuxiliaryPanelFocus(fallback, showFocusRing);
        }
    }

    function openMemoryAuxiliaryPanel(name, opener) {
        const panel = getMemoryAuxiliaryPanel(name);
        const trigger = getMemoryAuxiliaryTrigger(name);
        if (!panel || !trigger || trigger.disabled) return;
        if (activeMemoryAuxiliaryPanel === 'import' && window._memoryImportInProgress && name !== 'import') return;

        MEMORY_AUXILIARY_PANEL_NAMES.forEach(function (panelName) {
            const candidate = getMemoryAuxiliaryPanel(panelName);
            const candidateTrigger = getMemoryAuxiliaryTrigger(panelName);
            if (panelName === name) showMemorySurface(candidate);
            else hideMemorySurface(candidate, true);
            if (candidateTrigger) {
                candidateTrigger.setAttribute('aria-expanded', panelName === name ? 'true' : 'false');
            }
        });
        showMemorySurface(document.getElementById('memory-aux-panel-backdrop'));
        setMemoryRolePanelOpen(false, false);
        activeMemoryAuxiliaryPanel = name;
        memoryAuxiliaryPanelOpener = opener || trigger;
        document.body.classList.add('memory-aux-panel-open');
        if (name === 'insights') {
            syncRepetitionInsightsControls();
            notifyHabitualPhrasePanel(true);
        }
        if (name === 'visit') openVisitMemoryPanel();
        if (name === 'guide') refreshTutorialPersonaName();
        panel.focus({ preventScroll: true });
    }

    function createMemoryAuxiliaryFocusRingResolver(element) {
        let activatedByPointer = false;
        element.addEventListener('pointerdown', function () {
            activatedByPointer = true;
        });
        element.addEventListener('pointercancel', function () {
            activatedByPointer = false;
        });
        element.addEventListener('keydown', function () {
            activatedByPointer = false;
        });
        return function (event) {
            const showFocusRing = !activatedByPointer && event.detail === 0;
            activatedByPointer = false;
            return showFocusRing;
        };
    }

    function initMemoryAuxiliaryPanels() {
        MEMORY_AUXILIARY_PANEL_NAMES.forEach(function (name) {
            const trigger = getMemoryAuxiliaryTrigger(name);
            const panel = getMemoryAuxiliaryPanel(name);
            if (!trigger || !panel) return;
            const shouldShowTriggerFocusRing = createMemoryAuxiliaryFocusRingResolver(trigger);
            trigger.addEventListener('click', function (event) {
                if (activeMemoryAuxiliaryPanel === name) {
                    closeMemoryAuxiliaryPanel(true, shouldShowTriggerFocusRing(event));
                    return;
                }
                shouldShowTriggerFocusRing(event);
                openMemoryAuxiliaryPanel(name, trigger);
            });
            panel.querySelectorAll('[data-memory-panel-close]').forEach(function (button) {
                const shouldShowCloseFocusRing = createMemoryAuxiliaryFocusRingResolver(button);
                button.addEventListener('click', function (event) {
                    closeMemoryAuxiliaryPanel(true, shouldShowCloseFocusRing(event));
                });
            });
        });

        const backdrop = document.getElementById('memory-aux-panel-backdrop');
        if (backdrop) {
            backdrop.addEventListener('click', function () {
                closeMemoryAuxiliaryPanel(true, false);
            });
        }

        document.addEventListener('keydown', function (event) {
            if (event.key !== 'Tab' && event.key !== 'Escape') return;
            // 共用弹窗（确认、结果提示）盖在最上面，这两个键归它自己管，不落到下面的面板上
            if (document.querySelector('.modal-overlay')) return;
            const maintenance = document.querySelector('#storage-location-overlay:not([hidden])');
            const storageModal = document.querySelector('#storage-location-modal:not([hidden])');
            const storageDialog = maintenance || storageModal;
            // 「为什么这么记」的抽屉盖在最上面，Escape 由它自己处理，一次只关一层。
            const lineageDrawer = document.querySelector('#memory-lineage-drawer:not([hidden])');
            if (event.key === 'Escape' && lineageDrawer && !storageDialog) return;
            if (!storageDialog && !lineageDrawer && !activeMemoryAuxiliaryPanel) return;
            if (event.key === 'Escape' && storageModal && !maintenance) {
                // 输入法正在组字时的 Escape 是放弃这几个字，不是关弹窗
                if (event.isComposing) return;
                event.preventDefault();
                requestCloseStorageLocationManager();
                return;
            }
            if (event.key === 'Escape' && !storageDialog) {
                event.preventDefault();
                closeMemoryAuxiliaryPanel(true, true);
                return;
            }
            if (event.key !== 'Tab') return;
            const panel = storageDialog || lineageDrawer || getMemoryAuxiliaryPanel(activeMemoryAuxiliaryPanel);
            const focusable = getMemoryPanelFocusableElements(panel);
            if (!focusable.length) {
                event.preventDefault();
                return;
            }
            const first = focusable[0];
            const last = focusable[focusable.length - 1];
            const active = document.activeElement;
            // 焦点在弹窗自身或弹窗外时没有「下一个」可言，按方向落到头尾。
            if (!panel.contains(active) || active === panel || (event.shiftKey && !focusable.includes(active))) {
                event.preventDefault();
                (event.shiftKey ? last : first).focus();
            } else if (event.shiftKey && active === first) {
                event.preventDefault();
                last.focus();
            } else if (!event.shiftKey && active === last) {
                event.preventDefault();
                first.focus();
            }
        });
    }

    function displayPath(path) {
        const normalized = String(path || '').trim();
        return normalized || '-';
    }

    function parentPath(path) {
        const normalized = String(path || '').trim();
        if (!normalized) return '';
        const trimmed = normalized.replace(/[\\/]+$/, '');
        const separatorIndex = Math.max(trimmed.lastIndexOf('/'), trimmed.lastIndexOf('\\'));
        if (separatorIndex <= 0) return '';
        return trimmed.slice(0, separatorIndex);
    }

    function pathEndsWithAppFolder(path) {
        const normalized = String(path || '').trim().replace(/[\\/]+$/, '');
        if (!normalized) return false;
        const separatorIndex = Math.max(normalized.lastIndexOf('/'), normalized.lastIndexOf('\\'));
        const lastSegment = separatorIndex >= 0 ? normalized.slice(separatorIndex + 1) : normalized;
        return lastSegment === STORAGE_APP_FOLDER_NAME;
    }

    function normalizeStorageRootForDisplay(pathText) {
        const original = String(pathText || '').trim();
        if (original === '/') {
            return '/' + STORAGE_APP_FOLDER_NAME;
        }
        if (/^[A-Za-z]:\\$/.test(original)) {
            return original + STORAGE_APP_FOLDER_NAME;
        }
        const normalized = original.replace(/[\\/]+$/, '');
        if (!normalized || pathEndsWithAppFolder(original)) {
            return normalized;
        }
        const separator = normalized.lastIndexOf('\\') > normalized.lastIndexOf('/') ? '\\' : '/';
        return normalized + separator + STORAGE_APP_FOLDER_NAME;
    }

    function applyStorageTargetRootDisplay(pathText) {
        const normalized = normalizeStorageRootForDisplay(pathText);
        const input = document.getElementById('storage-target-root-input');
        if (input) {
            input.value = normalized;
        }
        syncStorageTargetLandsHint();
        return normalized;
    }

    // 「会放在里面的 N.E.K.O 文件夹」：框里的路径已经写到这一层了就不再说（位置留着，版面不跳）
    function syncStorageTargetLandsHint() {
        const input = document.getElementById('storage-target-root-input');
        const hint = document.getElementById('storage-target-root-lands');
        if (input && hint) hint.classList.toggle('is-settled', pathEndsWithAppFolder(input.value));
    }

    function getStorageDirectoryPickerStartPath() {
        const input = document.getElementById('storage-target-root-input');
        const inputPath = input ? String(input.value || '').trim() : '';
        if (inputPath) return inputPath;

        const bootstrap = storageLocationState.bootstrap || {};
        const recommendedRoot = String(bootstrap.recommended_root || '').trim();
        const currentRoot = String(bootstrap.current_root || '').trim();
        if (recommendedRoot && recommendedRoot !== currentRoot) {
            return parentPath(recommendedRoot) || recommendedRoot;
        }
        return parentPath(currentRoot) || currentRoot;
    }

    async function readJsonResponse(resp) {
        try {
            return await resp.json();
        } catch (e) {
            return null;
        }
    }

    function storageErrorMessage(payload, fallback) {
        if (!payload || typeof payload !== 'object') {
            return fallback;
        }
        if (window.appStorageLocation && typeof window.appStorageLocation.formatError === 'function') {
            return window.appStorageLocation.formatError(payload, fallback);
        }
        return fallback;
    }

    function getStorageBlockingReason(bootstrapPayload) {
        if (!bootstrapPayload || typeof bootstrapPayload !== 'object') {
            return '';
        }
        const explicitReason = String(bootstrapPayload.blocking_reason || '').trim();
        if (explicitReason) {
            return explicitReason;
        }
        if (bootstrapPayload.selection_required) {
            return 'selection_required';
        }
        if (bootstrapPayload.migration_pending) {
            return 'migration_pending';
        }
        if (bootstrapPayload.recovery_required) {
            return 'recovery_required';
        }
        return '';
    }

    function describeStorageState(state) {
        if (!state || state.loadFailed) {
            return translate('memory.storageLoadFailed', '存储位置加载失败');
        }
        const blockingReason = state.blockingReason || '';
        if (!blockingReason) {
            return '';
        }
        const statusKey = STORAGE_BLOCKING_STATUS_KEYS[blockingReason] || 'memory.storageStatusBlocked';
        return translate(statusKey, '当前需要先处理存储位置状态');
    }

    function renderStorageLocationPanel() {
        const state = storageLocationState || {};
        const bootstrap = state.bootstrap || {};
        setElementText('storage-current-root', state.loadFailed ? '-' : displayPath(bootstrap.current_root));
        setElementText('storage-location-status', describeStorageState(state));

        const manageBtn = document.getElementById('storage-location-manage-btn');
        if (manageBtn) {
            const blockingReason = String(state.blockingReason || '').trim();
            const blockingNonRecoverable = blockingReason && !RECOVERABLE_STORAGE_BLOCKING_REASONS.has(blockingReason);
            manageBtn.disabled = state.loadFailed || blockingNonRecoverable || !String(bootstrap.current_root || '').trim();
            manageBtn.title = manageBtn.disabled
                ? translate('memory.storageManagementUnavailable', '当前存储位置暂不可用')
                : '';
        }

        const openBtn = document.getElementById('storage-location-open-btn');
        if (openBtn) {
            openBtn.disabled = state.loadFailed || !String(bootstrap.current_root || '').trim();
        }
    }

    async function initStorageLocationPanel() {
        try {
            const resp = await fetch('/api/storage/location/bootstrap', {
                headers: { 'Cache-Control': 'no-cache' }
            });
            if (!resp.ok) {
                throw new Error('storage bootstrap failed: ' + resp.status);
            }
            const bootstrap = await resp.json();
            const blockingReason = getStorageBlockingReason(bootstrap);
            storageLocationState = {
                bootstrap,
                blockingReason,
                loadFailed: false,
                limited: !!blockingReason
            };
        } catch (e) {
            console.warn('[MemoryBrowser] storage location bootstrap failed:', e);
            storageLocationState = {
                bootstrap: null,
                blockingReason: 'bootstrap_failed',
                loadFailed: true,
                limited: true
            };
        }
        renderStorageLocationPanel();
        return storageLocationState;
    }

    function setStoragePreflightResult(message, type) {
        const resultEl = document.getElementById('storage-location-preflight-result');
        if (!resultEl) return;
        resultEl.textContent = message || '';
        resultEl.classList.toggle('is-error', type === 'error');
        resultEl.classList.toggle('is-success', type === 'success');
    }

    function setStorageRestartRequested(requested) {
        storageRestartRequested = requested;
        const cancelBtn = document.getElementById('storage-location-cancel-btn');
        if (cancelBtn) cancelBtn.disabled = requested;
    }

    function renderStorageRestartButton() {
        const restartBtn = document.getElementById('storage-location-restart-btn');
        if (!restartBtn) return;
        const input = document.getElementById('storage-target-root-input');
        const restartAccepted = !!(input && input.disabled);
        restartBtn.hidden = restartAccepted;
        // 重启已经请求了就没有可取消的：两颗一起收起，这一栏整条不见
        const cancelBtn = document.getElementById('storage-location-cancel-btn');
        if (cancelBtn) cancelBtn.hidden = restartAccepted;
        restartBtn.disabled = storagePreflightBusy || storageRestartInFlight || restartAccepted;
        // 请求还在路上时也不让选地方：选了用不上，还会把「还没有回应」那一句冲掉
        const pickBtn = document.getElementById('storage-location-pick-btn');
        if (pickBtn) pickBtn.disabled = storagePreflightBusy || storageRestartInFlight;
    }

    function sayStorageRestartSlow() {
        setStoragePreflightResult(translate('memory.storageRestartSlow',
            '重启请求还没有回应，可以先关掉这个弹窗，请求通过后会照常重启'), '');
    }

    function getTutorialDayLabel(day) {
        return translate('memory.tutorialHomeDayLabel', '第 {{day}} 天', { day: day });
    }

    function getTutorialHomeAllResetSuccessMessage() {
        const fallback = '已重置主页 7 天新手教程，请重新加载 Neko 后从第 1 天开始。';
        if (!window.t || typeof window.t !== 'function') {
            return fallback;
        }
        const translated = window.t('memory.tutorialHomeAllResetSuccess', fallback);
        return translated && translated !== 'memory.tutorialHomeAllResetSuccess' ? translated : fallback;
    }

    // 七颗数字前后的那两个字，取自同一句「第 N 天」：数字前面的和后面的，哪边没有就空着（英文是「Day 1」，后面没有）
    function syncTutorialDayLabels() {
        const panel = document.getElementById('memory-guide-panel');
        if (!panel) return;
        panel.querySelectorAll('[data-tutorial-day]').forEach(function (button) {
            button.setAttribute('aria-label', getTutorialDayLabel(Number(button.dataset.tutorialDay)));
        });
        const around = getTutorialDayLabel('#').split('#');
        panel.querySelector('[data-tutorial-day-before]').textContent = (around[0] || '').trim();
        panel.querySelector('[data-tutorial-day-after]').textContent = (around[1] || '').trim();
    }

    // 「重新选」改的是应用里当前那位角色，不一定是这一页正看着的那位：标题写谁，每次打开面板时现问一次。
    let tutorialPersonaName = '';
    let tutorialPersonaRequestId = 0;
    function renderTutorialPersonaTitle() {
        setElementText('memory-guide-persona-title', tutorialPersonaName
            ? translate('memory.guidePersonaTitle', '{{name}}的性格', { name: tutorialPersonaName })
            : translate('memory.tutorialPageCurrentPersonality', '当前角色性格'));
    }

    async function refreshTutorialPersonaName() {
        const requestId = ++tutorialPersonaRequestId;
        let name = '';
        try {
            const answer = await (await fetch('/api/characters/current_catgirl')).json();
            name = String((answer && answer.current_catgirl) || '');
        } catch (error) {
            console.warn('[MemoryBrowser] Failed to resolve the current character:', error);
        }
        if (requestId !== tutorialPersonaRequestId) return;
        tutorialPersonaName = name;
        renderTutorialPersonaTitle();
    }

    function setTutorialDaysOpen(open) {
        const toggle = document.getElementById('memory-guide-week-toggle');
        const days = document.getElementById('memory-guide-days');
        if (!toggle || !days) return;
        toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
        days.inert = !open;
    }

    // 「新手引导」面板：一页一行。data-tutorial-reset 写着重看的是哪一种：all 全部、home-all 七天从头、home-day 其中一天、
    // click 点击引导、current_personality 重新选性格，别的是各页自己的引导（值就是那一页的名字）。
    function initTutorialGuide() {
        const panel = document.getElementById('memory-guide-panel');
        if (!panel) return;
        syncTutorialDayLabels();
        renderTutorialPersonaTitle();
        const weekToggle = document.getElementById('memory-guide-week-toggle');
        weekToggle?.addEventListener('click', function () {
            setTutorialDaysOpen(weekToggle.getAttribute('aria-expanded') !== 'true');
        });
        panel.addEventListener('click', function (event) {
            const button = event.target.closest('[data-tutorial-reset]');
            if (!button) return;
            runTutorialReset(button);
        });
    }

    // 一次只走一件，走完以前再点不算数。不把按钮禁用：禁用会让焦点掉回页面上，结果提示关掉以后就回不到这一行了。
    let tutorialResetRunning = false;
    async function runTutorialReset(button) {
        if (tutorialResetRunning) return;
        tutorialResetRunning = true;
        button.setAttribute('aria-busy', 'true');
        const kind = button.dataset.tutorialReset;
        try {
            if (kind === 'click') {
                await replayClickGuide();
            } else if (kind === 'home-day') {
                await resetTutorial({ type: 'home-day', pageKey: 'home', day: Number(button.dataset.tutorialDay) });
            } else if (kind === 'home-all') {
                await resetTutorial({ type: 'home-all', pageKey: 'home' });
            } else {
                await resetTutorial({ type: 'page', pageKey: kind });
            }
        } finally {
            tutorialResetRunning = false;
            button.removeAttribute('aria-busy');
        }
    }

    async function performTutorialReset(selection) {
        async function syncSevenDayChoice() {
            try {
                await window.NekoClickGuideState.refresh();
                await window.NekoClickGuideState.update('choose', { choice: 'seven-day' });
            } catch (error) {
                console.warn('[MemoryBrowser] Seven-day reset committed; mode sync failed:', error);
            }
        }
        if (selection.type === 'home-day') {
            if (window.AvatarFloatingGuideReset && typeof window.AvatarFloatingGuideReset.resetAvatarFloatingGuideDay === 'function') {
                await window.AvatarFloatingGuideReset.resetAvatarFloatingGuideDay(selection.day, {
                    source: 'memory_browser_reset_select',
                });
            } else if (window.AvatarFloatingGuideReset && typeof window.AvatarFloatingGuideReset.resetHomeTutorialDay === 'function') {
                await window.AvatarFloatingGuideReset.resetHomeTutorialDay(selection.day, {
                    source: 'memory_browser_reset_select',
                });
            } else if (typeof window.resetHomeTutorialDay === 'function') {
                await window.resetHomeTutorialDay(selection.day, {
                    source: 'memory_browser_reset_select',
                });
            }
            await syncSevenDayChoice();
            return;
        }
        if (selection.type === 'home-all') {
            if (window.AvatarFloatingGuideReset && typeof window.AvatarFloatingGuideReset.resetAllAvatarFloatingGuideDays === 'function') {
                await window.AvatarFloatingGuideReset.resetAllAvatarFloatingGuideDays({
                    source: 'memory_browser_reset_home_all',
                });
            } else if (typeof window.resetAllAvatarFloatingGuideDays === 'function') {
                await window.resetAllAvatarFloatingGuideDays({
                    source: 'memory_browser_reset_home_all',
                });
            }
            await syncSevenDayChoice();
            await showTutorialResetNotice(getTutorialHomeAllResetSuccessMessage());
            return;
        }
        if (selection.type === 'page' && typeof window.resetTutorialForPage === 'function') {
            if (selection.pageKey === 'all') {
                if (window.AvatarFloatingGuideReset && typeof window.AvatarFloatingGuideReset.resetAllAvatarFloatingGuideDays === 'function') {
                    await window.AvatarFloatingGuideReset.resetAllAvatarFloatingGuideDays({
                        source: 'memory_browser_reset_all',
                    });
                } else if (typeof window.resetAllAvatarFloatingGuideDays === 'function') {
                    await window.resetAllAvatarFloatingGuideDays({
                        source: 'memory_browser_reset_all',
                    });
                }
            }
            await window.resetTutorialForPage(selection.pageKey);
            if (selection.pageKey === 'all') await syncSevenDayChoice();
        }
    }

    // 以前「重新激活教程」是一颗按钮加二选一的弹窗，现在面板里各是各的一行。
    // 弹窗这条路还留着（window.resetClickGuide），两边选定以后做的是同一件事：commitTutorialReactivation。
    async function resetClickGuide() {
        try {
            const choice = await window.NekoTutorialReactivation.open(commitTutorialReactivation);
            if (choice) await showTutorialResetNotice(choice === 'click'
                ? translate('clickGuide.resetSuccess', '点击引导已重置，刷新主页即可开始。七天教程进度保持不变。')
                : getTutorialHomeAllResetSuccessMessage());
        } catch (error) {
            console.error('[MemoryBrowser] Click guide reset failed:', error);
            await showTutorialResetNotice(translate('clickGuide.saveFailed', '保存失败，请重试。'), { variant: 'error' });
        }
    }

    async function commitTutorialReactivation(choice) {
        if (choice === 'seven-day') {
            const reset = window.AvatarFloatingGuideReset?.resetAllAvatarFloatingGuideDays
                || window.resetAllAvatarFloatingGuideDays;
            if (!reset) throw new Error('Seven-day reset unavailable');
            await reset({ source: 'memory_browser_reactivate' });
            // The authoritative seven-day reset has committed. Its newer
            // resetHistory supersedes the old click mode even if this
            // auxiliary mode write fails; do not offer a misleading cancel.
            try {
                await window.NekoClickGuideState.refresh();
                await window.NekoClickGuideState.update('choose', { choice });
            } catch (error) {
                console.warn('[MemoryBrowser] Seven-day replay activated; mode sync failed:', error);
            }
            return;
        }
        // Commit the selected mode only after its reset succeeds.
        await window.NekoClickGuideState.refresh();
        await window.NekoClickGuideState.update('choose', { choice });
    }

    // 面板里「主页的点击引导」那一行
    async function replayClickGuide() {
        try {
            await commitTutorialReactivation('click');
            await showTutorialResetNotice(
                translate('clickGuide.resetSuccess', '点击引导已重置，刷新主页即可开始。七天教程进度保持不变。')
            );
        } catch (error) {
            console.error('[MemoryBrowser] Click guide reset failed:', error);
            await showTutorialResetNotice(translate('clickGuide.saveFailed', '保存失败，请重试。'), { variant: 'error' });
        }
    }

    async function resetTutorial(selection) {
        try {
            return await performTutorialReset(selection);
        } catch (error) {
            console.error('[MemoryBrowser] 新手教程重置失败:', error);
            await showTutorialResetNotice(
                translate('tutorial.reset.dayFailed', '新手教程重置失败，请稍后再试。'),
                { variant: 'error' }
            );
            return false;
        }
    }

    function sleep(ms) {
        return new Promise(function (resolve) {
            window.setTimeout(resolve, ms);
        });
    }

    function setStoragePreflightBusy(busy) {
        storagePreflightBusy = !!busy;
        renderStorageRestartButton();
    }

    function openStorageLocationManager(opener) {
        const state = storageLocationState || {};
        const bootstrap = state.bootstrap || {};
        const blockingReason = String(state.blockingReason || '').trim();
        const blockingNonRecoverable = blockingReason && !RECOVERABLE_STORAGE_BLOCKING_REASONS.has(blockingReason);
        if (state.loadFailed || blockingNonRecoverable || !String(bootstrap.current_root || '').trim()) {
            setElementText('storage-location-status', translate('memory.storageManagementUnavailable', '当前存储位置暂不可用'));
            return;
        }

        const modal = document.getElementById('storage-location-modal');
        if (!modal || !modal.hidden) return;
        setElementText('storage-modal-current-root', displayPath(bootstrap.current_root));

        const input = document.getElementById('storage-target-root-input');
        if (input) {
            input.value = '';
            input.placeholder = translate('memory.storageTargetPlaceholder', '选择或输入新的数据位置');
        }
        storagePreflightState = null;
        setStoragePreflightBusy(false);
        setStoragePreflightResult('', '');
        if (storageRestartInFlight) sayStorageRestartSlow();
        renderStorageRestartButton();
        syncStorageTargetLandsHint();
        storageLocationModalOpener = opener;
        showMemorySurface(modal);
        document.body.classList.add('storage-location-memory-modal-open');
        (input || document.getElementById('storage-location-modal-close'))?.focus({ preventScroll: true });
    }

    // 「取消」、右上角的关闭、点遮罩、Escape 走这里
    function requestCloseStorageLocationManager() {
        if (storageRestartRequested) return;
        closeStorageLocationManager();
    }

    function closeStorageLocationManager(restoreFocus = true) {
        storageLocationSession = {};
        hideMemorySurface(document.getElementById('storage-location-modal'));
        document.body.classList.remove('storage-location-memory-modal-open');
        const input = document.getElementById('storage-target-root-input');
        if (input) {
            input.disabled = false;
        }
        if (restoreFocus) restoreMemoryAuxiliaryPanelFocus(storageLocationModalOpener, true);
        storageLocationModalOpener = null;
    }

    function openStorageLocationFromHash() {
        if (window.location.hash !== '#change-storage-location') return;
        if (isMemoryUnsavedSwitchPending()) return;
        if (activeMemoryAuxiliaryPanel !== 'settings') openMemoryAuxiliaryPanel('settings');
        if (activeMemoryAuxiliaryPanel !== 'settings') return;
        window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search);
        openStorageLocationManager(document.getElementById('storage-location-manage-btn'));
    }

    function initStorageLocationControls() {
        document.getElementById('storage-location-open-btn')?.addEventListener('click', openCurrentStorageRoot);
        const manageButton = document.getElementById('storage-location-manage-btn');
        manageButton?.addEventListener('click', () => openStorageLocationManager(manageButton));
        document.getElementById('storage-location-modal-close')?.addEventListener('click', requestCloseStorageLocationManager);
        document.getElementById('storage-location-cancel-btn')?.addEventListener('click', requestCloseStorageLocationManager);
        const modal = document.getElementById('storage-location-modal');
        modal?.addEventListener('click', function (event) {
            if (event.target === modal) requestCloseStorageLocationManager();
        });
        document.getElementById('storage-location-pick-btn')?.addEventListener('click', pickStorageTargetDirectory);
        document.getElementById('storage-target-root-input')?.addEventListener('input', function () {
            syncStorageTargetLandsHint();
            if (storageRestartInFlight) return;
            storagePreflightState = null;
            setStoragePreflightResult('', '');
            renderStorageRestartButton();
        });
        document.getElementById('storage-location-restart-btn')?.addEventListener('click', preflightAndRestartWithStorageLocation);
    }

    async function pickStorageTargetDirectory() {
        const startPath = getStorageDirectoryPickerStartPath();
        setStoragePreflightBusy(true);
        try {
            let payload = null;
            const host = window.nekoHost;
            if (host && typeof host.pickDirectory === 'function') {
                try {
                    const result = await host.pickDirectory({
                        startPath,
                        title: translate('memory.storagePickTarget', '选择位置')
                    });
                    if (!result || typeof result !== 'object') {
                        console.warn('[MemoryBrowser] host directory picker returned invalid result, falling back to backend:', result);
                    } else {
                        payload = result;
                    }
                } catch (e) {
                    console.warn('[MemoryBrowser] host directory picker failed, falling back to backend:', e);
                }
            }
            if (!payload) {
                const resp = await fetch('/api/storage/location/pick-directory', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ start_path: startPath })
                });
                payload = await readJsonResponse(resp);
                if (!resp.ok || !payload || payload.ok !== true) {
                    throw new Error(storageErrorMessage(payload, translate('memory.storagePickTargetFailed', '选择目标位置失败，请手动输入路径')));
                }
            }
            if (payload.cancelled) {
                return;
            }
            const selectedRoot = String(payload.selected_root || '').trim();
            if (!selectedRoot) {
                throw new Error('empty selected_root');
            }
            applyStorageTargetRootDisplay(selectedRoot);
            storagePreflightState = null;
            setStoragePreflightResult('', '');
            renderStorageRestartButton();
        } catch (e) {
            console.warn('[MemoryBrowser] pick storage target failed:', e);
            setStoragePreflightResult(translate('memory.storagePickTargetFailed', '选择目标位置失败，请手动输入路径'), 'error');
        } finally {
            setStoragePreflightBusy(false);
        }
    }

    function formatPreflightResult(payload) {
        if (!payload || payload.ok !== true) {
            return translate('memory.storagePreflightFailed', '预检失败');
        }
        if (payload.blocking_error_code || payload.blocking_error_message) {
            return storageErrorMessage(payload, translate('memory.storagePreflightFailed', '预检失败'));
        }
        if (payload.result === 'restart_not_required') {
            return translate('memory.storageAlreadyCurrentRoot', '当前已在该位置');
        }

        const lines = [
            translate('memory.storagePreflightReady', '预检通过。更改存储位置后会重启，旧数据默认保留。'),
            translate('memory.storagePreflightTarget', '目标位置：{{path}}', {
                path: String(payload.target_root || payload.selected_root || '')
            })
        ];
        if (payload.requires_existing_target_confirmation) {
            lines.push(payload.existing_target_confirmation_message || translate('memory.storageExistingTargetWarning', '目标位置已经包含现有数据，后续确认迁移前需要二次确认。'));
        }
        return lines.filter(Boolean).join('\n');
    }

    async function runStorageLocationPreflight(options) {
        const keepBusy = !!(options && options.keepBusy);
        const input = document.getElementById('storage-target-root-input');
        let selectedRoot = input ? String(input.value || '').trim() : '';
        if (!selectedRoot) {
            setStoragePreflightResult(translate('memory.storageTargetRequired', '请先选择或输入目标位置'), 'error');
            return null;
        }
        selectedRoot = applyStorageTargetRootDisplay(selectedRoot);
        const session = storageLocationSession;
        setStoragePreflightBusy(true);
        setStoragePreflightResult(translate('memory.storagePreflightRunning', '正在预检...'), 'success');
        try {
            const resp = await fetch('/api/storage/location/preflight', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    selected_root: selectedRoot,
                    selection_source: 'custom'
                })
            });
            const payload = await readJsonResponse(resp);
            if (session !== storageLocationSession || input.value !== selectedRoot) return null;
            if (!resp.ok || !payload || payload.ok !== true) {
                throw new Error(storageErrorMessage(payload, translate('memory.storagePreflightFailed', '预检失败')));
            }
            storagePreflightState = payload;
            const isBlocked = !!(payload.blocking_error_code || payload.blocking_error_message);
            setStoragePreflightResult(formatPreflightResult(payload), isBlocked ? 'error' : 'success');
            renderStorageRestartButton();
            return payload;
        } catch (e) {
            console.warn('[MemoryBrowser] storage location preflight failed:', e);
            if (session !== storageLocationSession) return null;
            storagePreflightState = null;
            setStoragePreflightResult(String(e && e.message ? e.message : translate('memory.storagePreflightFailed', '预检失败')), 'error');
            renderStorageRestartButton();
            return null;
        } finally {
            if (!keepBusy) {
                setStoragePreflightBusy(false);
            }
        }
    }

    async function restartWithStorageLocation(options) {
        const keepBusy = !!(options && options.keepBusy);
        if (!storagePreflightState || storagePreflightState.result !== 'restart_required') {
            setStoragePreflightResult(translate('memory.storagePreflightRequired', '请先完成预检'), 'error');
            renderStorageRestartButton();
            return false;
        }
        const preview = storagePreflightState;
        const selectedRoot = String(preview.selected_root || preview.target_root || '').trim();
        if (!selectedRoot) {
            setStoragePreflightResult(translate('memory.storagePreflightFailed', '预检失败'), 'error');
            return false;
        }

        const request = {
            selected_root: selectedRoot,
            selection_source: preview.selection_source || 'custom',
            confirm_existing_target_content: !!preview.requires_existing_target_confirmation,
        };
        if (typeof preview.target_work_revision === 'string' && preview.target_work_revision) {
            request.target_work_revision = preview.target_work_revision;
        }
        if (request.confirm_existing_target_content) {
            const input = document.getElementById('storage-target-root-input');
            const shownPath = input?.value;
            const message = preview.existing_target_confirmation_message
                || translate('memory.storageExistingTargetWarning', '目标位置已经包含现有数据，后续确认迁移前需要二次确认。');
            const session = storageLocationSession;
            const confirmed = await window.showConfirm(message, translate('memory.storageManagementTitle', '更改存储位置'), {
                okText: translate('memory.storageConfirmRestart', '确认并重启')
            });
            if (!confirmed || session !== storageLocationSession
                || storagePreflightState !== preview || input?.value !== shownPath) return false;
        }

        const restartBtn = document.getElementById('storage-location-restart-btn');
        if (restartBtn) {
            restartBtn.disabled = true;
        }
        let restartAccepted = false;
        setStoragePreflightBusy(true);
        setStorageRestartRequested(true);
        storageRestartInFlight = true;
        setStoragePreflightResult(translate('memory.storageRestartStarting', '正在准备重启...'), 'success');
        const letGo = window.setTimeout(function () {
            setStorageRestartRequested(false);
            sayStorageRestartSlow();
        }, STORAGE_RESTART_PATIENCE_MS);
        const answered = function () {
            window.clearTimeout(letGo);
            storageRestartInFlight = false;
            setStorageRestartRequested(false);
        };
        try {
            const resp = await fetch('/api/storage/location/restart', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(request)
            });
            const payload = await readJsonResponse(resp);
            if (!resp.ok || !payload || payload.ok !== true) {
                if (payload?.error_code === 'target_confirmation_required' && storagePreflightState === preview) {
                    storagePreflightState = null;
                }
                throw new Error(storageErrorMessage(payload, translate('memory.storageRestartFailed', '重启请求失败')));
            }
            restartAccepted = true;
            answered();
            setStoragePreflightResult(translate('memory.storageRestartInitiated', '已请求重启。应用即将进入维护状态，请等待重启完成。'), 'success');
            notifyStorageRestartInitiated(payload, selectedRoot);
            storagePreflightState = null;
            const input = document.getElementById('storage-target-root-input');
            if (input) {
                input.disabled = true;
            }
            renderStorageRestartButton();
            await closeStorageManagerAfterRestartNotice(payload);
            return true;
        } catch (e) {
            console.warn('[MemoryBrowser] storage location restart failed:', e);
            answered();
            const reason = String(e && e.message ? e.message : translate('memory.storageRestartFailed', '重启请求失败'));
            setStoragePreflightResult(reason, 'error');
            // 等得太久、弹窗已经关掉了：写在设置里「存储位置」那一行，不让人一直以为会重启
            if (!document.body.classList.contains('storage-location-memory-modal-open')) setElementText('storage-location-status', reason);
            renderStorageRestartButton();
            return false;
        } finally {
            if (!restartAccepted && !keepBusy) {
                setStoragePreflightBusy(false);
            }
        }
    }

    async function preflightAndRestartWithStorageLocation() {
        const session = storageLocationSession;
        const payload = await runStorageLocationPreflight({ keepBusy: true });
        // 等结果的时候人已经取消了（也许又打开了一次）：到此为止，不重启，也不碰后来那一次的样子
        if (session !== storageLocationSession) return;
        if (
            !payload
            || payload !== storagePreflightState
            || payload.result !== 'restart_required'
            || payload.blocking_error_code
            || payload.blocking_error_message
        ) {
            setStoragePreflightBusy(false);
            focusStorageRestartButton();
            return;
        }

        const restartAccepted = await restartWithStorageLocation({ keepBusy: true });
        if (!restartAccepted && session === storageLocationSession) {
            setStoragePreflightBusy(false);
            focusStorageRestartButton();
        }
    }

    // 忙的时候「确认并重启」是禁用的，点它的焦点会掉到页面上：没成，按钮又能点了，把焦点放回去（人自己走开了就不动）
    function focusStorageRestartButton() {
        const button = document.getElementById('storage-location-restart-btn');
        const active = document.activeElement;
        if (button && !button.disabled && (!active || active === document.body)) button.focus({ preventScroll: true });
    }

    function buildStorageRestartMessage(payload, selectedRoot) {
        const normalizedPayload = payload && typeof payload === 'object' ? payload : {};
        return {
            type: STORAGE_RESTART_MESSAGE_TYPE,
            sender_id: STORAGE_RESTART_SENDER_ID,
            payload: Object.assign({}, normalizedPayload, {
                selected_root: String(normalizedPayload.selected_root || selectedRoot || '').trim(),
                target_root: String(normalizedPayload.target_root || normalizedPayload.selected_root || selectedRoot || '').trim()
            })
        };
    }

    function notifyStorageRestartInitiated(payload, selectedRoot) {
        const message = buildStorageRestartMessage(payload, selectedRoot);
        try {
            if (typeof BroadcastChannel !== 'undefined') {
                const channel = new BroadcastChannel(STORAGE_RESTART_CHANNEL);
                channel.postMessage(message);
                channel.close();
            }
        } catch (e) {
            console.warn('[MemoryBrowser] storage restart broadcast failed:', e);
        }

        try {
            if (window.opener && !window.opener.closed) {
                window.opener.postMessage(message, PARENT_ORIGIN);
            }
        } catch (e) {
            console.warn('[MemoryBrowser] storage restart opener notification failed:', e);
        }

        try {
            if (window.parent && window.parent !== window) {
                window.parent.postMessage(message, PARENT_ORIGIN);
            }
        } catch (e) {
            console.warn('[MemoryBrowser] storage restart parent notification failed:', e);
        }
    }

    async function closeStorageManagerAfterRestartNotice(payload) {
        await sleep(250);
        const host = window.nekoHost;
        if (host && typeof host.closeWindow === 'function') {
            try {
                const result = await host.closeWindow();
                if (!result || result.ok !== false) {
                    return;
                }
            } catch (e) {
                console.warn('[MemoryBrowser] host closeWindow failed after storage restart:', e);
            }
        }

        const hasExternalOwner = !!(
            (window.opener && !window.opener.closed)
            || (window.parent && window.parent !== window)
        );
        if (hasExternalOwner) {
            try {
                window.close();
                await sleep(150);
                if (window.closed) {
                    return;
                }
            } catch (_) {}
        }
        await showStandaloneStorageMaintenanceOverlay(payload);
    }

    function ensureStylesheet(href) {
        if (document.querySelector('link[href="' + href + '"]')) {
            return;
        }
        const link = document.createElement('link');
        link.rel = 'stylesheet';
        link.href = href;
        document.head.appendChild(link);
    }

    // Concurrent maintenance notifications share both script loads. A failed
    // request must remain retryable, including failure of the second script.
    let standaloneStorageLoad = null;
    function loadStorageScript(src, configureScript) {
        return new Promise(function (resolve, reject) {
            const script = document.createElement('script');
            script.src = src;
            if (configureScript) configureScript(script);
            script.onload = function () { resolve(); };
            script.onerror = function () {
                script.remove();
                reject(new Error('failed to load ' + src));
            };
            document.body.appendChild(script);
        });
    }

    async function ensureStandaloneStorage() {
        if (window.appStorageLocation) return;
        if (standaloneStorageLoad) return standaloneStorageLoad;
        standaloneStorageLoad = (async function () {
            if (!window.__NEKO_APP_SHELL__?.hasDomain('app-storage-location')) {
                await loadStorageScript('/static/dist/app-shell/neko-storage-location.iife.js');
            }
            await loadStorageScript('/static/dist/app-shell/init.js', function (script) {
                script.setAttribute('data-init-domain', 'app-storage-location');
                script.setAttribute('data-storage-location-auto-start', 'false');
            });
        })();
        try { await standaloneStorageLoad; }
        finally { standaloneStorageLoad = null; }
    }

    async function showStandaloneStorageMaintenanceOverlay(payload) {
        try {
            ensureStylesheet('/static/css/storage-location.css');
            await ensureStandaloneStorage();
            if (
                window.appStorageLocation
                && typeof window.appStorageLocation.enterExternalMaintenanceMode === 'function'
            ) {
                window.appStorageLocation.enterExternalMaintenanceMode(payload || {});
                const overlay = document.querySelector('#storage-location-overlay:not([hidden])');
                if (overlay) {
                    closeStorageLocationManager(false);
                    overlay.querySelector('.storage-location-close')?.focus({ preventScroll: true });
                }
            }
        } catch (e) {
            console.warn('[MemoryBrowser] standalone storage maintenance overlay failed:', e);
        }
    }

    function renderMemoryBrowserLimitedState(state) {
        memoryStorageLimited = true;
        currentMemoryFile = null;
        currentMemoryIdentityToken = null;
        currentCatName = '';
        repetitionInsightsCharacterOverride = '';
        chatData = [];
        memoryFileRequestId++;
        resetRepetitionInsightsState();

        const list = document.getElementById('memory-file-list');
        if (list) {
            list.innerHTML = '';
            const item = document.createElement('li');
            item.className = 'memory-role-note is-limited';
            item.textContent = describeStorageState(state);
            list.appendChild(item);
        }

        const editDiv = document.getElementById('memory-chat-edit');
        if (editDiv) {
            dropRecentEdits();
            recentReloading = false;
            recentBaseline = new Map();
            setRecentState('limited');
            syncRecentDirty();
            window.__nekoMemoryStorageReady = false;
            window.__nekoMemoryLimitedMode = true;
            if (window.nekoMemoryImprint && typeof window.nekoMemoryImprint.setActiveTab === 'function') {
                window.nekoMemoryImprint.setActiveTab('recent');
            }
            window.dispatchEvent(new CustomEvent('neko:memory-limited-state'));
        }

        const saveRow = document.getElementById('save-row');
        if (saveRow) {
            saveRow.style.display = 'none';
        }
        setMemoryCurrentRoleName('');
        memoryToggleSettings.forEach(renderMemoryToggle);
        updateExternalImportButton();
    }

    async function openCurrentStorageRoot() {
        const currentRoot = String(storageLocationState.bootstrap && storageLocationState.bootstrap.current_root || '').trim();
        if (!currentRoot) {
            setElementText('storage-location-status', translate('memory.storageManagementUnavailable', '当前存储位置暂不可用'));
            return;
        }
        const openBtn = document.getElementById('storage-location-open-btn');
        if (openBtn) {
            openBtn.disabled = true;
        }
        try {
            const host = window.nekoHost;
            if (host && typeof host.openPath === 'function') {
                try {
                    const result = await host.openPath({ path: currentRoot });
                    if (result && result.ok === false) {
                        throw new Error(result.error || 'openPath failed');
                    }
                    setElementText('storage-location-status', '');
                    return;
                } catch (hostError) {
                    console.warn('[MemoryBrowser] host openPath failed, falling back to backend:', hostError);
                }
            }
            const resp = await fetch('/api/storage/location/open-current', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' }
            });
            const payload = await readJsonResponse(resp);
            if (resp.ok && payload && payload.ok === true) {
                setElementText('storage-location-status', '');
                return;
            }
            if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
                await navigator.clipboard.writeText(currentRoot);
                setElementText('storage-location-status', translate('memory.storagePathCopied', '已复制当前目录路径'));
                return;
            }
            setElementText('storage-location-status', translate('memory.storageOpenPathUnavailable', '当前环境无法直接打开目录，请手动复制路径'));
        } catch (e) {
            console.warn('[MemoryBrowser] open current storage root failed:', e);
            setElementText('storage-location-status', translate('memory.storageOpenPathFailed', '打开当前目录失败'));
        } finally {
            if (openBtn) {
                openBtn.disabled = storageLocationState.loadFailed || !currentRoot;
            }
        }
    }

    /** Normalize message body from recent_*.json (string or OpenAI-style content blocks). */
    function extractDataContent(data) {
        if (!data || data.content === undefined || data.content === null) {
            return '';
        }
        const c = data.content;
        if (typeof c === 'string') {
            return c;
        }
        if (Array.isArray(c)) {
            const parts = [];
            for (let i = 0; i < c.length; i++) {
                const block = c[i];
                if (block && typeof block === 'object' && block.type === 'text' && block.text != null) {
                    parts.push(String(block.text));
                } else if (typeof block === 'string') {
                    parts.push(block);
                }
            }
            return parts.join('\n');
        }
        return String(c);
    }

    // 小剧场记忆胶囊带有来源 / 周目等元数据，只能经剧场流程维护。浏览器里只读展示，
    // 保存时带上 source_index，由服务端原样保留胶囊。
    const THEATER_MEMORY_SOURCE = 'theater_numeric_v2';

    function isTheaterMemoryItem(item) {
        if (!item || typeof item !== 'object') return false;
        let metadata = item.metadata;
        if (!metadata || typeof metadata !== 'object') {
            const data = item.data;
            metadata = data && typeof data === 'object' ? data.metadata : null;
        }
        return !!metadata && typeof metadata === 'object' && metadata.source === THEATER_MEMORY_SOURCE;
    }

    // ── 近期对话：时间 ──
    // 角色的话开头有 [20261210 Thu 08:35] 这样一段。写进文件的只有这一种写法（main_logic/cross_server.py，星期跟着系统的语言走）；
    // 别的方括号，哪怕里面带着钟点（「[Meet at 12:30]」），都是那句话本身。
    const RECENT_TIME_PREFIX_RE = /^\[(\d{4})(\d{2})(\d{2}) [^\]\s]+ (\d{2}):(\d{2})\]/;

    // 开头那一段时间：原样的字（prefix）和它说的那一刻（date）。不是这种写法、或者没有这样一天一刻，就是 null。
    function readRecentTimePrefix(text) {
        const head = text.match(RECENT_TIME_PREFIX_RE);
        if (!head) return null;
        const [year, month, day, hour, minute] = head.slice(1).map(Number);
        const date = new Date(year, month - 1, day, hour, minute);
        // 2 月 30 日、25 点这种，Date 会自己往后推到别的日子上
        const real = date.getFullYear() === year && date.getMonth() === month - 1 && date.getDate() === day
            && hour < 24 && minute < 60;
        return real ? { prefix: head[0], date: date, clock: head[4] + ':' + head[5] } : null;
    }

    function recentItemMetadata(item) {
        if (item.metadata && typeof item.metadata === 'object') return item.metadata;
        const nested = item.data && typeof item.data === 'object' ? item.data.metadata : null;
        return nested && typeof nested === 'object' ? nested : {};
    }

    // 同步来的对话把时间放在元数据里（毫秒数，写成一串数字）。只拿来看，保存时不写回去。
    function readRecentMemoryTime(item) {
        const raw = recentItemMetadata(item).recent_memory_time;
        if (typeof raw !== 'string' || !/^[0-9]{1,16}$/.test(raw)) return null;
        const millis = Number(raw);
        if (!Number.isSafeInteger(millis)) return null;
        return Number.isFinite(new Date(millis).getTime()) ? millis : null;
    }

    // 一句话拆成：开头那段时间（原样）、正文、哪一天（不知道就是 null）、几点几分（不知道就是空的）。
    function recentLineParts(msg) {
        const text = String(msg.text || '');
        const hers = msg.role === 'ai';
        const head = hers ? readRecentTimePrefix(text) : null;
        const rest = head ? text.slice(head.prefix.length).trim() : '';
        if (rest) return { prefix: head.prefix, body: rest, date: head.date, clock: head.clock };
        const known = Number.isFinite(msg.at) ? new Date(msg.at) : null;
        const pad = value => String(value).padStart(2, '0');
        return {
            prefix: '',
            body: hers ? text.trim() : text,
            date: known,
            // 用户说的话不写时间，知道的话只用来认日子
            clock: known && hers ? pad(known.getHours()) + ':' + pad(known.getMinutes()) : '',
        };
    }

    // 日子的写法，近期对话和历史对话用同一套：「12月10日 周四」，不是今年的带上年份，各语言照自己的习惯排。
    function formatMemoryDay(date, fields) {
        const language = (window.i18next && window.i18next.language) || document.documentElement.lang || 'zh-CN';
        let parts;
        try {
            parts = new Intl.DateTimeFormat(language, fields).formatToParts(date);
        } catch (_error) {
            parts = new Intl.DateTimeFormat(undefined, fields).formatToParts(date);
        }
        // 中文会连成「12月10日周四」，星期前面空一格
        return parts.map(function (part, index) {
            const before = index > 0 ? parts[index - 1].value : '';
            return part.type === 'weekday' && before.endsWith('日') ? ' ' + part.value : part.value;
        }).join('');
    }

    function memoryDayLabel(date) {
        const fields = { month: 'long', day: 'numeric', weekday: 'short' };
        if (date.getFullYear() !== new Date().getFullYear()) fields.year = 'numeric';
        return formatMemoryDay(date, fields);
    }

    window.nekoMemoryDay = { format: formatMemoryDay, label: memoryDayLabel };

    function setMemoryRowDeleteButtonsEnabled(enabled) {
        document.querySelectorAll('#memory-chat-edit .recent-act').forEach(btn => {
            btn.disabled = !enabled;
        });
    }

    function teardownMemoryRowExit() {
        const editor = document.getElementById('memory-chat-edit');
        const hadPendingExit = memoryRowExitInProgress || Boolean(
            editor && editor.querySelector('.chat-item.is-exit-ready, .chat-item.is-reflowing')
        );
        memoryRowExitOperationId += 1;
        if (memoryRowExitTimer) {
            window.clearTimeout(memoryRowExitTimer);
            memoryRowExitTimer = 0;
        }
        memoryRowAnimations.forEach(animation => animation.cancel());
        memoryRowAnimations.clear();
        memoryRowExitInProgress = false;
        if (hadPendingExit && editor) {
            // pagehide may enter the back-forward cache instead of destroying the page.
            // Re-render from the already-updated chatData so cancelled animations cannot
            // leave restored rows invisible or permanently pointer-blocked.
            renderChatEdit();
        }
        setMemoryRowDeleteButtonsEnabled(true);
    }

    function getMemoryChatRowKey(message) {
        if (!message || typeof message !== 'object') return '';
        if (!memoryChatRowKeys.has(message)) {
            memoryChatRowKeySequence += 1;
            memoryChatRowKeys.set(message, `memory-row-${memoryChatRowKeySequence}`);
        }
        return memoryChatRowKeys.get(message);
    }

    function trackMemoryRowAnimation(animation) {
        memoryRowAnimations.add(animation);
        animation.finished.then(
            () => memoryRowAnimations.delete(animation),
            () => memoryRowAnimations.delete(animation)
        );
        return animation;
    }

    function captureMemoryRowPositions(excludedItems) {
        const excluded = new Set(excludedItems || []);
        const positions = new Map();
        document.querySelectorAll('#memory-chat-edit [data-chat-row-key]').forEach(item => {
            if (excluded.has(item)) return;
            const key = item.getAttribute('data-chat-row-key');
            // 日子来回交错时，同一天的标题不止一个，分不清谁是谁：这几个不参加补位的动画
            positions.set(key, positions.has(key) ? null : item.getBoundingClientRect().top);
        });
        return positions;
    }

    function animateMemoryRowReflow(previousPositions) {
        if (!previousPositions || !previousPositions.size || !Element.prototype.animate) return [];
        const animations = [];
        document.querySelectorAll('#memory-chat-edit [data-chat-row-key]').forEach(item => {
            const key = item.getAttribute('data-chat-row-key');
            if (!Number.isFinite(previousPositions.get(key))) return;
            const deltaY = previousPositions.get(key) - item.getBoundingClientRect().top;
            if (Math.abs(deltaY) < 0.5) return;
            item.classList.add('is-reflowing');
            const animation = trackMemoryRowAnimation(item.animate([
                { transform: `translateY(${deltaY}px)` },
                { transform: 'translateY(0)' }
            ], {
                duration: MEMORY_ROW_REFLOW_MS,
                easing: 'cubic-bezier(0.2, 0, 0, 1)'
            }));
            animation.finished.then(
                () => item.classList.remove('is-reflowing'),
                () => item.classList.remove('is-reflowing')
            );
            animations.push(animation);
        });
        return animations;
    }

    function exitChatItems(items, onComplete, options) {
        const targets = (items || []).filter(Boolean);
        const config = options && typeof options === 'object' ? options : {};
        if (!targets.length) {
            if (typeof onComplete === 'function') onComplete();
            return;
        }

        const reduceMotion = window.matchMedia
            && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        if (reduceMotion) {
            if (typeof onComplete === 'function') onComplete();
            return;
        }

        memoryRowExitInProgress = true;
        setMemoryRowDeleteButtonsEnabled(false);
        const operationId = ++memoryRowExitOperationId;
        const previousPositions = captureMemoryRowPositions(targets);
        const batchExit = config.batch === true || targets.length > 1;
        const batchStaggerSpan = batchExit
            ? Math.min(
                (targets.length - 1) * MEMORY_ROW_EXIT_STAGGER_MS,
                MEMORY_ROW_EXIT_MAX_STAGGER_MS
            )
            : 0;
        let reflowStarted = false;
        let finished = false;

        const finish = () => {
            if (finished || operationId !== memoryRowExitOperationId) return;
            finished = true;
            if (memoryRowExitTimer) {
                window.clearTimeout(memoryRowExitTimer);
            }
            memoryRowExitTimer = 0;
            memoryRowExitInProgress = false;
            setMemoryRowDeleteButtonsEnabled(true);
        };

        const beginReflow = () => {
            if (reflowStarted || operationId !== memoryRowExitOperationId) return;
            reflowStarted = true;
            if (memoryRowExitTimer) window.clearTimeout(memoryRowExitTimer);
            memoryRowExitTimer = 0;
            if (typeof onComplete === 'function') onComplete();
            setMemoryRowDeleteButtonsEnabled(false);
            const reflowAnimations = animateMemoryRowReflow(previousPositions);
            if (!reflowAnimations.length) {
                finish();
                return;
            }
            Promise.allSettled(reflowAnimations.map(animation => animation.finished)).then(finish);
            memoryRowExitTimer = window.setTimeout(finish, MEMORY_ROW_REFLOW_MS + 80);
        };

        if (!Element.prototype.animate) {
            beginReflow();
            return;
        }

        const exitAnimations = targets.map((item, index) => {
            const delay = batchExit
                ? (index / Math.max(1, targets.length - 1)) * batchStaggerSpan
                : 0;
            item.classList.add('is-exit-ready', 'is-leaving');
            // 气泡朝说它的那一侧收起来（从哪个角收由样式表定）
            return trackMemoryRowAnimation(item.animate([
                { opacity: 1, transform: 'scale(1)' },
                { opacity: 0, transform: 'scale(0.86)' }
            ], {
                duration: MEMORY_ROW_EXIT_MS,
                delay,
                easing: 'cubic-bezier(0.4, 0, 1, 1)',
                fill: 'forwards'
            }));
        });
        Promise.allSettled(exitAnimations.map(animation => animation.finished)).then(beginReflow);
        memoryRowExitTimer = window.setTimeout(
            beginReflow,
            MEMORY_ROW_EXIT_FALLBACK_MS + batchStaggerSpan
        );
    }

    function setRoleSelected(item, selected) {
        if (!item) return;
        item.classList.toggle('selected', selected);
        const button = item.querySelector('.cat-btn');
        if (!button) return;
        button.setAttribute('aria-current', selected ? 'true' : 'false');
    }

    const MEMORY_ROLE_ORIGIN_KEYS = {
        self: 'character.cardOriginSelf',
        imported: 'character.cardOriginImported',
        steam: 'character.cardOriginSteam',
        molili: 'character.cardOriginMolili'
    };

    function syncMemoryRoleNameOverflow(button) {
        const viewport = button?.querySelector('.memory-role-name-viewport');
        const roleName = viewport?.querySelector('.memory-role-name');
        if (!viewport || !roleName) return;

        const overflow = Math.max(0, roleName.scrollWidth - viewport.clientWidth);
        const isOverflowing = overflow > 1;
        button.classList.toggle('is-name-overflowing', isOverflowing);
        roleName.style.setProperty('--memory-role-name-shift', `${-overflow}px`);
        roleName.style.setProperty(
            '--memory-role-name-duration',
            `${Math.max(1800, Math.min(7000, Math.round(overflow / 32 * 1000)))}ms`
        );
    }

    function getMemoryRoleOriginLabel(origin) {
        const key = MEMORY_ROLE_ORIGIN_KEYS[origin];
        if (!key || !window.t) return origin;
        return window.t(key);
    }

    function getMemoryRoleSourceText(origin) {
        const sourceLabel = getMemoryRoleOriginLabel(origin);
        return window.t
            ? window.t('memory.roleSourceTooltip', { source: sourceLabel })
            : `Source: ${sourceLabel}`;
    }

    function createMemoryRoleSourceIcon(origin) {
        const svgNamespace = 'http://www.w3.org/2000/svg';
        const svg = document.createElementNS(svgNamespace, 'svg');
        svg.classList.add('memory-role-source-icon');
        svg.classList.add(`is-${origin}`);
        svg.setAttribute('viewBox', '0 0 24 24');
        svg.setAttribute('aria-hidden', 'true');

        const elements = {
            self: [
                ['path', { d: 'M5 5h14l2 6v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-7l2-6Z' }],
                ['path', { d: 'M3 11h18' }],
                ['circle', { cx: '17', cy: '15.5', r: '1' }]
            ],
            imported: [
                ['path', { d: 'M12 3v12' }],
                ['path', { d: 'm7 10 5 5 5-5' }],
                ['path', { d: 'M5 18v2h14v-2' }]
            ],
            // Molili 导入与通用导入共用同一下载箭头图形（提示文案已区分来源）
            molili: [
                ['path', { d: 'M12 3v12' }],
                ['path', { d: 'm7 10 5 5 5-5' }],
                ['path', { d: 'M5 18v2h14v-2' }]
            ],
            // Steam glyph from Simple Icons (CC0-1.0):
            // https://github.com/simple-icons/simple-icons/blob/develop/icons/steam.svg
            steam: [
                ['path', {
                    fill: 'currentColor',
                    stroke: 'none',
                    d: 'M11.979 0C5.678 0 .511 4.86.022 11.037l6.432 2.658c.545-.371 1.203-.59 1.912-.59.063 0 .125.004.188.006l2.861-4.142V8.91c0-2.495 2.028-4.524 4.524-4.524 2.494 0 4.524 2.031 4.524 4.527s-2.03 4.525-4.524 4.525h-.105l-4.076 2.911c0 .052.004.105.004.159 0 1.875-1.515 3.396-3.39 3.396-1.635 0-3.016-1.173-3.331-2.727L.436 15.27C1.862 20.307 6.486 24 11.979 24c6.627 0 11.999-5.373 11.999-12S18.605 0 11.979 0zM7.54 18.21l-1.473-.61c.262.543.714.999 1.314 1.25 1.297.539 2.793-.076 3.332-1.375.263-.63.264-1.319.005-1.949s-.75-1.121-1.377-1.383c-.624-.26-1.29-.249-1.878-.03l1.523.63c.956.4 1.409 1.5 1.009 2.455-.397.957-1.497 1.41-2.454 1.012H7.54zm11.415-9.303c0-1.662-1.353-3.015-3.015-3.015-1.665 0-3.015 1.353-3.015 3.015 0 1.665 1.35 3.015 3.015 3.015 1.663 0 3.015-1.35 3.015-3.015zm-5.273-.005c0-1.252 1.013-2.266 2.265-2.266 1.249 0 2.266 1.014 2.266 2.266 0 1.251-1.017 2.265-2.266 2.265-1.253 0-2.265-1.014-2.265-2.265z'
                }]
            ]
        };

        (elements[origin] || []).forEach(([tagName, attributes]) => {
            const child = document.createElementNS(svgNamespace, tagName);
            Object.entries(attributes).forEach(([name, value]) => {
                child.setAttribute(name, value);
            });
            svg.appendChild(child);
        });
        return svg;
    }

    function syncMemoryRoleSourceCopy(button) {
        if (!button) return;
        const origin = button.dataset.memoryRoleOrigin;
        if (!MEMORY_ROLE_ORIGIN_KEYS[origin]) return;

        const catName = button.dataset.catname || '';
        const sourceText = getMemoryRoleSourceText(origin);
        const tooltip = button.querySelector('.memory-role-source-tooltip');
        if (tooltip) tooltip.textContent = sourceText;
        button.setAttribute('aria-label', `${catName}. ${sourceText}`);
    }

    function syncMemoryRoleSourceCopies() {
        document.querySelectorAll(
            '#memory-file-list .cat-btn[data-memory-role-origin]'
        ).forEach(syncMemoryRoleSourceCopy);
    }

    function applyMemoryRoleSources(cardMetas, requestId) {
        if (requestId !== memoryRoleListRequestId) return;
        document.querySelectorAll('#memory-file-list .cat-btn[data-catname]').forEach(
            function (button, index) {
                const catName = button.dataset.catname || '';
                const origin = cardMetas?.[catName]?.origin;
                if (!MEMORY_ROLE_ORIGIN_KEYS[origin]) return;

                button.dataset.memoryRoleOrigin = origin;
                const source = document.createElement('span');
                source.className = `memory-role-source is-${origin}`;
                source.setAttribute('aria-hidden', 'true');
                const sourceIcon = createMemoryRoleSourceIcon(origin);
                const sourceTooltip = document.createElement('span');
                sourceTooltip.id = `memory-role-source-tooltip-${index}`;
                sourceTooltip.className = 'memory-role-source-tooltip';
                sourceTooltip.setAttribute('role', 'tooltip');
                source.append(sourceIcon, sourceTooltip);
                button.appendChild(source);
                syncMemoryRoleSourceCopy(button);
                syncMemoryRoleNameOverflow(button);
            }
        );
    }

    async function loadMemoryFileList() {
        const roleListRequestId = ++memoryRoleListRequestId;
        const ul = document.getElementById('memory-file-list');
        ul.innerHTML = `<li class="memory-role-note">${window.t ? window.t('memory.loading') : '加载中...'}</li>`;
        try {
            const resp = await fetch('/api/memory/recent_files');
            const data = await resp.json();
            ul.innerHTML = '';
            if (data.files && data.files.length) {
                const cardMetasPromise = fetch('/api/characters/card-metas')
                    .then(function (response) {
                        if (!response.ok) return {};
                        return response.json();
                    })
                    .then(function (metasData) {
                        return metasData?.metas || {};
                    })
                    .catch(function (error) {
                        console.error('Failed to load character origins:', error);
                        return {};
                    });

                // 获取当前猫娘名称
                let currentCatgirl = null;
                try {
                    const catgirlResp = await fetch('/api/characters/current_catgirl');
                    const catgirlData = await catgirlResp.json();
                    currentCatgirl = catgirlData.current_catgirl || null;
                } catch (e) {
                    console.error('获取当前猫娘失败:', e);
                }

                let foundCurrentCatgirl = false;
                data.files.forEach((f) => {
                    // 提取猫娘名
                    let match = f.match(/^recent_(.+)\.json$/);
                    let catName = match ? match[1] : f;
                    const li = document.createElement('li');
                    // 按钮样式（使用 DOM API，避免插入未转义内容）
                    const btn = document.createElement('button');
                    btn.className = 'cat-btn';
                    btn.setAttribute('data-filename', f);
                    btn.setAttribute('data-catname', catName);
                    btn.setAttribute('aria-current', 'false');
                    const roleNameViewport = document.createElement('span');
                    roleNameViewport.className = 'memory-role-name-viewport';
                    const roleName = document.createElement('span');
                    roleName.className = 'memory-role-name';
                    roleName.textContent = catName;
                    roleName.title = catName;
                    roleNameViewport.appendChild(roleName);
                    btn.appendChild(roleNameViewport);

                    const syncNameOverflow = () => syncMemoryRoleNameOverflow(btn);
                    btn.addEventListener('pointerenter', syncNameOverflow);
                    btn.addEventListener('focus', syncNameOverflow);
                    btn.addEventListener('click', () => requestMemoryFileSelection(f, li, catName));
                    li.appendChild(btn);
                    ul.appendChild(li);

                    // 如果是当前猫娘，自动选择
                    if (currentCatgirl && catName === currentCatgirl && !foundCurrentCatgirl) {
                        foundCurrentCatgirl = true;
                        // 延迟一下确保DOM已渲染
                        setTimeout(() => {
                            // 如果用户已经手动选中了其他 recent 文件，就不要再用自动选择覆盖它。
                            if (currentMemoryFile) {
                                return;
                            }
                            // 编辑器照常打开当前角色的文件（否则这里会留一个空白
                            // 编辑区），但不夺走洞察面板里用户显式选中的无文件角色：
                            // 那不设置 currentMemoryFile，此前会被这个定时器连同
                            // 已经跑完的分析结果一起清掉，且不需要任何用户操作。
                            requestMemoryFileSelection(f, li, catName, {
                                keepInsightsTarget: true,
                            });
                        }, 100);
                    }
                });
                void cardMetasPromise.then(function (cardMetas) {
                    applyMemoryRoleSources(cardMetas, roleListRequestId);
                });
            } else {
                ul.innerHTML = `<li class="memory-role-note">${window.t ? window.t('memory.noFiles') : '无文件'}</li>`;
            }
        } catch (e) {
            ul.innerHTML = `<li class="memory-role-note is-error">${window.t ? window.t('memory.loadFailed') : '加载失败'}</li>`;
        } finally {
            syncRepetitionInsightsCharacterSelect();
        }
    }

    // 「导入外部记忆」面板：来源格式那个下拉（样式库的工厂建的），选中的是什么问它要
    let externalImportFormat = null;
    // 按钮左边那一行现在写的是不是过程和结果；不是的时候写的是提示（还没选文件、点了以后会先给你看）
    let externalImportStatusKind = '';
    const EXTERNAL_IMPORT_FILE_ICON = [
        'M5 4.5A1.5 1.5 0 0 1 6.5 3H19v15H6.5A1.5 1.5 0 0 0 5 19.5v-15ZM5 19.5A1.5 1.5 0 0 0 6.5 21H19',
        'M12 7.5c.3 1.6 1.2 2.5 2.8 2.8-1.6.3-2.5 1.2-2.8 2.8-.3-1.6-1.2-2.5-2.8-2.8 1.6-.3 2.5-1.2 2.8-2.8Z'
    ];

    function setExternalImportStatus(message, kind) {
        const status = document.getElementById('external-memory-import-status');
        if (!status) return;
        externalImportStatusKind = message ? (kind || 'note') : '';
        status.textContent = message || (externalImportFiles().length
            ? translate('memory.externalImportReadyHint', '先给你看会导入几条，确认了才写进去')
            : translate('memory.externalImportNoSelection', '还没选文件'));
        status.className = 'external-memory-import-status' + (message && kind ? ' is-' + kind : '');
    }

    function externalImportFiles() {
        const input = document.getElementById('external-memory-files');
        return Array.from((input && input.files) || []);
    }

    function formatFileSize(bytes) {
        if (bytes < 1024 * 1024) return Math.max(1, Math.round(bytes / 1024)) + ' KB';
        return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
    }

    // 还没选：选文件的那一块；选好了：换成「选好了 N 个文件」和一份清单（名字太长的移上去滚动着露出后半截）
    function renderExternalImportFiles() {
        const files = externalImportFiles();
        const drop = document.getElementById('external-memory-drop');
        const picked = document.getElementById('external-memory-picked');
        const list = document.getElementById('external-memory-file-list');
        if (!drop || !picked || !list) return;
        drop.hidden = files.length > 0;
        picked.hidden = !files.length;
        setElementText('external-memory-selection', files.length
            ? translate('memory.externalImportPicked', '选好了 {{count}} 个文件', { count: files.length })
            : '');
        list.textContent = '';
        files.forEach(function (file) {
            const row = document.createElement('li');
            const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
            icon.setAttribute('class', 'nk-icon');
            icon.setAttribute('viewBox', '0 0 24 24');
            icon.setAttribute('aria-hidden', 'true');
            EXTERNAL_IMPORT_FILE_ICON.forEach(function (d) {
                const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
                path.setAttribute('d', d);
                icon.appendChild(path);
            });
            const name = document.createElement('span');
            name.className = 'memory-import-file-name';
            name.textContent = file.name;
            const size = document.createElement('span');
            size.className = 'memory-panel-note';
            size.textContent = formatFileSize(file.size);
            row.append(icon, name, size);
            list.appendChild(row);
            if (window.NekoUI && typeof window.NekoUI.attachMarquee === 'function') {
                window.NekoUI.attachMarquee(name, row);
            }
        });
    }

    // 导给谁：她的小圆像。和页头下面那一条问的是同一处，没有图就是一颗星
    let externalImportFaceName = null;
    function renderExternalImportFace() {
        const face = document.getElementById('external-memory-face');
        if (!face || externalImportFaceName === currentCatName) return;
        const name = currentCatName;
        externalImportFaceName = name;
        face.querySelector('img')?.remove();
        if (!name || !window.nekoMemoryHer || typeof window.nekoMemoryHer.image !== 'function') return;
        Promise.resolve(window.nekoMemoryHer.image(name)).then(function (url) {
            if (!url || externalImportFaceName !== name) return;
            const image = document.createElement('img');
            image.alt = '';
            image.draggable = false;
            image.addEventListener('error', function () { image.remove(); });
            image.src = url;
            face.appendChild(image);
        }).catch(function () {
            // 取不到图就留着那颗星
        });
    }

    // 换了语言：下拉框里显示的、按钮和提示里写的都重来一遍。正在说过程和结果的那一句不动
    function renderExternalImportPanel() {
        if (externalImportFormat) externalImportFormat.setValue(externalImportFormat.getValue());
        renderExternalImportFiles();
        updateExternalImportButton();
        if (!externalImportStatusKind) setExternalImportStatus('', '');
    }

    function initExternalImport() {
        const input = document.getElementById('external-memory-files');
        const drop = document.getElementById('external-memory-drop');
        const formatRow = document.getElementById('external-memory-format-row');
        if (formatRow && window.NekoUI && typeof window.NekoUI.createSelect === 'function') {
            externalImportFormat = window.NekoUI.createSelect({
                options: [
                    { value: 'auto', label: '自动识别', labelKey: 'memory.externalImportAuto' },
                    { value: 'openclaw', label: 'OpenClaw' },
                    { value: 'hermes', label: 'Hermes' },
                    { value: 'molili', label: 'Molili' }
                ],
                value: 'auto',
                ariaLabel: '来源格式',
                ariaLabelKey: 'memory.externalImportFormat',
                className: 'memory-import-format-select'
            });
            externalImportFormat.element.id = 'external-memory-format';
            formatRow.appendChild(externalImportFormat.element);
        }
        if (input) {
            ['external-memory-pick-btn', 'external-memory-repick-btn'].forEach(function (id) {
                document.getElementById(id)?.addEventListener('click', function () { input.click(); });
            });
            input.addEventListener('change', function () {
                const adrift = drop && drop.contains(document.activeElement);
                setExternalImportStatus('', '');
                renderExternalImportFiles();
                updateExternalImportButton();
                // 「选择文件」那一块换成了清单：焦点交给接下来要点的那一颗
                if (adrift && externalImportFiles().length) {
                    document.getElementById('external-memory-import-btn')?.focus({ preventScroll: true });
                }
            });
        }
        if (input && drop) {
            // 拖进来的文件和选的一样：交给同一个文件框，后面的检查都一样
            ['dragenter', 'dragover'].forEach(function (type) {
                drop.addEventListener(type, function (event) {
                    event.preventDefault();
                    drop.classList.add('is-over');
                });
            });
            drop.addEventListener('dragleave', function (event) {
                if (!drop.contains(event.relatedTarget)) drop.classList.remove('is-over');
            });
            drop.addEventListener('drop', function (event) {
                event.preventDefault();
                drop.classList.remove('is-over');
                if (window._memoryImportInProgress || !event.dataTransfer || !event.dataTransfer.files.length) return;
                input.files = event.dataTransfer.files;
                input.dispatchEvent(new Event('change', { bubbles: true }));
            });
        }
        document.getElementById('external-memory-import-btn')?.addEventListener('click', importExternalMemory);
        renderExternalImportPanel();
    }

    function updateExternalImportButton() {
        const input = document.getElementById('external-memory-files');
        const button = document.getElementById('external-memory-import-btn');
        const panelTrigger = document.getElementById('memory-import-trigger');
        if (panelTrigger) {
            panelTrigger.disabled = !currentCatName;
        }
        syncVisitMemoryTrigger();
        if (button) {
            // 导入进行中一律保持禁用——否则切角色 / 换文件会重新启用按钮，放行第二
            // 次导入去撞后端正在跑的 fold/CAS（Codex P2）。
            button.disabled = !!window._memoryImportInProgress
                || !(currentCatName && input && input.files && input.files.length);
        }
        const label = button && button.querySelector('span');
        if (label) {
            label.textContent = currentCatName
                ? translate('memory.externalImportAction', '导入到{{name}}', { name: currentCatName })
                : translate('memory.openExternalImport', '导入记忆');
        }
        setElementText(
            'external-memory-target',
            currentCatName
                ? translate('memory.externalImportTarget', '导给{{name}}', { name: currentCatName })
                : translate('memory.externalImportSelectCharacter', '请先选择目标角色')
        );
        renderExternalImportFace();
    }

    function bytesToBase64(buffer) {
        const bytes = new Uint8Array(buffer);
        const chunkSize = 0x8000;
        let binary = '';
        for (let offset = 0; offset < bytes.length; offset += chunkSize) {
            binary += String.fromCharCode.apply(null, bytes.subarray(offset, offset + chunkSize));
        }
        return btoa(binary);
    }

    function getExternalImportRenderLanguage() {
        const language = (window.i18next && window.i18next.language)
            || (window.i18n && window.i18n.language)
            || '';
        return typeof language === 'string' ? language.trim() : '';
    }

    async function buildExternalImportPayload(targetCharacter) {
        const selected = externalImportFiles();
        const formatValue = externalImportFormat ? externalImportFormat.getValue() : 'auto';
        if (!targetCharacter) {
            throw new Error(translate('memory.externalImportSelectCharacter', 'Select a target character first.'));
        }
        if (!selected.length) {
            throw new Error(translate('memory.externalImportNoSelection', 'No files selected.'));
        }
        const zipFiles = selected.filter(file => /\.zip$/i.test(file.name));
        if (zipFiles.length) {
            if (selected.length !== 1) {
                throw new Error(translate('memory.externalImportZipOnly', 'Choose one ZIP archive, or one or more Markdown files.'));
            }
            // 上限与后端 _decode_external_archive 的 archive_cap 对齐：auto/molili
            // 放行到 MAX_ZIP_BYTES（64 MiB，Molili 导出本体就带几 MB 图片附件），
            // 其余格式仍按 Markdown 预算 8 MiB。
            const zipCapBytes = (formatValue === 'molili' || formatValue === 'auto')
                ? 64 * 1024 * 1024 : 8 * 1024 * 1024;
            if (zipFiles[0].size > zipCapBytes) {
                throw new Error(translate('memory.externalImportTooLarge', 'The selected archive is too large.'));
            }
            const payload = {
                character_name: targetCharacter,
                source_format: formatValue,
                archive_b64: bytesToBase64(await zipFiles[0].arrayBuffer())
            };
            return payload;
        }
        const files = [];
        let total = 0;
        for (const file of selected) {
            if (!/\.md$/i.test(file.name)) {
                throw new Error(translate('memory.externalImportUnsupported', 'Only Markdown and ZIP files are supported.'));
            }
            total += file.size;
            if (file.size > 2 * 1024 * 1024 || total > 8 * 1024 * 1024) {
                throw new Error(translate('memory.externalImportTooLarge', 'The selected files are too large.'));
            }
            files.push({
                path: file.webkitRelativePath || file.name,
                content: await file.text()
            });
        }
        const payload = {
            character_name: targetCharacter,
            source_format: formatValue,
            files: files
        };
        return payload;
    }

    function externalImportDayNotes(partial) {
        const notes = [];
        const failedDays = Number(partial && partial.failed_days) || 0;
        const oversizedDays = Number(partial && partial.oversized_days) || 0;
        if (failedDays > 0) {
            notes.push(translate('memory.externalImportFailedDaysNote',
                '{{count}} of those journal days failed extraction and will be retried on the next import.',
                { count: failedDays }));
        }
        if (oversizedDays > 0) {
            notes.push(translate('memory.externalImportOversizedDaysNote',
                '{{count}} more journal days each exceed the single-import limit; split those days first.',
                { count: oversizedDays }));
        }
        return notes.length ? ' ' + notes.join(' ') : '';
    }

    function broadcastExternalMemoryEdited(characterName) {
        if (typeof BroadcastChannel !== 'undefined') {
            let channel = null;
            try {
                channel = new BroadcastChannel('neko_page_channel');
                channel.postMessage({ action: 'memory_edited', catgirl_name: characterName });
                return;
            } catch (error) {
                console.warn('[MemoryBrowser] External-memory refresh broadcast failed:', error);
            } finally {
                if (channel) channel.close();
            }
        }
        if (window.parent && window.parent !== window) {
            window.parent.postMessage({ type: 'memory_edited', catgirl_name: characterName }, PARENT_ORIGIN);
        }
    }

    async function refreshImportedMemoryView(characterName) {
        if (!characterName || characterName !== currentCatName) return;
        await loadMemoryFileList();
        if (characterName !== currentCatName) return;
        const button = Array.from(document.querySelectorAll('#memory-file-list .cat-btn')).find(
            item => item.dataset.catname === characterName
        );
        if (!button) return;
        const listItem = button.closest('li');
        // 等列表的这一会儿打开的输入框也算：先留着，收了手再读
        const writing = Boolean(recentEdit || recentMemoEdit);
        if (writing) recentRefreshDue = true;
        if (memoryHasUnsavedChanges || writing) {
            Array.from(document.getElementById('memory-file-list').children).forEach(function (item) {
                setRoleSelected(item, item === listItem);
            });
            window.dispatchEvent(new CustomEvent('neko:memory-refresh-overview'));
            return;
        }
        await selectMemoryFile(
            button.dataset.filename,
            listItem,
            characterName,
            { allowDuringImport: true }
        );
    }

    async function fetchExternalMemoryWithTimeout(url, options, timeoutMs) {
        const controller = new AbortController();
        const timeoutId = window.setTimeout(() => controller.abort(), timeoutMs);
        try {
            return await fetch(url, { ...options, signal: controller.signal });
        } catch (error) {
            if (error && error.name === 'AbortError') {
                throw new Error(translate('memory.externalImportFailed', 'External-memory import failed.'));
            }
            throw error;
        } finally {
            window.clearTimeout(timeoutId);
        }
    }

    async function importExternalMemory() {
        const button = document.getElementById('external-memory-import-btn');
        if (button) button.disabled = true;
        // 从预览阶段就置 in-flight 标志：updateExternalImportButton 与 beforeunload
        // 都据此拦截，防用户在预览 / 确认期间切角色或换文件重新启用按钮、起第二次
        // 导入（Codex P2）。finally 统一清除。
        window._memoryImportInProgress = true;
        // Nothing else syncs the insights panel at either edge of an import, so
        // its controls kept whatever state the last sync left them in: the lock
        // below never engaged during the import, and a sync that happened to run
        // while the flag was up left them disabled after it finished.
        syncRepetitionInsightsControls();
        // 冻结文件 / 格式选择：payload 在预览前已快照，期间若改选，commit 仍发旧
        // payload，会导入与界面所示不同的 workspace（Codex P2）。finally 复原。
        const freezeChoices = function (frozen) {
            ['external-memory-files', 'external-memory-pick-btn', 'external-memory-repick-btn'].forEach(function (id) {
                const control = document.getElementById(id);
                if (control) control.disabled = frozen;
            });
            if (externalImportFormat) externalImportFormat.setDisabled(frozen);
        };
        freezeChoices(true);
        // 融合期间每秒刷新「已用 Ns」的计时器；try/catch 任一出口都要清（finally 兜底）。
        let etaTimer = null;
        let persistedCharacterName = '';
        try {
            const targetCharacter = currentCatName;
            setExternalImportStatus(translate('memory.externalImportReading', 'Reading external memory...'), 'working');
            const payload = await buildExternalImportPayload(targetCharacter);
            const previewResponse = await fetchExternalMemoryWithTimeout('/api/memory/external_import/preview', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            }, 60000);
            const preview = await previewResponse.json();
            if (!previewResponse.ok || !preview.success) {
                throw new Error(preview.error || translate('memory.externalImportFailed', 'Import failed.'));
            }
            if (preview.character_name !== targetCharacter) {
                throw new Error(translate('memory.externalImportFailed', 'Import failed.'));
            }
            let confirmation = translate(
                'memory.externalImportConfirm',
                'Import {{persona}} persona entries and {{facts}} facts into {{character}}? Suspicious content warnings: {{warnings}}.',
                {
                    persona: preview.counts.persona,
                    facts: preview.counts.facts,
                    character: targetCharacter,
                    warnings: preview.warning_count
                }
            );
            if (preview.counts.daily) {
                // daily 日记在 commit 阶段经 LLM 抽取，最终 fact 数会与 preview 不同。
                confirmation += '\n\n' + translate(
                    'memory.externalImportDailyNote',
                    'Daily journals ({{daily}}) are extracted into facts by an LLM on import; the final fact count may differ from this preview.',
                    { daily: preview.counts.daily }
                );
            }
            if (Array.isArray(preview.warnings) && preview.warnings.length) {
                const warningDetails = preview.warnings.slice(0, 5).map(item => {
                    const patterns = Array.isArray(item.patterns) ? item.patterns.join(', ') : '';
                    return `- ${item.source_file}: ${item.text}${patterns ? ` [${patterns}]` : ''}`;
                }).join('\n');
                confirmation += `\n\n${warningDetails}`;
            }
            const confirmed = await window.showConfirm(
                confirmation,
                translate('memory.externalImportTitle', '导入外部记忆'),
                { okText: translate('memory.externalImportAction', '导入到{{name}}', { name: targetCharacter }) }
            );
            if (!confirmed) {
                setExternalImportStatus(translate('memory.externalImportCancelled', 'Import cancelled.'), '');
                return;
            }
            payload.acknowledge_warnings = true;
            // 预估融合耗时：persona 融合按 entity(neko/master)分组每组一次 LLM 往返，
            // daily 日记每天一次 LLM 抽取；MEMORY.md facts 不调 LLM。
            // ⚠️ 后端两类调用都已并发执行（persona gather、daily 有界并发），但这里
            // 刻意按「全部串行」sum 估算——保守高估是产品决策（宁可提前完成也不要
            // 卡超预估），改并发系数前先确认这一点。固定标注 8 分钟后端上限；
            // 0 次 LLM 调用（纯 MEMORY.md 导入）不显示预估。
            const fusionCalls = Number(preview.persona_fusion_calls) || 0;
            const personaTokens = Number(preview.persona_candidate_tokens) || 0;
            const dailyCalls = Number(preview.daily_extraction_calls) || 0;
            const dailyTokens = Number(preview.daily_candidate_tokens) || 0;
            const llmCalls = fusionCalls + dailyCalls;
            const llmTokens = personaTokens + dailyTokens;
            const etaSeconds = llmCalls > 0
                ? Math.min(470, Math.max(8, Math.round(llmCalls * 10 + llmTokens / 300)))
                : 0;
            const workingStartedAt = Date.now();
            // 状态区追加「勿关闭」提示——现代 Chromium 会忽略 beforeunload 的自定义
            // 文案，真正的中文提示只能落在这里（in-flight 标志已在预览前置好）。
            const renderWorkingStatus = () => {
                const base = translate('memory.externalImportWorking', 'Importing memory...');
                const doNotClose = translate(
                    'memory.externalImportDoNotClose',
                    'Fusing memories — do not close this window or quit the app, or the import will fail.'
                );
                let etaText = '';
                if (etaSeconds > 0) {
                    const elapsed = Math.round((Date.now() - workingStartedAt) / 1000);
                    etaText = ' ' + translate(
                        'memory.externalImportEta',
                        'Estimated ~{{est}}s (up to 8 min) · {{elapsed}}s elapsed.',
                        { est: etaSeconds, elapsed }
                    );
                }
                setExternalImportStatus(base + etaText + ' ' + doNotClose, 'working');
            };
            renderWorkingStatus();
            if (etaSeconds > 0) {
                etaTimer = window.setInterval(renderWorkingStatus, 1000);
            }
            // 前端超时略大于后端 commit 转发窗口（memory_router timeout=480s），
            // 覆盖 persona 融合的整段耗时。
            // The UI locale is only a render fallback. Read it at commit time so a
            // language switch made while reviewing the preview is not stale, and
            // keep it separate from the durable per-character preference.
            const renderLanguage = getExternalImportRenderLanguage();
            if (renderLanguage) {
                payload.render_language = renderLanguage;
            } else {
                delete payload.render_language;
            }
            const commitResponse = await fetchExternalMemoryWithTimeout('/api/memory/external_import/commit', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            }, 540000);
            // 融合网络返回即停表（成功/失败/太大都已无意义再计时）；finally 兜底覆盖
            // commit fetch 抛错（超时/网络）根本没走到这行的情况。
            if (etaTimer) { window.clearInterval(etaTimer); etaTimer = null; }
            const result = await commitResponse.json();
            if (!commitResponse.ok || !result.success) {
                if (result.error_code === 'external_import_partial') {
                    const partial = result.partial_import || {};
                    // persona / facts 任一已落盘 → 即使整体 partial 也要广播
                    // memory_edited，否则主聊天窗口继续用过期记忆上下文（daily
                    // 失败但 MEMORY.md 已写入时尤甚）(Codex P2 / CodeRabbit)。
                    if ((partial.added_persona > 0 || partial.added_facts > 0) && partial.character_name) {
                        persistedCharacterName = partial.character_name;
                        broadcastExternalMemoryEdited(partial.character_name);
                    }
                    // 分段续导：超过单次调用上限的日记天顺延到下次，提示用户再导一次接着导
                    const remainingDays = Number(partial.remaining_days) || 0;
                    // 抽取失败的天 / 单独超上限的天：后端都有计数，一并告诉用户
                    const dayNotes = externalImportDayNotes(partial);
                    if (remainingDays > 0) {
                        throw new Error(translate(
                            'memory.externalImportContinue',
                            'Part of the import is done: {{persona}} persona entries and {{facts}} facts were saved, and {{days}} journal days are left for the next run. Import again to continue; imported content is skipped.',
                            { persona: partial.added_persona || 0, facts: partial.added_facts || 0, days: remainingDays }
                        ) + dayNotes);
                    }
                    throw new Error(translate(
                        'memory.externalImportPartial',
                        'The import stopped after {{persona}} persona entries and {{facts}} facts were saved. Retry to finish; duplicates will be skipped.',
                        { persona: partial.added_persona || 0, facts: partial.added_facts || 0 }
                    ) + dayNotes);
                }
                if (result.error_code === 'external_import_too_large') {
                    // 确定性「太大」失败：重试无益，提示拆分 workspace（Codex P2）。
                    const big = result.partial_import || {};
                    if ((big.added_persona > 0 || big.added_facts > 0) && big.character_name) {
                        persistedCharacterName = big.character_name;
                        broadcastExternalMemoryEdited(big.character_name);
                    }
                    // 与 partial 分支、Molili 向导对称：带上单独超上限的天数说明
                    throw new Error(translate(
                        'memory.externalImportTooLargeToFuse',
                        'This import has too many memories to fuse in one pass. Split the workspace into smaller files and import them separately.'
                    ) + externalImportDayNotes(big));
                }
                throw new Error(result.error || translate('memory.externalImportFailed', 'Import failed.'));
            }
            setExternalImportStatus(
                translate(
                    'memory.externalImportSuccess',
                    'Imported {{persona}} persona entries and {{facts}} facts; skipped {{duplicates}} duplicates.',
                    {
                        persona: result.added_persona,
                        facts: result.added_facts,
                        duplicates: result.skipped_duplicates
                    }
                ),
                result.warning_count ? 'warning' : 'success'
            );
            persistedCharacterName = result.character_name;
            broadcastExternalMemoryEdited(result.character_name);
        } catch (error) {
            setExternalImportStatus(
                String(error && error.message ? error.message : translate('memory.externalImportFailed', 'Import failed.')),
                'error'
            );
        } finally {
            if (etaTimer) { window.clearInterval(etaTimer); etaTimer = null; }
            try {
                if (persistedCharacterName) {
                    await refreshImportedMemoryView(persistedCharacterName);
                }
            } catch (refreshError) {
                console.error('Failed to refresh imported memory view:', refreshError);
            } finally {
                window._memoryImportInProgress = false;
                freezeChoices(false);
                updateExternalImportButton();
                // 导入期间按钮是禁用的，点它的焦点会掉到页面上：面板还开着、人也没走开，就放回按钮上
                const active = document.activeElement;
                if (button && !button.disabled && activeMemoryAuxiliaryPanel === 'import'
                    && (!active || active === document.body)) {
                    button.focus({ preventScroll: true });
                }
                syncRepetitionInsightsControls();
                openStorageLocationFromHash();
            }
        }
    }

    // ── 近期对话：界面 ──
    // 左边是她的备忘录（一张便签），右边是聊天，底下那一条只在有没保存的改动时出现。
    // 改的都是页面里的这一份 chatData，点了「保存」才写盘。
    const RECENT_NARROW_QUERY = '(max-width: 1079px)';
    const RECENT_SVG_NS = 'http://www.w3.org/2000/svg';
    const RECENT_ICONS = {
        pencil: ['M4.5 19.5l.9-4.2L16.2 4.5a1.6 1.6 0 0 1 2.3 0l1 1a1.6 1.6 0 0 1 0 2.3L8.7 18.6l-4.2.9z', 'M14.5 6.2l3.3 3.3'],
        trash: ['M5 7.2h14M9.4 7.2V5.5A1.5 1.5 0 0 1 10.9 4h2.2a1.5 1.5 0 0 1 1.5 1.5v1.7', 'M6.7 7.2l.8 11a1.9 1.9 0 0 0 1.9 1.8h5.2a1.9 1.9 0 0 0 1.9-1.8l.8-11M10.3 11v5.2M13.7 11v5.2'],
        refresh: ['M19.2 12a7.2 7.2 0 1 1-2.1-5.1L19.2 9', 'M19.2 4.6V9h-4.4'],
        theater: ['M4.5 6.2c3 1 6.3 1 9.3 0v5.3a4.65 4.65 0 0 1-9.3 0V6.2Z', 'M7.3 9.3v.1M11 9.3v.1M7.4 12.3c1 .9 2.5.9 3.5 0', 'M16.3 9.3c1.1 0 2.2-.2 3.2-.5v5.3a4.65 4.65 0 0 1-8.3 2.9'],
    };
    // loading、ready、error、limited（存储位置没就绪）、none（还没选是哪一位）
    let recentState = 'loading';
    // 正在重新读文件：读完整份换掉，这一会儿不让改，免得刚改的字被换没
    let recentReloading = false;
    // 正改着一处时主窗口说有新的对话：先记下，等这一处收了手再去读
    let recentRefreshDue = false;
    // 停在最近一句上：新的一份换上来、底下那一条浮出来、窗口变大变小，都还停在最近一句
    let recentStickToEnd = true;
    let recentLastTop = 0;
    let recentEndWatch = null;
    let recentPointerDown = false;
    // 每一条在文件里的原文。「有几处改动」对着它数，改回原样就不算
    let recentBaseline = new Map();
    // 正在存的那一份是什么字（{ selection, texts }），没在存就是 null
    let recentSubmitted = null;
    // 只有明确按过「清空对话」才清理恢复副本。逐句删到空也不算。
    let recentClearSelection = null;
    // 对话已经存空，副本没删完。这里只开放再次清理的入口，不让下一次普通保存替用户决定。
    let recentBackupClearSelection = null;
    let recentBackupClearIdentityToken = null;
    let recentEdit = null;
    let recentMemoEdit = null;
    let recentOlderFolded = false;
    let recentNoteOpen = false;
    const recentFace = { name: '', url: '', loaded: false };

    function recentNode(tag, attrs, children) {
        const node = document.createElement(tag);
        Object.keys(attrs || {}).forEach(function (key) {
            const value = attrs[key];
            if (value === null || value === undefined || value === false) return;
            if (key === 'className') node.className = value;
            else if (key === 'textContent') node.textContent = value;
            else if (key.startsWith('on')) node.addEventListener(key.slice(2).toLowerCase(), value);
            else node.setAttribute(key, value === true ? '' : String(value));
        });
        (children || []).forEach(function (child) { if (child) node.append(child); });
        return node;
    }

    function recentIcon(name) {
        const svg = document.createElementNS(RECENT_SVG_NS, 'svg');
        svg.setAttribute('viewBox', '0 0 24 24');
        svg.setAttribute('class', 'nk-icon nk-icon--sm');
        svg.setAttribute('aria-hidden', 'true');
        RECENT_ICONS[name].forEach(function (d) {
            const path = document.createElementNS(RECENT_SVG_NS, 'path');
            path.setAttribute('d', d);
            svg.appendChild(path);
        });
        return svg;
    }

    // 输入框下面的「改好了」「取消」
    function recentEditButton(kind, label, focusKey, onClick) {
        return recentNode('button', {
            type: 'button',
            className: 'nk-btn nk-btn--' + kind + ' nk-btn--sm',
            'data-recent-focus': focusKey,
            // 按下去时光标还留在输入框里：不然输入框先失焦收起来，这一下就点空了
            onMousedown: function (event) { event.preventDefault(); },
            onClick: onClick,
        }, [recentNode('span', { textContent: label })]);
    }

    function isRecentNarrow() {
        return window.matchMedia(RECENT_NARROW_QUERY).matches;
    }

    function focusRecent(key) {
        const panel = document.getElementById('memory-panel-recent');
        const target = panel && Array.from(panel.querySelectorAll('[data-recent-focus]')).find(function (node) {
            return node.getAttribute('data-recent-focus') === key && !node.disabled;
        });
        if (target) target.focus({ preventScroll: true });
        return target || null;
    }

    // 重画一块：焦点放回同一样东西上（按 data-recent-focus 认），输入框里的光标位置也放回去。
    // 那样东西没了就落在这一块自己身上（它能接焦点的话），不掉回页面顶上。
    function keepRecentFocus(container, paint) {
        const active = document.activeElement;
        const holder = active && container.contains(active) ? active.closest('[data-recent-focus]') : null;
        const caret = holder && holder === active && active.tagName === 'TEXTAREA'
            ? [active.selectionStart, active.selectionEnd]
            : null;
        paint();
        if (!holder) return;
        const again = focusRecent(holder.getAttribute('data-recent-focus'));
        if (again && caret) again.setSelectionRange(caret[0], caret[1]);
        if (!again && container.hasAttribute('tabindex')) container.focus({ preventScroll: true });
    }

    // 光标放在末尾：来改的多半是补一句或换几个字，不是整段重写
    function focusRecentInput(key) {
        const input = focusRecent(key);
        if (!input) return;
        input.setSelectionRange(input.value.length, input.value.length);
        input.parentNode.scrollIntoView({ block: 'nearest' });
    }

    // ── 有几处改动 ──

    function isRecentMemo(msg) {
        return msg.role === 'system' && !msg.theater;
    }

    function recentMemos() {
        return chatData.filter(isRecentMemo);
    }

    // 聊天里的每一条：你说的、她说的、小剧场
    function recentConversation() {
        return chatData.filter(function (msg) { return !isRecentMemo(msg); });
    }

    function isRecentChanged(msg) {
        const text = recentBaseline.get(msg);
        return text !== undefined && msg.text !== text;
    }

    function countMemoChanges(before, after) {
        return Number(trimMemoBody(before.body) !== trimMemoBody(after.body))
            + Number(trimMemoOlder(before.older) !== trimMemoOlder(after.older));
    }

    // 改过的一句、删掉的一句、备忘录的两段，各算一处。
    function countRecentChanges() {
        // 单独清理副本也要点保存，这时对话和备忘录可能一个字都没变。
        const count = countChangesSince(recentBaseline)
            + Number(recentBackupClearSelection === memoryFileRequestId && recentClearSelection === memoryFileRequestId);
        // 正存着的时候又改回了原样：存成以后文件里是交出去的那一份，和它不一样，就还是没保存的改动
        if (count || !recentSubmitted || recentSubmitted.selection !== memoryFileRequestId) return count;
        return countChangesSince(recentSubmitted.texts);
    }

    function countChangesSince(baseline) {
        const current = new Set(chatData);
        let count = 0;
        baseline.forEach(function (text, msg) {
            if (!current.has(msg)) {
                count += 1;
            } else if (msg.text !== text) {
                count += isRecentMemo(msg) ? countMemoChanges(recentMemoParts(text), recentMemoParts(msg.text)) : 1;
            }
        });
        // 原来没有备忘录、这次新写的
        chatData.forEach(function (msg) {
            if (baseline.has(msg)) return;
            count += countMemoChanges({ body: '', older: '' }, recentMemoParts(msg.text));
        });
        return count;
    }

    function noteRecentChange() {
        memoryEditRevision += 1;
        syncRecentDirty();
    }

    function syncRecentDirty() {
        const count = countRecentChanges();
        memoryHasUnsavedChanges = count > 0;
        const bar = document.getElementById('memory-save-bar');
        const save = document.getElementById('save-memory-btn');
        if (bar && save) {
            // 这一条要收走了，焦点还在它的按钮上：交给聊天，不掉到页面上
            if (!count && bar.contains(document.activeElement)) {
                document.getElementById('memory-chat-edit').focus({ preventScroll: true });
            }
            bar.hidden = !count;
            if (count) save.setAttribute('aria-describedby', 'memory-unsaved-status');
            else save.removeAttribute('aria-describedby');
        }
        paintRecentChangeText(count);
        const rows = new Map();
        document.querySelectorAll('#memory-chat-edit .chat-item').forEach(function (row) {
            rows.set(row.getAttribute('data-chat-row-key'), row);
        });
        chatData.forEach(function (msg) {
            const row = rows.get(getMemoryChatRowKey(msg));
            if (row) row.classList.toggle('is-changed', isRecentChanged(msg));
        });
        syncRecentTools();
    }

    function isRecentSaving() {
        return Boolean(memorySaveInFlight) && memorySaveInFlight.selectionId === memoryFileRequestId;
    }

    function paintRecentChangeText(count) {
        const text = document.getElementById('memory-unsaved-count');
        // 收走的那一下还看得见上面的字，不改成「有 0 处」
        if (!text || !count) return;
        text.textContent = isRecentSaving()
            ? translate('memory.recentSaving', '正在保存…')
            : translate('memory.recentChanges', '有 {{count}} 处改动还没保存', { count: count });
    }

    function paintRecentSaving() {
        const bar = document.getElementById('memory-save-bar');
        if (bar) bar.setAttribute('aria-busy', isRecentSaving() ? 'true' : 'false');
        paintRecentChangeText(countRecentChanges());
    }

    // ── 她的备忘录 ──

    // 备忘录在文件里带着一句开头（「先前对话的备忘录: 」），按写它时的语言来：这一页写的、后端收拢对话时写的，各语言都有。
    // 看和改的时候都不带它，保存时换成现在这门语言的。
    const RECENT_MEMO_PREFIXES = [
        '先前对话的备忘录: ',
        'Previous conversation memo: ',
        '前回の会話のメモ: ',
        '先前對話的備忘錄: ',
        '前回の会話メモ: ',
        '이전 대화 메모:',
        'Заметка из предыдущего разговора: ',
        'Nota de conversación anterior:',
        'Memorando de conversa anterior:',
        'Memo from prior conversations: ',
        '以前の会話のメモ: ',
        '이전 대화의 메모: ',
        'Заметки из предыдущих разговоров: ',
        'Notas de conversaciones previas: ',
        'Notas de conversas anteriores: ',
    ];
    // 没有备忘录时文件里写的是「无。」，不是她记下的话
    const RECENT_MEMO_NONE = ['无。', '無。', 'None.', 'なし。', '없음.', 'Нет.', 'нет.', 'Ninguno.', 'ninguna.', 'Nenhum.', 'nenhuma.'];

    function stripMemoPrefix(text) {
        const prefix = RECENT_MEMO_PREFIXES.find(function (known) { return text.startsWith(known); });
        return prefix ? text.slice(prefix.length) : text;
    }

    // 备忘录正文里 LLM 按 SUMMARY_STALE_HINT 约定，用 `---` 单独占行的分隔符
    // 把"较久前"尾段从主体切开。这里识别"`---` 单独成行（前后都换行了）"——
    // 前后空行数量都不强求，吃下 LLM 漏空行 / 多空行 / 多输几个连字符的常见漂移；
    // 切成 body / older 两段后 composeMemo 再统一拼回规范 `\n\n---\n\n`。
    // 整段里出现多次匹配（违反 prompt 约束）只取第一次。
    // 一行一行找，从头到尾只走一遍：每敲一个字都要找一次，写成一条跨行的正则，碰上一大段空行会慢到卡住输入。
    const MEMO_DIVIDER_LINE_RE = /^[ \t]*-{3,}[ \t]*\r?$/;

    function splitMemoOnDivider(text) {
        const src = String(text == null ? '' : text);
        // 第一行前面没有换行、最后一行后面没有换行，都不算分隔线
        let start = src.indexOf('\n') + 1;
        let end = start ? src.indexOf('\n', start) : -1;
        while (end >= 0 && !MEMO_DIVIDER_LINE_RE.test(src.slice(start, end))) {
            start = end + 1;
            end = src.indexOf('\n', start);
        }
        if (end < 0) return { body: src, older: '' };
        // 紧挨着它的空行，前后的都跟它一起拿走
        let before = start;
        while (src[before - 1] === '\n') before -= src[before - 2] === '\r' ? 2 : 1;
        let after = end + 1;
        while (src[after] === '\n' || (src[after] === '\r' && src[after + 1] === '\n')) after += src[after] === '\r' ? 2 : 1;
        return { body: src.slice(0, before), older: src.slice(after) };
    }

    // body 的尾部 / older 的首部都只去掉"整行空白"——也就是 trailing blank
    // lines / leading blank lines——保留段内有意义的前导缩进（用户在 older
    // 那一段里手写嵌套列表 / 代码片段时不被吃）。
    // 从末尾往前走，也只走一遍（理由同上面找分隔线）。
    function trimMemoBody(body) {
        const text = String(body == null ? '' : body);
        let end = text.length;
        while (text[end - 1] === '\n') {
            end -= text[end - 2] === '\r' ? 2 : 1;
            while (text[end - 1] === ' ' || text[end - 1] === '\t') end -= 1;
        }
        return text.slice(0, end);
    }

    function trimMemoOlder(older) {
        return String(older == null ? '' : older).replace(/^(?:[ \t]*\r?\n)+/, '');
    }

    function composeMemo(body, older) {
        // 拼回时用规范 `\n\n---\n\n` 形式，splitter 端会容忍换行漂移。
        const cleanBody = trimMemoBody(body);
        const cleanOlder = trimMemoOlder(older);
        if (!cleanOlder) return cleanBody;
        return cleanBody + '\n\n---\n\n' + cleanOlder;
    }

    function recentMemoParts(text) {
        const parts = splitMemoOnDivider(stripMemoPrefix(String(text || '')));
        if (!parts.older && RECENT_MEMO_NONE.includes(parts.body.trim())) return { body: '', older: '' };
        return parts;
    }

    // 存储时先去掉任何现有的开头，再加上当前语言的
    function updateSystemContent(msg, value) {
        const memoPrefix = window.t ? window.t('memory.previousMemo') : '先前对话的备忘录: ';
        msg.text = memoPrefix + stripMemoPrefix(value);
    }

    // 正在改的那一段，每敲一个字就写进 chatData：关窗口、换角色的提醒随时都算数。
    function writeMemoEdit(edit) {
        if (!edit.msg) {
            // 原来没有备忘录：写了第一个字才真的多出这一条
            if (!edit.parts.body.trim()) return;
            edit.msg = { role: 'system', text: '', theater: false };
            chatData.unshift(edit.msg);
        } else if (edit.before === null && !edit.parts.body.trim()) {
            chatData.splice(chatData.indexOf(edit.msg), 1);
            edit.msg = null;
            return;
        }
        const original = recentBaseline.get(edit.msg);
        if (original !== undefined && !countMemoChanges(recentMemoParts(original), edit.parts)) {
            edit.msg.text = original;
        } else {
            updateSystemContent(edit.msg, composeMemo(edit.parts.body, edit.parts.older));
        }
    }

    function beginMemoEdit(msg, part) {
        if (recentReloading) return;
        finishMemoEdit(true, false);
        recentMemoEdit = {
            msg: msg,
            part: part,
            before: msg ? msg.text : null,
            parts: msg ? recentMemoParts(msg.text) : { body: '', older: '' },
        };
        if (isRecentNarrow()) recentNoteOpen = true;
        renderRecentNote();
        focusRecentInput('memo:input');
    }

    // commit：true 是「改好了」（字已经写进去了），false 是「取消」，回到打开这一格之前的样子。
    function finishMemoEdit(commit, moveFocus) {
        const edit = recentMemoEdit;
        if (!edit) return;
        recentMemoEdit = null;
        if (!commit && edit.msg) {
            if (edit.before === null) chatData.splice(chatData.indexOf(edit.msg), 1);
            else edit.msg.text = edit.before;
            noteRecentChange();
        }
        renderRecentNote();
        if (moveFocus) focusRecent('memo:' + Math.max(0, recentMemos().indexOf(edit.msg)) + ':' + edit.part);
        window.setTimeout(flushRecentRefresh, 0);
    }

    function renderMemoInput(label) {
        const edit = recentMemoEdit;
        const input = recentNode('textarea', {
            className: 'nk-textarea recent-hand recent-note-input memo-textarea'
                + (edit.part === 'older' ? ' memo-textarea--older' : ''),
            rows: '3',
            'aria-label': label,
            'data-recent-focus': 'memo:input',
            onInput: function () {
                edit.parts[edit.part] = input.value;
                writeMemoEdit(edit);
                noteRecentChange();
            },
            onKeydown: function (event) {
                if (event.isComposing) return;
                const done = event.key === 'Enter' && (event.ctrlKey || event.metaKey);
                if (!done && event.key !== 'Escape') return;
                event.preventDefault();
                event.stopPropagation();
                finishMemoEdit(done, true);
            },
        });
        input.value = edit.parts[edit.part];
        return recentNode('div', { className: 'recent-note-edit' }, [
            input,
            recentNode('div', { className: 'recent-edit-acts' }, [
                recentEditButton('tonal', translate('memory.recentEditDone', '改好了'), 'memo:done', function () { finishMemoEdit(true, true); }),
                recentEditButton('ghost', translate('memory.cancel', '取消'), 'memo:cancel', function () { finishMemoEdit(false, true); }),
            ]),
        ]);
    }

    function renderMemoPen(msg, index, part, label) {
        return recentNode('button', {
            type: 'button',
            className: 'recent-note-pen',
            title: label,
            'aria-label': label,
            'data-recent-focus': 'memo:' + index + ':' + part,
            onClick: function () { beginMemoEdit(msg, part); },
        }, [recentIcon('pencil')]);
    }

    function renderMemoText(msg, part, text) {
        return recentNode('p', {
            className: 'recent-note-text nk-voice' + (part === 'older' ? ' is-older' : ''),
            textContent: text,
            onClick: function () {
                // 拖选了一段字是要复制，不是要改
                const selection = window.getSelection();
                if (selection && !selection.isCollapsed) return;
                beginMemoEdit(msg, part);
            },
        });
    }

    // 一条备忘录：主要的一段，下面是更早的一段（能收起来）。平时是读的样子，点铅笔或者点正文原地变成输入框。
    function renderMemoSection(msg, index) {
        const editing = recentMemoEdit && (recentMemoEdit.msg === msg || !msg) ? recentMemoEdit : null;
        const parts = editing ? editing.parts : msg ? recentMemoParts(msg.text) : { body: '', older: '' };
        const title = translate('memory.recentMemoTitle', '先前的备忘录');
        const editLabel = translate('memory.recentEditMemo', '修改备忘录');
        const editingBody = Boolean(editing) && editing.part === 'body';
        const editingOlder = Boolean(editing) && editing.part === 'older';
        const section = [
            recentNode('header', { className: 'recent-note-head' }, [
                recentNode('h3', { id: index ? null : 'memory-recent-note-title', className: 'recent-note-title', textContent: title }),
                editingBody ? null : renderMemoPen(msg, index, 'body', editLabel),
            ]),
        ];
        if (editingBody) {
            section.push(renderMemoInput(title));
        } else if (parts.body.trim()) {
            section.push(renderMemoText(msg, 'body', parts.body));
        } else {
            section.push(recentNode('p', {
                className: 'recent-note-text is-empty nk-voice',
                textContent: translate('memory.recentMemoEmpty', '还没有要记的，等我们多聊几句'),
            }));
        }
        if (!editingOlder && !parts.older.trim()) return section;
        const olderLabel = translate('memory.olderSection', '较久前');
        const open = editingOlder || !recentOlderFolded;
        section.push(recentNode('div', { className: 'recent-note-older' }, [
            recentNode('button', {
                type: 'button',
                className: 'recent-note-fold',
                'aria-expanded': open ? 'true' : 'false',
                'data-recent-focus': 'memo:' + index + ':fold',
                onClick: function () {
                    if (editingOlder) return;
                    recentOlderFolded = !recentOlderFolded;
                    renderRecentNote();
                },
            }, [
                recentNode('span', { className: 'memo-older-label', textContent: olderLabel }),
                recentNode('i', { className: 'recent-caret', 'aria-hidden': 'true' }),
            ]),
            open && !editingOlder ? renderMemoPen(msg, index, 'older', editLabel + ' · ' + olderLabel) : null,
        ]));
        if (editingOlder) section.push(renderMemoInput(olderLabel));
        else if (open) section.push(renderMemoText(msg, 'older', parts.older));
        return section;
    }

    // 便签在宽窗口里一直摊开；窗口窄时折成一行，点了整张从这一行下面落下来，盖在对话上面。
    function renderRecentNote() {
        const host = document.getElementById('memory-recent-note');
        if (!host) return;
        const memos = recentMemos();
        const empty = translate('memory.recentMemoEmpty', '还没有要记的，等我们多聊几句');
        const sheet = recentNode('div', { className: 'recent-note-sheet' });
        (memos.length ? memos : [null]).forEach(function (msg, index) {
            sheet.append(...renderMemoSection(msg, index));
        });
        const strip = recentNode('button', {
            type: 'button',
            className: 'recent-note-strip',
            'aria-expanded': recentNoteOpen ? 'true' : 'false',
            'data-recent-focus': 'memo:strip',
            onClick: function () { setRecentNoteOpen(!recentNoteOpen); },
        }, [
            recentNode('i', { className: 'recent-note-mini', 'aria-hidden': 'true' }),
            recentNode('span', { className: 'recent-note-strip-name', textContent: translate('memory.recentMemoTitle', '先前的备忘录') }),
            recentNode('span', {
                className: 'recent-note-strip-text nk-voice',
                textContent: (memos.length && recentMemoParts(memos[0].text).body.trim()) || empty,
            }),
            recentNode('i', { className: 'recent-caret', 'aria-hidden': 'true' }),
        ]);
        const before = host.querySelector('.recent-note-sheet');
        const top = before ? before.scrollTop : 0;
        keepRecentFocus(host, function () { host.replaceChildren(strip, sheet); });
        sheet.scrollTop = top;
        host.classList.toggle('is-open', recentNoteOpen);
    }

    function setRecentNoteOpen(open) {
        if (recentNoteOpen === open) return;
        recentNoteOpen = open;
        // 收起来时正改着的那一段算改好了（字本来就写进去了）
        if (!open && recentMemoEdit) finishMemoEdit(true, false);
        else renderRecentNote();
    }

    // ── 聊天 ──

    // 哪一条前面要放日子、谁说的第几句、是不是接着上一句。
    function layoutRecentLines() {
        const entries = recentConversation().map(function (msg) {
            return { msg: msg, parts: recentLineParts(msg), day: null, follow: false, position: 0 };
        });
        let day = '';
        let waiting = null;
        entries.forEach(function (entry) {
            if (entry.msg.theater) return;
            const date = entry.parts.date;
            if (!date) {
                // 用户说的话没有时间。紧接着她就回了的，和她回的那一句是同一天：日子放到它前面去，
                // 不然每天先开口的那一句都会落在前一天底下
                if (entry.msg.role !== 'human') waiting = null;
                else if (!waiting) waiting = entry;
                return;
            }
            if (date.toDateString() !== day) {
                day = date.toDateString();
                (waiting || entry).day = date;
            }
            waiting = null;
        });
        let position = 0;
        entries.forEach(function (entry, index) {
            if (entry.msg.theater) return;
            position += 1;
            entry.position = position;
            const previous = index > 0 ? entries[index - 1].msg : null;
            entry.follow = Boolean(previous) && !entry.day && !previous.theater && previous.role === entry.msg.role;
        });
        return entries;
    }

    function recentSpeakerName(msg) {
        const name = msg.role === 'ai'
            ? currentCatName || 'AI'
            : window.t ? window.t('memory.me') : '我：';
        return String(name).trim().replace(/[：:]\s*$/, '');
    }

    function renderRecentFace(large) {
        const node = recentNode('span', { className: 'recent-face' + (large ? ' is-large' : ''), 'aria-hidden': 'true' }, [
            recentNode('i', { className: 'nk-star' }),
        ]);
        showRecentFace(node);
        return node;
    }

    function showRecentFace(node) {
        if (!recentFace.url || recentFace.name !== currentCatName || node.querySelector('img')) return;
        const img = recentNode('img', { alt: '', draggable: 'false' });
        // 已经加载过一次的图直接露出来，重画时不闪一下星
        if (recentFace.loaded) node.classList.add('has-image');
        img.addEventListener('load', function () {
            if (img.getAttribute('src') === recentFace.url) recentFace.loaded = true;
            node.classList.add('has-image');
        });
        img.src = recentFace.url;
        node.append(img);
    }

    // 她的小圆像：和页头下面那一条的是同一张图。没有图是一颗星。
    function loadRecentFace(name) {
        if (!name || recentFace.name === name) return;
        recentFace.name = name;
        recentFace.url = '';
        recentFace.loaded = false;
        Promise.resolve(window.nekoMemoryHer.image(name)).then(function (url) {
            if (recentFace.name !== name || !url) return;
            recentFace.url = String(url);
            document.querySelectorAll('#memory-panel-recent .recent-face').forEach(showRecentFace);
        }).catch(function () {
            // 名单没取到就留着那颗星，下一次换到这一位时再问
            if (recentFace.name === name) recentFace.name = '';
        });
    }

    // 剧场胶囊只读：不可编辑、不可删除，清空对话时也保留。
    function renderRecentTheater(entry, key) {
        return recentNode('article', {
            className: 'chat-item recent-theater',
            'data-role': 'theater',
            'data-chat-row-key': key,
        }, [
            recentNode('p', { className: 'recent-theater-cap' }, [
                recentIcon('theater'),
                recentNode('span', { textContent: window.t ? window.t('theater.title', '小剧场') : '小剧场' }),
                entry.msg.title ? recentNode('b', { textContent: '《' + entry.msg.title + '》' }) : null,
                recentNode('em', { textContent: translate('memory.recentReadOnly', '只能看') }),
            ]),
            recentNode('p', { className: 'chat-bubble recent-theater-text', textContent: entry.msg.text }),
        ]);
    }

    function renderRecentAct(key, name, icon, title, label, onClick) {
        return recentNode('button', {
            type: 'button',
            className: 'nk-iconbtn nk-iconbtn--sm recent-act ' + name,
            title: title,
            'aria-label': label,
            'data-recent-focus': 'line:' + key + ':' + name,
            onClick: onClick,
        }, [recentIcon(icon)]);
    }

    function renderRecentRow(entry) {
        const msg = entry.msg;
        const key = getMemoryChatRowKey(msg);
        if (msg.theater) return renderRecentTheater(entry, key);
        const hers = msg.role === 'ai';
        const editing = Boolean(recentEdit) && recentEdit.msg === msg;
        const speaker = recentSpeakerName(msg);
        const row = recentNode('article', {
            className: 'chat-item ' + (hers ? 'is-her' : 'is-you')
                + (entry.follow ? ' is-follow' : '')
                + (editing ? ' is-editing' : '')
                + (isRecentChanged(msg) ? ' is-changed' : ''),
            'data-role': msg.role,
            'data-chat-row-key': key,
        }, [
            !hers ? null : entry.follow
                ? recentNode('span', { className: 'recent-face-gap', 'aria-hidden': 'true' })
                : renderRecentFace(),
            // 谁说的，看左右和小圆像就知道；这几个字只给读屏
            entry.follow ? null : recentNode('span', { className: 'chat-speaker', textContent: speaker }),
        ]);
        if (editing) {
            row.append(renderRecentInput(entry, key));
            return row;
        }
        const aria = { speaker: speaker, position: entry.position };
        row.append(
            recentNode('p', {
                className: 'chat-bubble' + (hers ? ' nk-voice' : ''),
                textContent: entry.parts.body,
                tabindex: '0',
                title: translate('memory.doubleClickToEditBubble', '双击可编辑本条内容'),
                'data-recent-focus': 'line:' + key + ':text',
                onDblclick: function () { beginLineEdit(msg); },
                onKeydown: function (event) {
                    if (event.key !== 'Enter' && event.key !== 'F2') return;
                    event.preventDefault();
                    beginLineEdit(msg);
                },
            }),
            recentNode('span', { className: 'recent-meta' }, [
                recentNode('span', { className: 'recent-changed', textContent: translate('memory.recentChanged', '改过') }),
                entry.parts.clock ? recentNode('time', { className: 'chat-time', textContent: entry.parts.clock }) : null,
            ]),
            // 平时看不见，指到这一句、键盘走到这一句才露出来（样式表管）
            recentNode('span', { className: 'recent-acts' }, [
                renderRecentAct(key, 'edit-btn', 'pencil', translate('memory.recentEditLine', '修改'),
                    translate('memory.recentEditLineAria', '修改 {{speaker}} 的第 {{position}} 条', aria),
                    function () { beginLineEdit(msg); }),
                renderRecentAct(key, 'delete-btn', 'trash', translate('common.delete', '删除'),
                    translate('memory.deleteEntryAria', '删除 {{speaker}} 的第 {{position}} 条记忆', aria),
                    function () { deleteRecentLine(msg); }),
            ])
        );
        return row;
    }

    function renderRecentInput(entry, key) {
        const edit = recentEdit;
        const input = recentNode('textarea', {
            className: 'nk-textarea chat-bubble-inline-input' + (entry.msg.role === 'ai' ? ' recent-hand' : ''),
            rows: '2',
            'aria-label': translate('memory.recentEditLine', '修改'),
            'data-recent-focus': 'line:' + key + ':input',
            onInput: function () {
                edit.value = input.value;
                writeLineEdit(edit);
                noteRecentChange();
            },
            onKeydown: function (event) {
                if (event.isComposing) return;
                const done = event.key === 'Enter' && (event.ctrlKey || event.metaKey);
                if (!done && event.key !== 'Escape') return;
                event.preventDefault();
                event.stopPropagation();
                finishLineEdit(done, true);
            },
        });
        input.value = edit.value;
        const box = recentNode('div', {
            className: 'recent-edit',
            onFocusout: function (event) {
                if (recentEdit !== edit || box.contains(event.relatedTarget)) return;
                // 切到别的窗口去看一眼：光标还算在这一格里，回来接着改
                if (box.contains(document.activeElement)) return;
                const settle = function () {
                    if (recentEdit === edit) finishLineEdit(true, false);
                };
                // 点了别处才失焦的：等这一下点完再收起输入框，不然下面的东西挪了位置，这一下就点空了
                if (recentPointerDown) window.addEventListener('pointerup', function () { window.setTimeout(settle, 0); }, { once: true });
                else settle();
            },
        }, [
            input,
            recentNode('div', { className: 'recent-edit-acts' }, [
                recentEditButton('tonal', translate('memory.recentEditDone', '改好了'), 'line:' + key + ':done', function () { finishLineEdit(true, true); }),
                recentEditButton('ghost', translate('memory.cancel', '取消'), 'line:' + key + ':cancel', function () { finishLineEdit(false, true); }),
            ]),
        ]);
        return box;
    }

    function findRecentRow(msg) {
        const key = getMemoryChatRowKey(msg);
        return Array.from(document.querySelectorAll('#memory-chat-edit .chat-item')).find(function (row) {
            return row.getAttribute('data-chat-row-key') === key;
        }) || null;
    }

    // 只换这一句，别的不动
    function repaintRecentRow(msg) {
        const row = findRecentRow(msg);
        const entry = row && layoutRecentLines().find(function (item) { return item.msg === msg; });
        if (entry) keepRecentFocus(document.getElementById('memory-chat-edit'), function () { row.replaceWith(renderRecentRow(entry)); });
    }

    function beginLineEdit(msg) {
        if (recentReloading || chatData.indexOf(msg) < 0) return;
        if (recentEdit && recentEdit.msg === msg) return;
        finishLineEdit(true, false);
        recentEdit = { msg: msg, before: msg.text, value: recentLineParts(msg).body };
        repaintRecentRow(msg);
        focusRecentInput('line:' + getMemoryChatRowKey(msg) + ':input');
    }

    // 和备忘录一样，敲一个字就写进 chatData。改成空的、和原来一样的，都算没改。
    function writeLineEdit(edit) {
        const role = edit.msg.role;
        const next = edit.value.trim();
        const before = recentLineParts({ role: role, text: edit.before });
        const original = recentBaseline.get(edit.msg);
        if (!next || next === before.body.trim()) {
            edit.msg.text = edit.before;
        } else if (original !== undefined && next === recentLineParts({ role: role, text: original }).body.trim()) {
            edit.msg.text = original;
        } else {
            // 她的话：开头那段时间原样接回去
            edit.msg.text = role === 'ai' ? before.prefix + ' ' + next : next;
        }
    }

    function finishLineEdit(commit, moveFocus) {
        const edit = recentEdit;
        if (!edit) return;
        recentEdit = null;
        if (!commit && edit.msg.text !== edit.before) {
            edit.msg.text = edit.before;
            noteRecentChange();
        }
        repaintRecentRow(edit.msg);
        if (moveFocus) focusRecent('line:' + getMemoryChatRowKey(edit.msg) + ':text');
        window.setTimeout(flushRecentRefresh, 0);
    }

    // 正改着的都收起来，字留着：保存之前、重新读之前
    function commitRecentEdits() {
        finishLineEdit(true, false);
        finishMemoEdit(true, false);
    }

    function deleteRecentLine(msg) {
        if (recentReloading || memoryRowExitInProgress) return;
        const row = findRecentRow(msg);
        if (!row || chatData.indexOf(msg) < 0) return;
        finishLineEdit(true, false);
        const lines = recentConversation().filter(function (item) { return !item.theater; });
        const at = lines.indexOf(msg);
        const next = lines[at + 1] || lines[at - 1];
        const hadFocus = row.contains(document.activeElement);
        chatData.splice(chatData.indexOf(msg), 1);
        noteRecentChange();
        exitChatItems([row], function () {
            renderChatEdit();
            // 按钮跟着这一句没了：焦点交给顶上来的那一句，再没有就交给聊天这一块
            if (!hadFocus) return;
            if (next) focusRecent('line:' + getMemoryChatRowKey(next) + ':text');
            else document.getElementById('memory-chat-edit').focus({ preventScroll: true });
        });
    }

    function clearRecentLines() {
        if (recentReloading || memoryRowExitInProgress) return;
        commitRecentEdits();
        if (recentBackupClearSelection === memoryFileRequestId && !recentConversation().some(msg => !msg.theater)) {
            if (recentClearSelection === memoryFileRequestId) return;
            recentClearSelection = memoryFileRequestId;
            noteRecentChange();
            showSaveStatus(translate('memory.recentClearBackupsHint', '点「保存」后，清理该角色当前的所有对话恢复副本。'), 'info');
            return;
        }
        const sayCleared = function () {
            showSaveStatus(translate('memory.clearedChatKeptMemo', '已清空对话记录，备忘录已保留'), 'info', 3200);
        };
        const rows = Array.from(
            document.querySelectorAll('#memory-chat-edit .chat-item[data-role="human"], #memory-chat-edit .chat-item[data-role="ai"]')
        );
        if (!rows.length) {
            sayCleared();
            return;
        }
        // 只清空对话轮次（用户 / AI）；备忘录和小剧场一律保留
        chatData = chatData.filter(function (msg) { return msg.theater || isRecentMemo(msg); });
        recentClearSelection = memoryFileRequestId;
        noteRecentChange();
        const saveRequestId = memorySaveRequestId;
        exitChatItems(rows, function () {
            renderChatEdit();
            // 动画过程中就按了保存时，不盖掉保存结果。
            if (saveRequestId === memorySaveRequestId) sayCleared();
        }, { batch: true });
    }

    // ── 舞台的几种样子 ──

    function renderRecentStageNote(kind, message, action) {
        return recentNode('div', {
            className: 'memory-stage-note is-' + kind + (kind === 'limited' ? ' memory-limited-state' : ''),
            role: kind === 'error' ? 'alert' : 'status',
        }, [
            kind !== 'loading' ? null : recentNode('span', { className: 'memory-stage-note-stars', 'aria-hidden': 'true' }, [
                recentNode('i', { className: 'nk-star' }),
                recentNode('i', { className: 'nk-star' }),
                recentNode('i', { className: 'nk-star' }),
            ]),
            recentNode('p', { className: 'memory-stage-note-text', textContent: message }),
            action || null,
        ]);
    }

    function renderRecentStageButton(label, onClick, icon) {
        return recentNode('button', {
            type: 'button',
            className: 'nk-btn nk-btn--secondary',
            'data-recent-focus': 'stage:action',
            onClick: onClick,
        }, [icon ? recentIcon(icon) : null, recentNode('span', { textContent: label })]);
    }

    function renderRecentEmpty() {
        const removed = Array.from(recentBaseline.keys()).some(function (msg) { return !isRecentMemo(msg); });
        if (removed) {
            return recentNode('div', { className: 'recent-empty' }, [
                recentNode('h2', { className: 'recent-empty-title', textContent: translate('memory.recentClearedTitle', '对话都清掉了') }),
                recentNode('p', { className: 'recent-empty-hint', textContent: translate('memory.recentClearedHint', '还没保存，点「放弃」就都回来') }),
            ]);
        }
        return recentNode('div', { className: 'recent-empty' }, [
            recentNode('h2', { className: 'recent-empty-title', textContent: translate('memory.recentEmptyTitle', '最近还没有聊过') }),
            recentNode('div', { className: 'recent-empty-say' }, [
                renderRecentFace(true),
                recentNode('p', { className: 'nk-bubble', textContent: translate('memory.recentEmptySay', '要是刚刚才聊完，等我一小会儿就记好了') }),
            ]),
            renderRecentStageButton(translate('memory.recentLookAgain', '再看一次'), requestRecentRefresh, 'refresh'),
        ]);
    }

    function renderRecentStage() {
        if (recentState === 'error') {
            return renderRecentStageNote('error', translate('memory.recentLoadError', '近期对话没读出来'),
                renderRecentStageButton(translate('memory.retry', '重试'), function () { reloadRecentFile(true); }));
        }
        if (recentState === 'limited') {
            return renderRecentStageNote('limited', translate(
                'memory.storageMemoryLimitedState',
                '当前存储位置还未就绪。请先完成存储位置选择、恢复或等待迁移完成，然后再查看记忆。'
            ), renderRecentStageButton(translate('memory.memorySettings', '记忆设置'), function (event) {
                openMemoryAuxiliaryPanel('settings', event.currentTarget);
            }));
        }
        if (recentState === 'none') {
            return renderRecentStageNote('none', translate('memory.recentPickCharacter', '点左上角的名字，选一位来看'));
        }
        return renderRecentStageNote('loading', translate('memory.loading', '加载中...'));
    }

    function renderChatEdit() {
        const host = document.getElementById('memory-chat-edit');
        if (!host) return;
        const top = host.scrollTop;
        let content;
        if (recentState !== 'ready') {
            content = renderRecentStage();
        } else {
            const entries = layoutRecentLines();
            content = entries.length ? recentNode('div', { className: 'recent-chat' }) : renderRecentEmpty();
            entries.forEach(function (entry) {
                if (entry.day) {
                    content.append(recentNode('h3', {
                        className: 'recent-day',
                        'data-chat-row-key': 'day-' + entry.day.toDateString(),
                    }, [recentNode('span', { textContent: memoryDayLabel(entry.day) })]));
                }
                content.append(renderRecentRow(entry));
            });
        }
        keepRecentFocus(host, function () { host.replaceChildren(content); });
        if (recentStickToEnd) scrollRecentToEnd();
        else host.scrollTop = top;
        syncRecentTools();
        syncMemoryChatScrollMask();
        if (recentEndWatch) {
            recentEndWatch.disconnect();
            recentEndWatch.observe(host);
            recentEndWatch.observe(content);
        }
    }

    function setRecentState(state) {
        recentState = state;
        const shell = document.getElementById('memory-recent-shell');
        if (shell) shell.setAttribute('data-recent-state', state);
        if (state === 'ready') renderRecentNote();
        renderChatEdit();
    }

    // 左栏底下那两样是管对话的：前面写明是对话、有几句，「清空」就不会看成是清备忘录。
    function syncRecentTools() {
        const tools = document.getElementById('memory-recent-tools');
        const label = document.getElementById('memory-recent-count');
        if (!tools || !label) return;
        const count = recentConversation().filter(function (msg) { return !msg.theater; }).length;
        label.textContent = translate('memory.recentLineCount', '对话 {{count}} 句', { count: count });
        tools.hidden = recentState !== 'ready';
        const clear = document.getElementById('clear-memory-btn');
        const backups = !count && recentBackupClearSelection === memoryFileRequestId;
        const titleKey = backups ? 'memory.recentClearBackupsHint' : 'memory.recentClearHint';
        if (clear.dataset.i18nTitle !== titleKey) {
            const text = clear.querySelector('span');
            text.dataset.i18n = backups ? 'memory.recentClearBackups' : 'memory.recentClear';
            text.textContent = translate(text.dataset.i18n, backups ? '清理恢复副本' : '清空对话');
            clear.dataset.i18nTitle = titleKey;
            clear.title = translate(titleKey, backups ? '点「保存」后，清理该角色当前的所有对话恢复副本。' : '只清对话，备忘录和小剧场会留着');
        }
        // 一句都没有了就没得清。刚点完它焦点还在上面：交给聊天，不掉到页面上
        const disabled = !count && (!backups || recentClearSelection === memoryFileRequestId);
        if (disabled && document.activeElement === clear) {
            document.getElementById('memory-chat-edit').focus({ preventScroll: true });
        }
        clear.disabled = disabled;
        // 一句都没得清、也没有等着保存的：「清空」收起来，「再看一次」一直在（只剩小剧场的时候，舞台上没有别的地方能重新读）
        clear.hidden = !count && !backups && !memoryHasUnsavedChanges;
    }

    // ── 滚动 ──

    function isRecentAtEnd(host) {
        return host.scrollTop + host.clientHeight >= host.scrollHeight - 2;
    }

    function scrollRecentToEnd() {
        const host = document.getElementById('memory-chat-edit');
        if (host) host.scrollTop = host.scrollHeight;
    }

    // 滚到底时撤掉底部渐隐，否则最后一条气泡会一直半透明，看起来像没渲染完。
    function syncMemoryChatScrollMask() {
        const editor = document.getElementById('memory-chat-edit');
        if (!editor) return;
        const scrollable = editor.scrollHeight - editor.clientHeight > 1;
        editor.classList.toggle('is-not-scrollable', !scrollable);
        editor.classList.toggle('is-scrolled-to-end', scrollable && isRecentAtEnd(editor));
    }

    // 往上滚了才算离开最近一句。底下那一条浮出来时这一块变矮，滚动位置没动、却也不在底了：那不是人滚的
    function onRecentScroll() {
        const host = document.getElementById('memory-chat-edit');
        if (host.clientHeight) {
            if (isRecentAtEnd(host)) recentStickToEnd = true;
            else if (host.scrollTop < recentLastTop - 1) recentStickToEnd = false;
            recentLastTop = host.scrollTop;
        }
        syncMemoryChatScrollMask();
    }

    // 换上新读到的一份，眼前的那一句不挪地方。最上面的旧对话可能被收进备忘录、少掉几句，
    // 所以认着眼前第一句的内容，不认滚了多少。
    function keepRecentPlace(paint) {
        const host = document.getElementById('memory-chat-edit');
        if (!host || recentStickToEnd) {
            paint();
            return;
        }
        const rowsOf = function () { return Array.from(host.querySelectorAll('.chat-item')); };
        const textOf = function (row) {
            const bubble = row.querySelector('.chat-bubble');
            return row.getAttribute('data-role') + ':' + (bubble ? bubble.textContent : '');
        };
        const edge = host.getBoundingClientRect().top;
        const first = rowsOf().find(function (row) { return row.getBoundingClientRect().bottom > edge + 24; });
        const mark = first ? { text: textOf(first), top: first.getBoundingClientRect().top } : null;
        paint();
        const again = mark && rowsOf().reverse().find(function (row) { return textOf(row) === mark.text; });
        if (again) host.scrollTop += again.getBoundingClientRect().top - mark.top;
    }

    // ── 读文件 ──

    // 内容坏了（不是 JSON、不是一个列表）就抛出去，按没读出来算：说成「没有对话」的话，屏上好好的一份会被换成空的
    function parseRecentFile(content) {
        const items = content ? JSON.parse(content) : [];
        if (!Array.isArray(items)) throw new Error('recent_file_not_a_list');
        const toChatItem = function (item) {
            if (!item || typeof item !== 'object') return null;
            if (item.type === 'system' || item.type === 'ai' || item.type === 'human') {
                return { role: item.type, text: extractDataContent(item.data) };
            }
            const role = { system: 'system', user: 'human', assistant: 'ai' }[item.role];
            return role ? { role: role, text: extractDataContent({ content: item.content }) } : null;
        };
        return items.map(function (item, index) {
            const chatItem = toChatItem(item);
            if (!chatItem) return null;
            // source_index 指向本次快照里的原始条目，服务端据此原样保留剧场胶囊。
            chatItem.source_index = index;
            chatItem.theater = isTheaterMemoryItem(item);
            // 下面两样只拿来看，保存时不带
            if (chatItem.theater) {
                chatItem.title = String(recentItemMetadata(item).story_title || '').trim();
            } else if (chatItem.role !== 'system') {
                const at = readRecentMemoryTime(item);
                if (at !== null) chatItem.at = at;
            }
            return chatItem;
        }).filter(Boolean);
    }

    // 同名文件可能已换了身份。只有仍是原来那份，才把待清理提示交给新选择。
    // 有了新对话时照常按句计数，逐句删空也不算请求清理副本。
    function bindRecentBackupClear(rows) {
        if (recentBackupClearIdentityToken !== currentMemoryIdentityToken) recentBackupClearIdentityToken = null;
        recentBackupClearSelection = recentBackupClearIdentityToken && !rows.some(msg => !isRecentMemo(msg) && !msg.theater)
            ? memoryFileRequestId : null;
    }

    // 读这一位的近期对话文件。keep：新的一份到之前，屏上的照旧摆着；dropChanges：屏上的改动用户说了不要，
    // 这时读不出来就不能再把它们摆回去。
    async function loadRecentFile(filename, requestId, options) {
        const keep = Boolean(options && options.keep);
        const dropChanges = Boolean(options && options.dropChanges);
        recentReloading = true;
        if (!keep) setRecentState('loading');
        let rows = null;
        let data = null;
        try {
            const resp = await fetch('/api/memory/recent_file?filename=' + encodeURIComponent(filename));
            data = await resp.json();
            if (!resp.ok) throw new Error('recent_file_http_' + resp.status);
            rows = parseRecentFile(data.content);
        } catch (_error) {
            rows = null;
        }
        if (requestId !== memoryFileRequestId) return;
        recentReloading = false;
        if (!rows && keep && !dropChanges) {
            bindRecentBackupClear(chatData);
            showSaveStatus(translate('memory.recentLoadError', '近期对话没读出来'), 'error', 5000);
            return;
        }
        currentMemoryFingerprint = rows && typeof data.fingerprint === 'string' ? data.fingerprint : null;
        currentMemoryIdentityToken = rows && typeof data.identity_token === 'string' ? data.identity_token : null;
        keepRecentPlace(function () {
            chatData = rows || [];
            if (rows) bindRecentBackupClear(rows);
            recentBaseline = new Map(chatData.map(function (msg) { return [msg, msg.text]; }));
            setRecentState(rows ? 'ready' : 'error');
        });
        // 读成了：上一次「没读出来」「没保存成」的那一句不再作数
        if (rows && document.getElementById('save-status').classList.contains('is-error')) dismissSaveStatus(true);
        syncRecentDirty();
    }

    function dropRecentEdits(sameFile) {
        recentEdit = null;
        recentMemoEdit = null;
        recentClearSelection = null;
        recentBackupClearSelection = null;
        if (!sameFile) recentBackupClearIdentityToken = null;
        recentRefreshDue = false;
    }

    // 只重读对话这一份，别的页签不跟着动
    function reloadRecentFile(dropChanges) {
        if (!currentMemoryFile) return Promise.resolve();
        const requestId = ++memoryFileRequestId;
        dropRecentEdits(true);
        return loadRecentFile(currentMemoryFile, requestId, {
            keep: recentState === 'ready',
            dropChanges: dropChanges,
        });
    }

    function flushRecentRefresh() {
        if (!recentRefreshDue || recentEdit || recentMemoEdit) return;
        recentRefreshDue = false;
        if (memoryHasUnsavedChanges || memorySaveInFlight || memoryRowExitInProgress || window._memoryImportInProgress) return;
        refreshImportedMemoryView(currentCatName).catch(function () {});
    }

    // 「刷新」「再看一次」。有没保存的改动就先问，和换角色、关窗口是同一个问法
    function requestRecentRefresh() {
        if (recentReloading || isRecentSaving() || memoryUnsavedSwitchBusy || window._memoryImportInProgress) return;
        commitRecentEdits();
        if (memoryHasUnsavedChanges) {
            openMemoryUnsavedRefreshDialog();
            return;
        }
        document.getElementById('memory-recent-refresh').classList.add('is-turning');
        reloadRecentFile(false);
    }

    async function discardRecentChanges() {
        if (!memoryHasUnsavedChanges || isRecentSaving() || recentReloading) return;
        const selection = memoryFileRequestId;
        const confirmed = await window.showConfirm(
            translate('memory.recentDiscardMessage', '{{count}} 处改动都不要了，回到上次保存时的样子。', { count: countRecentChanges() }),
            translate('memory.recentDiscardTitle', '放弃这些改动？'),
            {
                danger: true,
                okText: translate('memory.discardAndSwitch', '放弃修改'),
                cancelText: translate('memory.recentKeepEditing', '接着改'),
            }
        );
        if (!confirmed || selection !== memoryFileRequestId || isRecentSaving()) return;
        dismissSaveStatus(true);
        await reloadRecentFile(true);
    }

    function initRecentPanel() {
        const host = document.getElementById('memory-chat-edit');
        const note = document.getElementById('memory-recent-note');
        const refresh = document.getElementById('memory-recent-refresh');
        if (!host || !note || !refresh) return;
        host.addEventListener('scroll', onRecentScroll, { passive: true });
        // 换到这一页签、窗口变大变小、底下那一条浮出来，都会改这一块的高度
        recentEndWatch = new ResizeObserver(function () {
            if (recentStickToEnd) scrollRecentToEnd();
            syncMemoryChatScrollMask();
        });
        refresh.append(recentIcon('refresh'));
        refresh.addEventListener('click', requestRecentRefresh);
        refresh.addEventListener('animationend', function () { refresh.classList.remove('is-turning'); });
        document.getElementById('discard-memory-btn').addEventListener('click', discardRecentChanges);
        document.addEventListener('pointerdown', function (event) {
            recentPointerDown = true;
            // 窄窗口里落下来的便签盖在对话上：点了别处就收回去。正改着就不收，免得以为字没了
            if (recentNoteOpen && !recentMemoEdit && isRecentNarrow() && !note.contains(event.target)) setRecentNoteOpen(false);
        }, true);
        ['pointerup', 'pointercancel'].forEach(function (name) {
            document.addEventListener(name, function () { recentPointerDown = false; }, true);
        });
        note.addEventListener('keydown', function (event) {
            if (event.key !== 'Escape' || !recentNoteOpen || !isRecentNarrow()) return;
            event.preventDefault();
            event.stopPropagation();
            setRecentNoteOpen(false);
            focusRecent('memo:strip');
        });
        window.matchMedia(RECENT_NARROW_QUERY).addEventListener('change', function () {
            // 正改着的那一段跟着窗口换地方，不收起来
            recentNoteOpen = Boolean(recentMemoEdit) && isRecentNarrow();
            if (recentState === 'ready') renderRecentNote();
        });
        window.addEventListener('localechange', function () {
            if (recentState === 'ready') renderRecentNote();
            renderChatEdit();
            paintRecentChangeText(countRecentChanges());
        });
        renderChatEdit();
    }

    function getMemoryUnsavedSwitchTargetButton() {
        if (pendingMemoryClose) {
            return document.querySelector('.close-page-btn');
        }
        if (pendingMemoryRefresh) {
            return document.getElementById('memory-recent-refresh');
        }
        if (!pendingMemorySelection) return null;
        return findMemoryRoleButton(pendingMemorySelection.filename);
    }

    // 正问着：换角色、关窗口、重新读一遍，三样里的一样
    function isMemoryUnsavedSwitchPending() {
        return Boolean(pendingMemorySelection) || pendingMemoryClose || pendingMemoryRefresh;
    }

    function findMemoryRoleButton(filename) {
        return Array.from(
            document.querySelectorAll('#memory-file-list .cat-btn[data-filename]')
        ).find(function (button) {
            return button.dataset.filename === filename;
        }) || null;
    }

    function findMemoryRoleListItem(filename) {
        const button = findMemoryRoleButton(filename);
        return button ? button.closest('li') : null;
    }

    function updateMemoryUnsavedSwitchCopy() {
        const dialog = document.getElementById('memory-unsaved-switch-dialog');
        if (!dialog || dialog.hidden || !isMemoryUnsavedSwitchPending()) return;
        setElementText(
            'memory-unsaved-switch-title',
            pendingMemoryClose
                ? translate('memory.closeUnsavedConfirmTitle', '关闭记忆整理？')
                : pendingMemoryRefresh
                    ? translate('memory.refreshUnsavedConfirmTitle', '重新读一遍？')
                    : translate('memory.switchCharacterConfirmTitle', '切换角色？')
        );
        const message = memoryUnsavedSwitchSaveError || translate(
            'memory.switchCharacterUnsaved',
            '{{name}} 的修改尚未保存',
            {
                name: currentCatName
                    || (pendingMemorySelection && pendingMemorySelection.catName)
                    || '',
            }
        );
        setElementText('memory-unsaved-switch-message', message);
        dialog.classList.toggle('is-error', Boolean(memoryUnsavedSwitchSaveError));
        setElementText(
            'memory-unsaved-switch-cancel',
            translate('memory.cancelSwitch', '取消')
        );
        setElementText(
            'memory-unsaved-switch-discard',
            translate('memory.discardAndSwitch', '放弃修改')
        );
        setElementText(
            'memory-unsaved-switch-save',
            pendingMemoryClose
                ? translate('memory.saveAndClose', '保存并关闭')
                : pendingMemoryRefresh
                    ? translate('memory.saveAndRefresh', '保存并刷新')
                    : translate('memory.saveAndSwitch', '保存并切换')
        );
    }

    function syncMemoryUnsavedSwitchPosition() {
        memoryUnsavedSwitchPositionFrame = 0;
        const dialog = document.getElementById('memory-unsaved-switch-dialog');
        const target = getMemoryUnsavedSwitchTargetButton();
        if (!dialog || dialog.hidden || !target) return;

        const viewportPadding = 12;
        const gap = 12;
        const targetRect = target.getBoundingClientRect();
        const dialogRect = dialog.getBoundingClientRect();
        let left = targetRect.right + gap;
        let top = targetRect.top - 8;

        if (pendingMemorySelection) {
            const editor = document.querySelector('.editor');
            if (editor) {
                const editorRect = editor.getBoundingClientRect();
                const editorCenteredLeft = editorRect.left + ((editorRect.width - dialogRect.width) / 2);
                if (editorCenteredLeft > left) {
                    left = Math.min(left + 32, editorCenteredLeft);
                }
            }
        }

        if (left + dialogRect.width > window.innerWidth - viewportPadding) {
            left = Math.max(viewportPadding, window.innerWidth - dialogRect.width - viewportPadding);
        }
        top = Math.max(
            viewportPadding,
            Math.min(top, window.innerHeight - dialogRect.height - viewportPadding)
        );
        dialog.style.left = Math.round(left) + 'px';
        dialog.style.top = Math.round(top) + 'px';
    }

    function scheduleMemoryUnsavedSwitchPosition() {
        if (!isMemoryUnsavedSwitchPending() || memoryUnsavedSwitchPositionFrame) return;
        memoryUnsavedSwitchPositionFrame = window.requestAnimationFrame(syncMemoryUnsavedSwitchPosition);
    }

    function setMemoryUnsavedSwitchBusy(busy) {
        memoryUnsavedSwitchBusy = Boolean(busy);
        const dialog = document.getElementById('memory-unsaved-switch-dialog');
        if (!dialog) return;
        dialog.setAttribute('aria-busy', memoryUnsavedSwitchBusy ? 'true' : 'false');
        dialog.querySelectorAll('button').forEach(function (button) {
            button.disabled = memoryUnsavedSwitchBusy;
        });
    }

    function closeMemoryUnsavedSwitchDialog(restoreFocus) {
        const dialog = document.getElementById('memory-unsaved-switch-dialog');
        const blocker = document.getElementById('memory-unsaved-switch-blocker');
        const target = getMemoryUnsavedSwitchTargetButton();
        if (memoryUnsavedSwitchPositionFrame) {
            window.cancelAnimationFrame(memoryUnsavedSwitchPositionFrame);
            memoryUnsavedSwitchPositionFrame = 0;
        }
        if (target) {
            target.classList.remove('is-switch-target');
            target.removeAttribute('aria-controls');
            target.removeAttribute('aria-expanded');
        }
        if (dialog) {
            dialog.hidden = true;
            dialog.style.removeProperty('left');
            dialog.style.removeProperty('top');
        }
        if (blocker) blocker.hidden = true;
        document.body.classList.remove('is-memory-switch-confirming');
        setMemoryUnsavedSwitchBusy(false);
        memoryUnsavedSwitchSaveError = '';
        pendingMemorySelection = null;
        pendingMemoryClose = false;
        pendingMemoryRefresh = false;
        const focusTarget = memoryUnsavedSwitchRestoreFocus;
        memoryUnsavedSwitchRestoreFocus = null;
        if (restoreFocus && focusTarget && focusTarget.isConnected) {
            focusTarget.focus();
        }
    }

    function openMemoryUnsavedSwitchDialog(filename, li, catName) {
        const dialog = document.getElementById('memory-unsaved-switch-dialog');
        const blocker = document.getElementById('memory-unsaved-switch-blocker');
        const target = findMemoryRoleButton(filename)
            || (li ? li.querySelector('.cat-btn') : null);
        if (!dialog || !blocker || !target) return false;

        pendingMemorySelection = { filename, catName };
        pendingMemoryClose = false;
        memoryUnsavedSwitchSaveError = '';
        memoryUnsavedSwitchRestoreFocus = target;
        target.classList.add('is-switch-target');
        target.setAttribute('aria-controls', 'memory-unsaved-switch-dialog');
        target.setAttribute('aria-expanded', 'true');
        document.body.classList.add('is-memory-switch-confirming');
        blocker.hidden = false;
        dialog.hidden = false;
        updateMemoryUnsavedSwitchCopy();
        scheduleMemoryUnsavedSwitchPosition();
        window.requestAnimationFrame(function () {
            const cancel = document.getElementById('memory-unsaved-switch-cancel');
            if (cancel && !dialog.hidden) cancel.focus();
        });
        return true;
    }

    function openMemoryUnsavedCloseDialog() {
        return openMemoryUnsavedQuestion(function () { pendingMemoryClose = true; });
    }

    function openMemoryUnsavedRefreshDialog() {
        return openMemoryUnsavedQuestion(function () { pendingMemoryRefresh = true; });
    }

    // 关窗口、重新读一遍：同一个问法，贴着触发它的那颗按钮（markPending 写明问的是哪一样）
    function openMemoryUnsavedQuestion(markPending) {
        const dialog = document.getElementById('memory-unsaved-switch-dialog');
        const blocker = document.getElementById('memory-unsaved-switch-blocker');
        if (!dialog || !blocker) return false;

        pendingMemorySelection = null;
        pendingMemoryClose = false;
        pendingMemoryRefresh = false;
        markPending();
        const target = getMemoryUnsavedSwitchTargetButton();
        if (!target) {
            pendingMemoryClose = false;
            pendingMemoryRefresh = false;
            return false;
        }
        memoryUnsavedSwitchSaveError = '';
        memoryUnsavedSwitchRestoreFocus = document.activeElement && document.activeElement.isConnected
            ? document.activeElement
            : target;
        target.classList.add('is-switch-target');
        target.setAttribute('aria-controls', 'memory-unsaved-switch-dialog');
        target.setAttribute('aria-expanded', 'true');
        document.body.classList.add('is-memory-switch-confirming');
        blocker.hidden = false;
        dialog.hidden = false;
        updateMemoryUnsavedSwitchCopy();
        scheduleMemoryUnsavedSwitchPosition();
        window.requestAnimationFrame(function () {
            const cancel = document.getElementById('memory-unsaved-switch-cancel');
            if (cancel && !dialog.hidden) cancel.focus();
        });
        return true;
    }

    function requestMemoryFileSelection(filename, li, catName, options) {
        if (window._memoryImportInProgress || memoryUnsavedSwitchBusy) return;
        if (memoryHasUnsavedChanges && currentMemoryFile) {
            // The dialog path drops `options`, which is sound for the only option
            // there is: `keepInsightsTarget` comes from the startup auto-select,
            // and that runs only while `currentMemoryFile` is unset, so this
            // branch cannot be reached from it.
            openMemoryUnsavedSwitchDialog(filename, li, catName);
            return;
        }
        selectMemoryFile(filename, li, catName, options);
    }

    function cancelMemoryUnsavedSwitch() {
        if (memoryUnsavedSwitchBusy) return;
        closeMemoryUnsavedSwitchDialog(true);
        openStorageLocationFromHash();
    }

    function finishMemoryUnsavedSwitch(selection, closeRequested, suppressUnsavedPrompt) {
        if (pendingMemoryRefresh) {
            closeMemoryUnsavedSwitchDialog(true);
            reloadRecentFile(true);
            openStorageLocationFromHash();
            return;
        }
        // 换角色：焦点先还给列表里要换过去的那一行，和没弹过这一问、直接选它时一样；
        // 下面收起列表时，键盘走过来的焦点会由 setMemoryRolePanelOpen 交回名字那颗按钮
        closeMemoryUnsavedSwitchDialog(!closeRequested);
        if (closeRequested) {
            performCloseMemoryBrowser(suppressUnsavedPrompt);
            return;
        }
        selectMemoryFile(selection.filename, findMemoryRoleListItem(selection.filename), selection.catName);
        openStorageLocationFromHash();
    }

    function initMemoryUnsavedSwitchDialog() {
        const dialog = document.getElementById('memory-unsaved-switch-dialog');
        const cancel = document.getElementById('memory-unsaved-switch-cancel');
        const discard = document.getElementById('memory-unsaved-switch-discard');
        const save = document.getElementById('memory-unsaved-switch-save');
        if (!dialog || !cancel || !discard || !save) return;

        cancel.addEventListener('click', cancelMemoryUnsavedSwitch);
        discard.addEventListener('click', function () {
            if (memoryUnsavedSwitchBusy || !isMemoryUnsavedSwitchPending()) return;
            finishMemoryUnsavedSwitch(pendingMemorySelection, pendingMemoryClose, true);
        });
        save.addEventListener('click', async function () {
            if (memoryUnsavedSwitchBusy || !isMemoryUnsavedSwitchPending()) return;
            const selection = pendingMemorySelection;
            const closeRequested = pendingMemoryClose;
            memoryUnsavedSwitchSaveError = '';
            updateMemoryUnsavedSwitchCopy();
            setMemoryUnsavedSwitchBusy(true);
            commitRecentEdits();
            const saved = await saveCurrentMemory();
            if (!saved) {
                const statusMessage = document.querySelector('#save-status .memory-save-toast-message');
                memoryUnsavedSwitchSaveError = statusMessage
                    ? String(statusMessage.textContent || '')
                    : '';
                updateMemoryUnsavedSwitchCopy();
                setMemoryUnsavedSwitchBusy(false);
                save.focus();
                return;
            }
            finishMemoryUnsavedSwitch(selection, closeRequested, false);
        });
        document.addEventListener('keydown', function (event) {
            if (dialog.hidden || document.querySelector('.modal-overlay')) return;
            if (event.key === 'Escape') {
                event.preventDefault();
                event.stopImmediatePropagation();
                cancelMemoryUnsavedSwitch();
                return;
            }
            if (event.key !== 'Tab') return;
            const focusable = Array.from(dialog.querySelectorAll('button:not([disabled])'));
            if (!focusable.length) {
                event.preventDefault();
                return;
            }
            const first = focusable[0];
            const last = focusable[focusable.length - 1];
            if (event.shiftKey && document.activeElement === first) {
                event.preventDefault();
                last.focus();
            } else if (!event.shiftKey && document.activeElement === last) {
                event.preventDefault();
                first.focus();
            }
        }, true);
        window.addEventListener('resize', scheduleMemoryUnsavedSwitchPosition);
        document.addEventListener('scroll', scheduleMemoryUnsavedSwitchPosition, true);
        // 角色列表展开时自己会往下落一小段：弹窗在它落到一半时就打开的，等它落定再对齐一次
        const rolePanel = document.getElementById('memory-role-panel');
        if (rolePanel) rolePanel.addEventListener('animationend', scheduleMemoryUnsavedSwitchPosition);
        window.addEventListener('localechange', updateMemoryUnsavedSwitchCopy);
        window.addEventListener('pagehide', function () {
            closeMemoryUnsavedSwitchDialog(false);
        });
    }

    async function selectMemoryFile(filename, li, catName, options) {
        // 导入进行中冻结角色 / 文件切换：commit 用的是已快照的 targetCharacter，
        // 放行切换只会让侧栏与正在导入的选择不一致（Codex P2）。
        const allowDuringImport = !!(options && options.allowDuringImport);
        if (window._memoryImportInProgress && !allowDuringImport) return;
        const sameFile = currentMemoryFile === filename;
        const hadChanges = memoryHasUnsavedChanges;
        const repeatsCurrentSelection = sameFile
            && !!li
            && li.classList.contains('selected');
        const requestId = ++memoryFileRequestId;
        currentMemoryFile = filename;
        dropRecentEdits(sameFile);
        if (!sameFile) {
            currentMemoryFingerprint = null;
            currentMemoryIdentityToken = null;
            chatData = [];
            recentBaseline = new Map();
            recentStickToEnd = true;
            recentNoteOpen = false;
            setRecentState('loading');
            syncRecentDirty();
        }
        const previousTarget = repetitionInsightsTarget();
        currentCatName = catName || (li ? li.getAttribute('data-catname') : '');
        // Opening a file re-couples the panel to the editor: an override set by
        // picking a file-less identity must not survive a deliberate switch. The
        // startup auto-select is not deliberate, so it opts out.
        if (!(options && options.keepInsightsTarget)) {
            repetitionInsightsCharacterOverride = '';
        }
        if (previousTarget !== repetitionInsightsTarget()) {
            resetRepetitionInsightsState();
        } else {
            syncRepetitionInsightsControls();
        }
        if (!sameFile || hadChanges) dismissSaveStatus(true);
        updateExternalImportButton();
        if (!repeatsCurrentSelection) {
            Array.from(document.getElementById('memory-file-list').children).forEach(function (item) {
                setRoleSelected(item, item === li);
            });
        }
        setMemoryCurrentRoleName(currentCatName);
        // 用户在列表里点了一位才收起列表。页面刚打开时的自动选中不是用户点的：
        // 这时用户如果已经点开了列表，不替他收起来。
        if (!(options && options.keepInsightsTarget)) {
            setMemoryRolePanelOpen(false, false);
        }
        window.dispatchEvent(new CustomEvent('neko:memory-character-selected', {
            detail: {
                catName: currentCatName,
                filename: filename,
                autoSelect: Boolean(options && options.keepInsightsTarget),
            },
        }));
        const saveRow = document.getElementById('save-row');
        if (saveRow) {
            saveRow.style.display = 'flex';
        }
        loadRecentFace(currentCatName);
        // 再选一次同一位是刷新：新的一份到之前照旧摆着；改动已经问过、不要了的，读不出来也不摆回去
        await loadRecentFile(filename, requestId, {
            keep: sameFile && recentState === 'ready',
            dropChanges: hadChanges,
        });
    }

    async function saveCurrentMemory() {
        const requestedFile = currentMemoryFile;
        const requestedSelectionId = memoryFileRequestId;
        const requestedContentRevision = memoryEditRevision;
        if (
            memorySaveInFlight
            && memorySaveInFlight.file === requestedFile
            && memorySaveInFlight.selectionId === requestedSelectionId
        ) {
            if (memorySaveInFlight.contentRevision === requestedContentRevision) {
                return memorySaveInFlight.promise;
            }
            return memorySaveInFlight.promise.then(function (saved) {
                if (!saved) return false;
                if (
                    currentMemoryFile !== requestedFile
                    || memoryFileRequestId !== requestedSelectionId
                ) {
                    return false;
                }
                return saveCurrentMemory();
            });
        }

        const promise = saveCurrentMemoryOnce();
        const activeSave = {
            file: requestedFile,
            selectionId: requestedSelectionId,
            contentRevision: requestedContentRevision,
            promise
        };
        memorySaveInFlight = activeSave;
        paintRecentSaving();
        try {
            return await promise;
        } finally {
            if (memorySaveInFlight === activeSave) {
                memorySaveInFlight = null;
                // 存成了就对着新的原样数，没存成文件还是老样子
                recentSubmitted = null;
                syncRecentDirty();
            }
            paintRecentSaving();
        }
    }

    async function saveCurrentMemoryOnce() {
        if (!currentMemoryFile) {
            showSaveStatus(window.t ? window.t('memory.pleaseSelectFile') : '请先选择文件', false);
            return false;
        }
        if (!currentMemoryFingerprint || !currentMemoryIdentityToken) {
            showSaveStatus(translate('memory.recentNotRead', '这份对话没读全，先刷新再保存'), false);
            return false;
        }
        const saveFile = currentMemoryFile;
        const saveSelectionId = memoryFileRequestId;
        const saveRequestId = ++memorySaveRequestId;
        const saveFingerprint = currentMemoryFingerprint;
        const saveIdentityToken = currentMemoryIdentityToken;
        const stillTargetsSavedSelection = () => (
            currentMemoryFile === saveFile
            && memoryFileRequestId === saveSelectionId
            && memorySaveRequestId === saveRequestId
        );
        const savedRows = chatData.slice();
        const clearDialogue = recentClearSelection === saveSelectionId;
        // 这一次交出去的每一条是什么字：存成了以后，「有几处改动」就对着它数
        const savedTexts = new Map(chatData.map(msg => [msg, msg.text]));
        recentSubmitted = { selection: saveSelectionId, texts: savedTexts };
        const saveChat = chatData.map(msg => {
            const saved = { ...msg };
            // 时间和剧目名只拿来看，不写回文件
            delete saved.at;
            delete saved.title;
            return saved;
        });
        // 处理备忘录为空的情况
        const memoPrefix = window.t ? window.t('memory.previousMemo') : '先前对话的备忘录: ';
        const memoNone = window.t ? window.t('memory.memoNone') : '无。';
        saveChat.forEach(msg => {
            if (msg.role === 'system' && !msg.theater) {
                let text = msg.text || '';
                if (text.startsWith(memoPrefix)) {
                    text = text.slice(memoPrefix.length);
                }
                if (!text.trim()) {
                    msg.text = memoPrefix + memoNone;
                }
            }
        });
        try {
            const resp = await fetch('/api/memory/recent_file/save', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    filename: saveFile,
                    chat: saveChat,
                    ...(clearDialogue ? { clear_dialogue: true } : {}),
                    fingerprint: saveFingerprint,
                    identity_token: saveIdentityToken
                })
            });
            const data = await resp.json();
            if (data.success) {
                const cleanupFailed = data.recovery_backup_cleanup_failed === true;
                if (stillTargetsSavedSelection()) {
                    // 保存后的文件与本次提交逐条对应；把 source_index 对齐到新快照，
                    // 否则删除过条目后再次保存会让下标指向错误的原始条目。
                    savedRows.forEach((row, index) => {
                        row.source_index = index;
                    });
                    currentMemoryFingerprint = typeof data.fingerprint === 'string'
                        ? data.fingerprint
                        : null;
                    currentMemoryIdentityToken = typeof data.identity_token === 'string'
                        ? data.identity_token
                        : null;
                    recentBaseline = savedTexts;
                    // 旧的保存请求可能在点「清空」后才完成，只消费本次交出去的清空请求。
                    if (clearDialogue) {
                        recentClearSelection = null;
                        recentBackupClearIdentityToken = cleanupFailed ? currentMemoryIdentityToken : null;
                    }
                    bindRecentBackupClear(savedRows);
                    syncRecentDirty();
                    // 存的这一会儿又改了别的：还有没保存的，先不说「保存成功」
                    if (!memoryHasUnsavedChanges) {
                        if (!recentConversation().length) renderChatEdit();
                        if (!cleanupFailed) {
                            showSaveStatus(window.t ? window.t('memory.saveSuccess') : '保存成功', 'success', 3000);
                        }
                    }
                }

                // 通知父窗口刷新对话上下文
                if (data.need_refresh && stillTargetsSavedSelection()) {
                    let broadcastSent = false;
                    
                    // 优先使用 BroadcastChannel（跨页面通信）
                    if (typeof BroadcastChannel !== 'undefined') {
                        let channel = null;
                        try {
                            channel = new BroadcastChannel('neko_page_channel');
                            channel.postMessage({
                                action: 'memory_edited',
                                catgirl_name: data.catgirl_name
                            });
                            console.log('[MemoryBrowser] 已通过 BroadcastChannel 发送 memory_edited 消息');
                            broadcastSent = true;
                        } catch (e) {
                            console.error('[MemoryBrowser] BroadcastChannel 发送失败:', e);
                        } finally {
                            if (channel) {
                                channel.close();
                            }
                        }
                    }
                    
                    // 仅当 BroadcastChannel 不可用时，使用 postMessage 作为后备（iframe 场景）
                    if (!broadcastSent && window.parent && window.parent !== window) {
                        window.parent.postMessage({
                            type: 'memory_edited',
                            catgirl_name: data.catgirl_name
                        }, PARENT_ORIGIN);
                        console.log('[MemoryBrowser] 已通过 postMessage 发送 memory_edited 消息（后备方案）');
                    }
                }
                if (cleanupFailed && stillTargetsSavedSelection()) {
                    const warning = translate('memory.recoveryBackupCleanupFailed', '对话已清空，但恢复副本未能全部清理。');
                    // 保存后马上切换、刷新或关闭会带走提示条，先让用户看完再继续。
                    if (memoryUnsavedSwitchBusy) await window.showAlert(warning);
                    else showSaveStatus(warning, 'error');
                }
                return true;
            } else {
                const code = data && typeof data.code === 'string' ? data.code : '';
                let errorMsg;
                if (code === 'RECENT_FILE_CONFLICT') {
                    errorMsg = translate(
                        'memory.recentFileConflict',
                        data.error || '近期记忆已在其他任务中更新，请重新加载并合并后再保存'
                    );
                } else if (code === 'RECENT_FILE_CLEAR_INVALID') {
                    errorMsg = translate(
                        'memory.recentClearInvalid',
                        data.error || '清空对话时请移除全部对话，保留所有备忘录。'
                    );
                } else if (code === 'RECENT_FILE_THEATER_READONLY') {
                    errorMsg = translate(
                        'memory.recentFileTheaterReadonly',
                        data.error || '小剧场记忆不能在记忆浏览器中编辑，请重新加载后再保存'
                    );
                } else {
                    errorMsg = data.error || translate('common.unknownError', '未知错误');
                }
                if (stillTargetsSavedSelection()) {
                    showSaveStatus(translate('memory.saveFailed', '保存失败：{{error}}', { error: errorMsg }), false);
                }
                return false;
            }
        } catch (e) {
            if (stillTargetsSavedSelection()) {
                showSaveStatus(window.t ? window.t('memory.saveFailedGeneral') : '保存失败', false);
            }
            return false;
        }
    }
    document.getElementById('save-memory-btn').onclick = function () {
        // 正在重新读文件：屏上的改动是刚说了不要的那些
        if (recentReloading) return false;
        commitRecentEdits();
        return saveCurrentMemory();
    };
    document.getElementById('clear-memory-btn').onclick = clearRecentLines;
    function clearSaveStatusTimers() {
        if (memorySaveStatusTimer) {
            window.clearTimeout(memorySaveStatusTimer);
            memorySaveStatusTimer = 0;
        }
        if (memorySaveStatusHideTimer) {
            window.clearTimeout(memorySaveStatusHideTimer);
            memorySaveStatusHideTimer = 0;
        }
    }
    function finishHidingSaveStatus(el) {
        el.hidden = true;
        el.classList.remove('is-visible', 'is-leaving', 'is-success', 'is-error', 'is-info');
        const message = el.querySelector('.memory-save-toast-message');
        if (message) message.textContent = '';
    }
    function dismissSaveStatus(immediate) {
        const el = document.getElementById('save-status');
        if (!el) return;
        clearSaveStatusTimers();
        if (el.hidden) return;
        const reducedMotion = window.matchMedia
            && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        if (immediate || reducedMotion) {
            finishHidingSaveStatus(el);
            return;
        }
        el.classList.remove('is-visible');
        el.classList.add('is-leaving');
        memorySaveStatusHideTimer = window.setTimeout(function () {
            memorySaveStatusHideTimer = 0;
            finishHidingSaveStatus(el);
        }, 140);
    }
    function showSaveStatus(msg, state, dismissAfterMs) {
        const el = document.getElementById('save-status');
        if (!el) return;
        clearSaveStatusTimers();
        const normalizedState = state === 'success' || state === 'info' ? state : 'error';
        const message = el.querySelector('.memory-save-toast-message');
        if (message) message.textContent = msg;
        el.hidden = false;
        el.classList.remove('is-leaving');
        el.classList.toggle('is-success', normalizedState === 'success');
        el.classList.toggle('is-error', normalizedState === 'error');
        el.classList.toggle('is-info', normalizedState === 'info');
        el.classList.add('is-visible');
        el.setAttribute('role', normalizedState === 'error' ? 'alert' : 'status');
        el.setAttribute('aria-live', normalizedState === 'error' ? 'assertive' : 'polite');
        if (Number(dismissAfterMs) > 0) {
            memorySaveStatusTimer = window.setTimeout(function () {
                memorySaveStatusTimer = 0;
                dismissSaveStatus(false);
            }, Number(dismissAfterMs));
        }
    }
    function suppressMemoryUnloadPromptTemporarily() {
        memoryUnloadPromptSuppressed = true;
        if (memoryUnloadPromptSuppressionTimer) {
            window.clearTimeout(memoryUnloadPromptSuppressionTimer);
        }
        memoryUnloadPromptSuppressionTimer = window.setTimeout(function () {
            memoryUnloadPromptSuppressionTimer = 0;
            memoryUnloadPromptSuppressed = false;
        }, 2000);
    }

    function performCloseMemoryBrowser(suppressUnsavedPrompt) {
        if (suppressUnsavedPrompt) {
            suppressMemoryUnloadPromptTemporarily();
        }
        teardownMemoryRowExit();
        if (window.opener) {
            // 如果是通过 window.open() 打开的，直接关闭
            window.close();
        } else if (window.parent && window.parent !== window) {
            // 如果在 iframe 中，通知父窗口关闭
            window.parent.postMessage({ type: 'close_memory_browser' }, PARENT_ORIGIN);
        } else {
            // 否则尝试关闭窗口
            // 注意：如果是用户直接访问的页面，浏览器可能不允许关闭
            // 在这种情况下，可以尝试返回上一页或显示提示
            if (window.history.length > 1) {
                window.history.back();
            } else {
                window.close();
                // 如果 window.close() 失败（页面仍然存在），可以显示提示
                setTimeout(() => {
                    if (!window.closed) {
                        // 窗口未能关闭，返回主页
                        window.location.href = '/';
                    }
                }, 100);
            }
        }
    }

    function closeMemoryBrowser() {
        if (memoryHasUnsavedChanges && openMemoryUnsavedCloseDialog()) {
            return;
        }
        performCloseMemoryBrowser(false);
    }
    // 将函数暴露到全局作用域，供 HTML onclick 调用
    window.closeMemoryBrowser = closeMemoryBrowser;
    window.addEventListener('pagehide', function () {
        teardownMemoryRowExit();
        dismissSaveStatus(true);
    });
    window.addEventListener('beforeunload', function (e) {
        if (window._memoryImportInProgress) {
            // 记忆融合进行中：拦住关闭，避免中断同步导入。真正的中文提示已在状态区
            // 常驻（现代 Chromium 会忽略这里的自定义文案，只弹通用确认框）。
            const message = translate(
                'memory.externalImportDoNotClose',
                'Fusing memories — do not close this window or quit the app, or the import will fail.'
            );
            e.preventDefault();
            e.returnValue = message;
            return message;
        }
        if (memoryHasUnsavedChanges && !memoryUnloadPromptSuppressed) {
            const message = translate(
                'memory.switchCharacterUnsaved',
                '{{name}} 的修改尚未保存',
                { name: currentCatName || '' }
            );
            e.preventDefault();
            e.returnValue = message;
            return message;
        }
        teardownMemoryRowExit();
    });
    window.addEventListener('pagehide', teardownMemoryRolePanelPositionSync);
    window.addEventListener('beforeunload', teardownMemoryRolePanelPositionSync);
    // 保存区初始由模板隐藏。自动选中文件后，异步初始化不能再把保存按钮和清理警告藏起来。
    document.addEventListener('DOMContentLoaded', async function () {
        document.addEventListener('focusin', () => {
            // A user who moved elsewhere must not be pulled back when a request finishes.
            memoryToggleSettings.forEach(setting => { setting.restoreFocus = false; });
        });
        memoryToggleSettings.forEach(setting => {
            const checkbox = document.getElementById(`${setting.id}-toggle-checkbox`);
            const retry = document.getElementById(`${setting.id}-toggle-retry`);
            if (checkbox) {
                checkbox.addEventListener('change', () => saveMemoryToggleConfig(setting, checkbox.checked));
            }
            if (retry) {
                retry.addEventListener('click', () => loadMemoryToggleConfig(setting));
            }
            const repair = document.getElementById(`${setting.id}-toggle-repair`);
            if (repair) {
                repair.querySelectorAll('button[data-enabled]').forEach(button => {
                    button.addEventListener('click', () => {
                        saveMemoryToggleConfig(setting, button.dataset.enabled === 'true');
                    });
                });
            }
            renderMemoryToggle(setting);
        });
        initMemoryExportLogs();
        initMemoryRolePanel();
        initMemoryManageMenu();
        initMemoryUnsavedSwitchDialog();
        initRepetitionInsights();
        initVisitMemoryPanel();
        initMemoryAuxiliaryPanels();
        initStorageLocationControls();
        initRecentPanel();
        const storagePanelState = await initStorageLocationPanel();
        window.addEventListener('hashchange', openStorageLocationFromHash);
        openStorageLocationFromHash();
        if (storagePanelState && storagePanelState.limited) {
            renderMemoryBrowserLimitedState(storagePanelState);
        } else {
            memoryStorageLimited = false;
            window.__nekoMemoryLimitedMode = false;
            window.__nekoMemoryStorageReady = true;
            memoryToggleSettings.forEach(renderMemoryToggle);
            memoryToggleSettings.forEach(loadMemoryToggleConfig);
            // Load the identity list now that the root is settled. Measured
            // as redundant today -- a later control sync reaches it anyway,
            // and removing this line keeps the guard test green -- but that
            // is an incidental property of the current init sequence, not a
            // contract. The gate above is the load-bearing half.
            loadRepetitionInsightCharacters();
            await loadMemoryFileList();
            if (!currentCatName) {
                try {
                    const response = await fetch('/api/characters/current_catgirl');
                    const current = await response.json();
                    currentCatName = current.current_catgirl || '';
                    syncRepetitionInsightsControls();
                    // 没有私聊记忆文件的角色也要能用「导入记忆」与「串门记忆」入口（两者都在这里同步）
                    updateExternalImportButton();
                } catch (error) {
                    console.warn('[MemoryBrowser] Failed to resolve external-memory target:', error);
                }
            }
            window.__nekoMemoryCurrentCatName = currentCatName || '';
            window.dispatchEvent(new CustomEvent('neko:memory-storage-ready', {
                detail: { currentCatName: currentCatName || '' },
            }));
        }
        // 当前这位没有对话文件、或者一份文件都没有：不会自动选中谁，别一直停在「加载中」
        if (!document.querySelector('#memory-file-list .cat-btn[data-catname="' + CSS.escape(currentCatName) + '"]')
                && recentState === 'loading' && !currentMemoryFile) {
            setRecentState('none');
        }

        // 监听i18n语言变化
        if (window.i18n) {
            window.i18n.on('languageChanged', function () {
                renderStorageLocationPanel();
                memoryToggleSettings.forEach(renderMemoryToggle);
                if (storageLocationState && storageLocationState.limited) {
                    renderMemoryBrowserLimitedState(storageLocationState);
                }
                syncTutorialDayLabels();
                renderTutorialPersonaTitle();
                renderExternalImportPanel();
                renderVisitMemoryPanel();
                syncMemoryRoleTriggerLabel();
                if (!repetitionInsightsLanguageTouched && !repetitionInsightsReport) {
                    const insightsLanguage = document.getElementById('memory-insights-language');
                    if (insightsLanguage) insightsLanguage.value = repetitionInsightLanguageFromLocale();
                }
                refreshRepetitionInsightsStatus();
                renderRepetitionInsightsResults();
                syncRepetitionInsightsControls();
            });
        }
        window.addEventListener('localechange', function () {
            syncTutorialDayLabels();
            renderTutorialPersonaTitle();
            renderExternalImportPanel();
            renderVisitMemoryPanel();
            syncMemoryRoleTriggerLabel();
            syncMemoryRoleSourceCopies();
            if (!repetitionInsightsLanguageTouched && !repetitionInsightsReport) {
                const insightsLanguage = document.getElementById('memory-insights-language');
                if (insightsLanguage) insightsLanguage.value = repetitionInsightLanguageFromLocale();
            }
            refreshRepetitionInsightsStatus();
            renderRepetitionInsightsResults();
            syncRepetitionInsightsControls();
        });

        initExternalImport();
        initTutorialGuide();

        // Electron白屏修复
        if (document.body) {
            void document.body.offsetHeight;
            const currentOpacity = document.body.style.opacity || '1';
            document.body.style.opacity = '0.99';
            requestAnimationFrame(() => {
                document.body.style.opacity = currentOpacity;
            });
        }
    });

    window.addEventListener('load', function () {
        // 再次强制重绘以确保资源加载后显示
        if (document.body) void document.body.offsetHeight;
    });


    function renderMemoryToggle(setting) {
        const checkbox = document.getElementById(`${setting.id}-toggle-checkbox`);
        if (!checkbox) return;
        const limited = storageLocationState.limited;
        const busy = setting.phase === 'loading' || setting.phase === 'saving';
        const disabled = memoryStorageLimited || setting.phase !== 'ready';
        const retry = document.getElementById(`${setting.id}-toggle-retry`);
        const repair = document.getElementById(`${setting.id}-toggle-repair`);
        if (busy && (document.activeElement === checkbox || document.activeElement === retry
            || (repair && repair.contains(document.activeElement)))) {
            setting.restoreFocus = true;
        }
        checkbox.disabled = disabled;
        checkbox.checked = !limited && (setting.phase === 'saving'
            ? setting.pendingEnabled : setting.enabled === true);
        checkbox.setAttribute('aria-busy', String(busy));
        const row = checkbox.closest('.memory-setting');
        if (row) row.classList.toggle('is-disabled', disabled);

        let statusKey = '';
        if (!limited) {
            if (setting.phase === 'error') statusKey = setting.repairable
                ? 'memory.invalidToggleValue' : 'common.loadFailed';
            else if (setting.phase !== 'ready') statusKey = 'common.loading';
            else if (setting.saveFailed) statusKey = 'memory.saveFailedGeneral';
        }
        const valueKey = checkbox.checked ? 'memory.enabled' : 'memory.disabled';
        const statusFallback = statusKey === 'common.loading' ? '加载中...'
            : statusKey === 'common.loadFailed' ? '加载失败'
            : statusKey === 'memory.invalidToggleValue' ? '此设置的值无效，请选择开启或关闭来修复' : '保存失败';
        const textKey = setting.phase === 'ready' || limited ? valueKey
            : setting.repairable && setting.phase === 'error' ? 'common.loadFailed' : statusKey;
        const text = document.getElementById(`${setting.id}-toggle-text`);
        if (text) {
            text.setAttribute('data-i18n', textKey);
            text.textContent = translate(textKey, textKey === valueKey
                ? (checkbox.checked ? '已开启' : '已关闭')
                : textKey === 'common.loadFailed' ? '加载失败' : statusFallback);
        }
        const status = document.getElementById(`${setting.id}-toggle-status`);
        if (status) {
            status.hidden = !statusKey;
            if (statusKey) {
                status.setAttribute('data-i18n', statusKey);
                status.textContent = translate(statusKey, statusFallback);
            } else {
                status.removeAttribute('data-i18n');
                status.textContent = '';
            }
            status.parentElement.hidden = !statusKey;
            // 说明和状态占的是同一行：有状态要说的时候，说明让开
            const hint = document.getElementById(`${setting.id}-toggle-hint`);
            if (hint) hint.hidden = !!statusKey;
        }
        if (retry) retry.hidden = memoryStorageLimited || setting.phase !== 'error';
        if (repair) repair.hidden = memoryStorageLimited || setting.phase !== 'error' || !setting.repairable;
        if (!busy && setting.restoreFocus) {
            setting.restoreFocus = false;
            const target = setting.phase === 'error' ? retry : checkbox;
            const panel = checkbox.closest('.memory-aux-panel');
            if (document.activeElement === document.body && panel && !panel.hidden
                && target && !target.disabled && !target.hidden && !memoryStorageLimited) {
                target.focus();
            }
        }
    }

    async function requestMemoryToggleConfig(setting, options = {}) {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), MEMORY_TOGGLE_REQUEST_TIMEOUT_MS);
        try {
            const resp = await fetch(setting.endpoint, { ...options, signal: controller.signal });
            // Keep the deadline active until the response body has also been read.
            const data = await resp.json();
            if (!resp.ok) {
                const error = new Error(`Config request failed: ${resp.status}`);
                error.repairable = resp.status === 503 && data && data.code === 'invalid_memory_setting';
                throw error;
            }
            return data;
        } finally {
            clearTimeout(timeout);
        }
    }

    async function loadMemoryToggleConfig(setting) {
        if (memoryStorageLimited || setting.phase === 'loading' || setting.phase === 'saving') return;
        setting.phase = 'loading';
        setting.repairable = false;
        renderMemoryToggle(setting);
        try {
            const data = await requestMemoryToggleConfig(setting);
            if (typeof data.enabled !== 'boolean') throw new Error('Invalid config value');
            setting.enabled = data.enabled;
            // A recovery read can confirm the requested value despite a lost save response.
            setting.saveFailed = setting.saveFailed && data.enabled !== setting.pendingEnabled;
            setting.phase = 'ready';
        } catch (error) {
            console.error('[MemoryBrowser] Failed to load setting:', setting.endpoint, error);
            setting.phase = 'error';
            setting.repairable = error.repairable === true;
        }
        renderMemoryToggle(setting);
    }

    async function saveMemoryToggleConfig(setting, enabled) {
        // Unknown legacy values require an explicit repair choice instead of a guessed toggle.
        const canRepair = setting.phase === 'error' && setting.repairable;
        if (memoryStorageLimited || (setting.phase !== 'ready' && !canRepair)) {
            renderMemoryToggle(setting);
            return;
        }
        setting.pendingEnabled = enabled;
        setting.phase = 'saving';
        setting.repairable = false;
        setting.saveFailed = false;
        renderMemoryToggle(setting);
        try {
            const data = await requestMemoryToggleConfig(setting, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ enabled })
            });
            if (data.success !== true || typeof data.enabled !== 'boolean') {
                throw new Error('Config save was not confirmed');
            }
            setting.enabled = data.enabled;
            setting.phase = 'ready';
            renderMemoryToggle(setting);
        } catch (error) {
            console.error('[MemoryBrowser] Failed to save setting:', setting.endpoint, error);
            // A missing acknowledgement does not tell us whether the write happened.
            setting.saveFailed = true;
            setting.phase = 'idle';
            await loadMemoryToggleConfig(setting);
        }
    }

    window.resetClickGuide = resetClickGuide;
    window.showTutorialResetNotice = showTutorialResetNotice;

})();
