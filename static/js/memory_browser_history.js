/* 记忆浏览页 ·「历史对话」页签：只读，翻以前某一天说过的话。
 * 平时按天读：左边是日子的目录，右边一天一章，从早到晚。接口按先后给一条条的话，不给「哪些天有记录」，
 * 所以目录里只有已经翻到的日子；没翻到的用小月历直接跳过去。
 * 找的时候左边换成结果，右边是点中那一句的前后文；清掉搜索，回到原来读到的地方。
 */
(function () {
    'use strict';

    const PREFS_STORAGE_KEY = 'neko.memoryBrowser.historyPrefs';
    // 按天读一次取的条数（接口的上限）；找的时候一次少取一点，先让第一批结果出来
    const DAY_PAGE_LIMIT = 100;
    const HIT_PAGE_LIMIT = 30;
    // 从头翻起时先连着翻这么几次：舞台上看不到的先取着，目录里一眼就有一段日子可挑
    const FIRST_PAGES = 3;
    const PREFETCH_PX = 480;
    // 接口一次只扫一段，扫到的这一段里一句都没有时，隔一小会儿接着扫
    const RESCAN_MS = 180;
    const CHARACTERS_TTL_MS = 30000;
    const CHARACTERS_THROTTLE_MS = 5000;
    const NARROW_QUERY = '(max-width: 1079px)';
    // 命中的字离开头太远时，结果里从它前面这么多个字开始摆
    const SNIPPET_LEAD = 12;
    const SVG_NS = 'http://www.w3.org/2000/svg';
    // 这一页签用到的图标在登记表（static/avatar/avatar-ui-icons.js）里的名字；调用处沿用原来的叫法
    const ICON_NAMES = {
        search: 'search',
        sliders: 'sliders',
        calendar: 'calendar',
        close: 'x',
        left: 'chev-left',
        right: 'chev-right',
        caret: 'chev-down',
    };

    let panelEl = null;
    let refs = null;
    let activeTab = 'imprint';
    let storageReady = Boolean(window.__nekoMemoryStorageReady) && !window.__nekoMemoryLimitedMode;
    let prefs = loadPrefs();

    // 页头选着的那一位，和正在翻的那一位。平时是同一位；「看谁的」里选了只剩历史的角色时不是。
    let pageCharacter = '';
    let viewing = '';
    let userPickedCharacter = false;
    let archiveCharacters = [];
    let charactersController = null;
    let charactersLoadedAt = 0;
    let charactersThrottleUntil = 0;

    // 按天读
    let dayRole = 'all';
    let feed = null;
    let jump = null;
    // 空字符串是没有日期的记录，null 表示还没有选中任何一组。
    let currentDay = null;
    let missedDay = '';
    // 翻到过的日子（换人才清）：小月历上的小点
    let visitedDays = new Set();

    // 找：没在找的时候是 null
    let search = null;
    // 窄窗口里点了放大镜、还没找：只是把搜索框露出来
    let finding = false;

    let openPop = '';
    let calendarMonth = null;
    let calendarFocus = '';
    let othersOpen = false;
    const face = { name: '', url: '' };

    // ── 小工具 ──

    function tr(key, fallback, vars) {
        if (typeof window.t === 'function') {
            try {
                const res = window.t(key, vars);
                if (res && res !== key) return res;
            } catch (_e) {
                // fallback below
            }
        }
        let text = fallback || key;
        Object.keys(vars || {}).forEach(function (name) {
            text = text.split('{{' + name + '}}').join(String(vars[name]));
        });
        return text;
    }

    function htr(subkey, fallback, vars) {
        return tr('memory.history.' + subkey, fallback, vars);
    }

    function loadPrefs() {
        try {
            const raw = JSON.parse(window.localStorage.getItem(PREFS_STORAGE_KEY) || '{}');
            return { order: raw && raw.order === 'asc' ? 'asc' : 'desc', times: !raw || raw.times !== false };
        } catch (_e) {
            return { order: 'desc', times: true };
        }
    }

    function savePrefs() {
        try {
            window.localStorage.setItem(PREFS_STORAGE_KEY, JSON.stringify({ order: prefs.order, times: prefs.times }));
        } catch (_e) {
            // Storage can be disabled in private browsing contexts.
        }
    }

    function el(tag, attrs, children) {
        const node = document.createElement(tag);
        Object.keys(attrs || {}).forEach(function (key) {
            const value = attrs[key];
            if (value === null || value === undefined || value === false) return;
            if (key === 'className') node.className = value;
            else if (key === 'textContent') node.textContent = String(value);
            else if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2).toLowerCase(), value);
            else node.setAttribute(key, value === true ? '' : String(value));
        });
        (children || []).forEach(function (child) {
            if (child !== null && child !== undefined) node.append(child);
        });
        return node;
    }

    // 图标走登记表；登记表还没加载时先放占位，登记表加载完自己填
    function icon(name, className) {
        const registryName = ICON_NAMES[name] || name;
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

    // 只有字和一个小箭头的入口：「回到最近 ›」「读这一整天 ›」（箭头是登记表 chev-right）
    function link(label, onClick, className) {
        return el('button', {
            type: 'button',
            className: 'history-link' + (className ? ' ' + className : ''),
            onClick: onClick,
        }, [el('span', { textContent: label }), icon('right', 'history-link-arrow')]);
    }

    function setLabel(node, text) {
        node.title = text;
        node.setAttribute('aria-label', text);
    }

    function isNarrow() {
        return window.matchMedia(NARROW_QUERY).matches;
    }

    function prefersReducedMotion() {
        return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    }

    function pause(ms, signal) {
        return new Promise(function (resolve, reject) {
            const timer = window.setTimeout(resolve, ms);
            signal.addEventListener('abort', function () {
                window.clearTimeout(timer);
                reject(new DOMException('aborted', 'AbortError'));
            }, { once: true });
        });
    }

    function escapeRegExp(text) {
        return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    }

    // 命中的几段：接口给的是按字（Unicode 码点）数的起止；没给就按原样的字去找。
    function matchSpans(entry, query) {
        const chars = Array.from(String(entry.text || ''));
        if (Array.isArray(entry.matches)) {
            let cursor = 0;
            const spans = [];
            entry.matches.forEach(function (span) {
                if (!Array.isArray(span) || span.length < 2) return;
                if (!Number.isInteger(Number(span[0])) || !Number.isInteger(Number(span[1]))) return;
                const start = Math.max(cursor, Math.min(chars.length, Number(span[0])));
                const end = Math.max(start, Math.min(chars.length, Number(span[1])));
                if (end <= start) return;
                spans.push([start, end]);
                cursor = end;
            });
            return { chars: chars, spans: spans };
        }
        const spans = [];
        if (query) {
            const pattern = new RegExp(escapeRegExp(query), 'gi');
            let found;
            while ((found = pattern.exec(entry.text)) !== null) {
                const start = Array.from(entry.text.slice(0, found.index)).length;
                spans.push([start, start + Array.from(found[0]).length]);
            }
        }
        return { chars: chars, spans: spans };
    }

    function appendHighlightedText(parent, entry, query, snippet) {
        const found = matchSpans(entry, query);
        let cursor = 0;
        if (snippet && found.spans.length && found.spans[0][0] > SNIPPET_LEAD * 2) {
            cursor = found.spans[0][0] - SNIPPET_LEAD;
            parent.append('…');
        }
        found.spans.forEach(function (span) {
            if (span[0] > cursor) parent.append(found.chars.slice(cursor, span[0]).join(''));
            parent.append(el('mark', { textContent: found.chars.slice(span[0], span[1]).join('') }));
            cursor = span[1];
        });
        if (cursor < found.chars.length) parent.append(found.chars.slice(cursor).join(''));
    }

    // ── 日子 ──

    // 存的时间是说话那台电脑上的钟点，日子和钟点都照写的来，不换时区。写坏了的没有日子。
    function dayKeyOf(entry) {
        const match = String(entry.time || '').trim().match(/^(\d{4}-\d{2}-\d{2})(?:[T ]|$)/);
        return match ? match[1] : '';
    }

    function clockOf(entry) {
        const match = String(entry.time || '').trim().match(/^\d{4}-\d{2}-\d{2}[T ](\d{2}:\d{2})/);
        return match ? match[1] : '';
    }

    function fullTimeOf(entry) {
        const match = String(entry.time || '').trim().match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})/);
        return match ? match[1] + ' ' + match[2] : String(entry.time || '');
    }

    function dateOfKey(key) {
        const parts = key.split('-').map(Number);
        return new Date(parts[0], parts[1] - 1, parts[2]);
    }

    function keyOfDate(date) {
        return date.getFullYear() + '-' + String(date.getMonth() + 1).padStart(2, '0') + '-' + String(date.getDate()).padStart(2, '0');
    }

    function dayLabel(key) {
        return key ? window.nekoMemoryDay.label(dateOfKey(key)) : htr('undated', '没有写日子的话');
    }

    function formatDay(key, fields) {
        return window.nekoMemoryDay.format(dateOfKey(key), fields);
    }

    // 目录和舞台都按这个排：没有日子的永远在最后
    function compareDays(a, b) {
        if (!a || !b) return Number(!a) - Number(!b);
        if (a === b) return 0;
        return (a < b) === (prefs.order === 'asc') ? -1 : 1;
    }

    function sortRows(rows) {
        // 一天之内从早到晚；同一刻的照存的先后
        return rows.sort(function (a, b) {
            const at = String(a.time || '').replace('T', ' ');
            const bt = String(b.time || '').replace('T', ' ');
            if (at !== bt) return at < bt ? -1 : 1;
            return a.id - b.id;
        });
    }

    // ── 取 ──

    function canRead() {
        return Boolean(viewing) && storageReady && !window.__nekoMemoryLimitedMode && activeTab === 'history';
    }

    async function ask(params, signal) {
        const query = new URLSearchParams();
        Object.keys(params).forEach(function (key) {
            if (params[key] !== null && params[key] !== undefined && params[key] !== '') query.set(key, String(params[key]));
        });
        const resp = await fetch('/api/chat-history/messages?' + query.toString(), {
            signal: signal,
            cache: 'no-store',
            credentials: 'same-origin',
        });
        if (!resp.ok) throw new Error('history_http_' + resp.status);
        const data = await resp.json();
        // 作废了的请求，晚到的结果不往下走
        if (signal.aborted) throw new DOMException('aborted', 'AbortError');
        return {
            rows: Array.isArray(data.messages) ? data.messages : [],
            cursor: data.nextCursor === null || data.nextCursor === undefined ? null : data.nextCursor,
            available: data.available !== false,
        };
    }

    // 把某一天取全
    async function askWholeDay(day, role, signal) {
        const rows = [];
        let cursor = null;
        do {
            const page = await ask({
                character: viewing, day: day, role: role, order: 'asc', limit: DAY_PAGE_LIMIT, cursor: cursor,
            }, signal);
            rows.push(...page.rows);
            cursor = page.cursor;
        } while (cursor !== null);
        return rows;
    }

    // 一条按先后走的长河：翻到哪（cursor）、取全了的日子（days）、还没取全的（pending）。
    // from：从哪一天开始翻的，空的是从头（最近，或者最早）。
    function newFeed(from) {
        return {
            role: dayRole,
            order: prefs.order,
            from: from || '',
            days: new Map(),
            whole: new Set(),
            pending: new Map(),
            seen: new Set(),
            tail: '',
            mixed: false,
            cursor: null,
            pages: 0,
            started: false,
            // done：接口那边没有更多了；ended：而且都画出来了
            done: false,
            ended: false,
            available: true,
            busy: false,
            scanning: false,
            error: false,
            wanted: '',
            // 定位只暂停当前列表的滚动跟随，筛选后新列表从第一次滚动起就跟随。
            spyHeld: false,
            controller: null,
            listEl: el('div', { className: 'history-col' }),
            statusEl: el('div', { className: 'history-status', 'aria-live': 'polite' }),
        };
    }

    function collectRow(target, row, touched) {
        if (target.seen.has(row.id)) return;
        target.seen.add(row.id);
        const day = dayKeyOf(row);
        // 从别的设备同步来的对话，存的先后和日子的先后对不上：往前翻着翻着又碰到更晚的一天。
        // 这时「翻过了这一天」不等于「这一天取全了」，改成一天一天单独取全
        if (day && target.tail && (target.order === 'asc' ? day < target.tail : day > target.tail)) target.mixed = true;
        if (day) target.tail = day;
        if (target.days.has(day)) {
            if (target.whole.has(day)) return;
            target.days.get(day).push(row);
            touched.add(day);
            return;
        }
        if (!target.pending.has(day)) target.pending.set(day, []);
        target.pending.get(day).push(row);
    }

    // 接着往前翻（「最早在前」时是往后）。一天没取全就接着取，取全了才画。
    async function readOn() {
        const target = feed;
        if (!target || target.busy || target.ended || !canRead()) return;
        const controller = new AbortController();
        target.controller = controller;
        target.busy = true;
        target.error = false;
        paintDays();
        try {
            let drawn = false;
            while (!drawn && !target.ended) {
                let blank = false;
                if (!target.done) {
                    const page = await ask({
                        character: viewing, role: target.role, order: target.order, limit: DAY_PAGE_LIMIT, cursor: target.cursor,
                    }, controller.signal);
                    // 这一页一口气记完再去等别的：中途断了，下次从这一页后面接着取，不漏也不重
                    const touched = new Set();
                    page.rows.forEach(function (row) { collectRow(target, row, touched); });
                    target.pages += 1;
                    target.started = true;
                    target.available = page.available;
                    target.cursor = page.cursor;
                    target.done = page.cursor === null;
                    blank = !page.rows.length && !target.done;
                    if (touched.size) drawChapters(target, Array.from(touched));
                }
                const ready = [];
                // 这一趟单独取全了的。和它的句子一起算数：后面哪一天没取成，前面的不能先标成「全了」却还摆着旧的几句
                const full = new Set();
                // 先后对不上是刚发现的话，之前当成翻完了画出来的那几天也未必全，一起补齐
                const unsure = !target.mixed ? [] : Array.from(target.days.keys()).filter(function (day) {
                    return day && !target.whole.has(day);
                });
                for (const day of new Set(unsure.concat(Array.from(target.pending.keys())))) {
                    if (target.mixed && day) {
                        target.pending.set(day, await askWholeDay(day, target.role, controller.signal));
                        full.add(day);
                        ready.push(day);
                    } else if (target.done || (day && day !== target.tail)) {
                        ready.push(day);
                    }
                }
                ready.forEach(function (day) {
                    target.days.set(day, target.pending.get(day));
                    target.pending.delete(day);
                    if (full.has(day)) target.whole.add(day);
                    if (day) visitedDays.add(day);
                });
                target.ended = target.done && !target.pending.size;
                drawn = ready.length > 0;
                if (drawn) drawChapters(target, ready);
                target.scanning = blank;
                paintDays();
                if (blank) await pause(RESCAN_MS, controller.signal);
            }
        } catch (_error) {
            if (controller.signal.aborted || target !== feed) return;
            target.error = true;
            if (target.wanted) {
                // 补取失败，目录和声纹回到正文所在的日子，后续翻页不再追赶失败的目标。
                target.wanted = '';
                target.spyHeld = false;
                // 搜索结果可能暂时遮住按天阅读区，此时不能用隐藏章节的坐标。
                currentDay = refs.dayScroll.clientHeight ? dayAtScrollPosition() : target.dayBeforeJump;
            }
        }
        target.controller = null;
        target.busy = false;
        target.scanning = false;
        paintDays();
        if (target.error) return;
        if (target.wanted && target.days.has(target.wanted)) {
            const wanted = target.wanted;
            target.wanted = '';
            goToDay(wanted);
        }
        readOnIfNear();
    }

    function readOnIfNear() {
        if (!refs || !feed || feed.busy || feed.ended || feed.error || jump || !canRead()) return;
        const scroller = refs.dayScroll;
        if (feed.pages < FIRST_PAGES || feed.wanted || (scroller.clientHeight
                && scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight <= PREFETCH_PX)) readOn();
    }

    function stopFeed() {
        if (!feed || !feed.controller) return;
        feed.controller.abort();
        feed.controller = null;
        feed.busy = false;
        feed.scanning = false;
    }

    function stopJump() {
        if (!jump) return;
        jump.controller.abort();
        jump = null;
    }

    // 从头翻起。keepShown：新的一批到之前，屏上的照旧摆着（换了人就不能留着别人的话）。
    function startFeed(keepShown) {
        stopJump();
        stopFeed();
        feed = newFeed('');
        missedDay = '';
        currentDay = null;
        if (!keepShown && refs) refs.dayScroll.replaceChildren(feed.listEl, feed.statusEl);
        paintDays();
        readOnIfNear();
    }

    // 跳到某一天：已经翻到的直接滚过去；没翻到的只取那一天，再从那天接着往前翻。
    async function jumpToDay(day, options) {
        const rowId = options && options.rowId;
        const role = (options && options.role) || dayRole;
        closePop(false);
        stopJump();
        if (feed && feed.role === role && feed.days.has(day) && !(options && options.refresh)) {
            missedDay = '';
            paintDays();
            goToDay(day, rowId);
            return;
        }
        if (!canRead()) return;
        const mine = { day: day, controller: new AbortController(), error: false, options: options };
        jump = mine;
        stopFeed();
        paintDays();
        let rows;
        try {
            rows = await askWholeDay(day, role, mine.controller.signal);
        } catch (_error) {
            if (jump !== mine) return;
            mine.error = true;
            paintDays();
            return;
        }
        if (jump !== mine) return;
        jump = null;
        if (!rows.length) {
            missedDay = day;
            currentDay = null;
            paintDays();
            return;
        }
        dayRole = role;
        missedDay = '';
        stopFeed();
        feed = newFeed(day);
        const ids = rows.map(function (row) { return row.id; });
        feed.started = true;
        feed.tail = day;
        // 从这一天的另一头接着翻，不从它翻完的那一头：同步来的对话会夹在这一天的两句中间存进来，
        // 从近的那头起步就把它们跳过去了。这一天自己的那些句子已经记过，再碰到不重复
        feed.cursor = feed.order === 'asc' ? Math.min(...ids) : Math.max(...ids);
        feed.days.set(day, rows);
        feed.whole.add(day);
        ids.forEach(function (id) { feed.seen.add(id); });
        visitedDays.add(day);
        drawChapters(feed, [day]);
        paintDays();
        syncMenu();
        goToDay(day, rowId);
        readOnIfNear();
    }

    // 回到最近那一天。「最早在前」时从头翻起是最早那天，所以先问一句最近的是哪天。
    // 接口只按存进来的先后给，不按日子给：从别的设备同步来的旧对话，存得比今天的还晚。所以取最后存的一页，
    // 认里面日子最大的。这一页全是旧日子时（一口气同步来很多），更晚的一天还在后面几页里，这里就认不出来。
    async function backToLatest() {
        closePop(false);
        if (prefs.order === 'desc') {
            startFeed(true);
            return;
        }
        stopJump();
        const mine = { day: '', controller: new AbortController(), error: false };
        jump = mine;
        stopFeed();
        paintDays();
        try {
            let day = '';
            let cursor = null;
            do {
                const page = await ask({
                    character: viewing, role: dayRole, order: 'desc', limit: DAY_PAGE_LIMIT, cursor: cursor,
                }, mine.controller.signal);
                // 日子是「年-月-日」的写法，排在最后的就是最大的；没有日子的是空的，排在最前
                day = page.rows.map(dayKeyOf).sort().pop() || '';
                cursor = page.cursor;
            } while (!day && cursor !== null);
            if (jump !== mine) return;
            if (day) await jumpToDay(day, { refresh: true });
            else startFeed(false);
        } catch (_error) {
            if (jump !== mine) return;
            mine.error = true;
            paintDays();
        }
    }

    // ── 画：一行一句 ──

    function speakerName(role) {
        return role === 'user' ? htr('speakerUser', '你') : viewing || htr('speakerAssistant', '角色');
    }

    function renderRow(entry, follow, query, hit) {
        const hers = entry.role !== 'user';
        const text = el('p', { className: 'history-text' + (hers ? ' nk-voice' : '') });
        if (query) appendHighlightedText(text, entry, query);
        else text.textContent = String(entry.text || '');
        return el('article', {
            className: 'history-row ' + (hers ? 'is-her' : 'is-you') + (follow ? ' is-follow' : '') + (hit ? ' is-hit' : ''),
            'data-history-id': entry.id,
            'data-role': entry.role,
            'aria-current': hit ? 'true' : null,
            tabindex: '-1',
        }, [
            el('span', { className: 'history-name', textContent: follow ? '' : speakerName(entry.role) }),
            text,
            el('time', { className: 'history-time', title: fullTimeOf(entry), textContent: clockOf(entry) }),
        ]);
    }

    // 连着几句只写一次名字；找到的那一句自己带名字，它后面的重新写。隔了一夜的中间写上日子。
    function renderRows(entries, query, hitId) {
        const rows = el('div', { className: 'history-rows' });
        entries.forEach(function (entry, index) {
            const before = index > 0 ? entries[index - 1] : null;
            const overnight = Boolean(before) && dayKeyOf(before) !== dayKeyOf(entry);
            if (overnight) rows.append(el('p', { className: 'history-daybreak', textContent: dayLabel(dayKeyOf(entry)) }));
            const follow = Boolean(before) && !overnight && before.role === entry.role && before.id !== hitId && entry.id !== hitId;
            rows.append(renderRow(entry, follow, query, entry.id === hitId));
        });
        return rows;
    }

    function drawChapters(target, days) {
        if (!target.listEl.isConnected) {
            refs.dayScroll.replaceChildren(target.listEl, target.statusEl);
            refs.dayScroll.scrollTop = 0;
        }
        days.forEach(function (day) {
            const chapter = el('section', { className: 'history-chapter', 'data-day': day }, [
                el('header', { className: 'history-head' }, [el('h2', { textContent: dayLabel(day) })]),
                renderRows(sortRows(target.days.get(day)), '', null),
            ]);
            const chapters = Array.from(target.listEl.children);
            const old = chapters.find(function (node) { return node.dataset.day === day; });
            if (old) {
                old.replaceWith(chapter);
                return;
            }
            const next = chapters.find(function (node) { return compareDays(node.dataset.day, day) > 0; });
            target.listEl.insertBefore(chapter, next || null);
        });
    }

    // ── 画：按天读 ──

    // ready 有得看；loading 第一批还没来；empty 这一位一句都没有；nothing 有记录，但这个发言人没说过；
    // error 第一批就没读出来；limited 存储位置没就绪；none 还没选是哪一位。
    function dayState() {
        if (window.__nekoMemoryLimitedMode) return 'limited';
        if (!viewing) return 'none';
        if (feed.days.size) return 'ready';
        if (feed.error) return 'error';
        if (!feed.ended) return 'loading';
        return feed.role === 'all' ? 'empty' : 'nothing';
    }

    function renderNote(kind, message, action) {
        return el('div', {
            className: 'memory-stage-note is-' + kind,
            role: kind === 'error' ? 'alert' : 'status',
        }, [
            kind !== 'loading' ? null : el('span', { className: 'memory-stage-note-stars', 'aria-hidden': 'true' }, [
                el('i', { className: 'nk-star' }), el('i', { className: 'nk-star' }), el('i', { className: 'nk-star' }),
            ]),
            el('p', { className: 'memory-stage-note-text' + (kind === 'error' ? ' history-status-error' : ''), textContent: message }),
            action || null,
        ]);
    }

    function retryButton(onClick, small) {
        return el('button', {
            type: 'button',
            className: 'nk-btn nk-btn--secondary' + (small ? ' nk-btn--sm' : ''),
            onClick: onClick,
        }, [el('span', { textContent: tr('common.retry', '重试') })]);
    }

    function loadErrorText() {
        return htr('loadError', '历史对话没读出来，再试一次');
    }

    // 舞台正中要说的那一句；有日子可看时是 null。
    function dayNote(state) {
        if (jump && jump.error) {
            const failed = jump;
            return renderNote('error', loadErrorText(), retryButton(function () {
                if (failed.day) jumpToDay(failed.day, failed.options);
                else backToLatest();
            }));
        }
        if (missedDay) {
            return el('div', { className: 'history-missed', role: 'status' }, [
                el('h2', { textContent: dayLabel(missedDay) }),
                el('p', { textContent: dayRole === 'all' ? htr('dayNothing', '这一天没有聊过') : htr('empty', '没有找到符合条件的对话') }),
                link(htr('backToLatest', '回到最近'), backToLatest),
            ]);
        }
        if (state === 'ready') return null;
        if (state === 'empty') return renderEmpty();
        if (state === 'error') return renderNote('error', loadErrorText(), retryButton(readOn));
        if (state === 'nothing') return renderNote('none', htr('empty', '没有找到符合条件的对话'));
        if (state === 'limited') {
            return renderNote('limited', tr('memory.storageMemoryLimitedState',
                '当前存储位置还未就绪。请先完成存储位置选择、恢复或等待迁移完成，然后再查看记忆。'));
        }
        if (state === 'none') return renderNote('none', htr('selectCharacter', '选一位角色，就能翻以前的对话'));
        return renderNote('loading', feed.scanning ? htr('scanningMore', '还在往前找…') : tr('memory.loading', '加载中...'));
    }

    // 这一位一句都没有：说清楚，再给一条路。只剩历史的别的角色在这里能直接点过去。
    function renderEmpty() {
        const others = archiveOnlyNames().filter(function (name) { return name !== viewing; });
        const faceEl = el('span', { className: 'history-face', 'aria-hidden': 'true' }, [el('i', { className: 'nk-star' })]);
        showFace(faceEl);
        return el('div', { className: 'history-empty' }, [
            el('h2', { textContent: htr('emptyTitle', '还没有可以翻的旧对话') }),
            el('div', { className: 'history-empty-say' }, [
                faceEl,
                el('p', { className: 'nk-bubble', textContent: htr('emptySay', '我们聊过的话，过一阵会收到这里，随时来翻') }),
            ]),
            pageCharacter && pageCharacter !== viewing
                ? link(htr('backToCharacter', '回到{{name}}', { name: pageCharacter }), backToPageCharacter)
                : null,
            !others.length ? null : el('div', { className: 'history-others' }, [
                el('button', {
                    type: 'button',
                    className: 'history-link history-others-toggle',
                    'aria-expanded': othersOpen ? 'true' : 'false',
                    onClick: function () {
                        othersOpen = !othersOpen;
                        paintDays();
                    },
                }, [el('span', { textContent: htr('otherCharacters', '翻翻别的角色的') }), icon('caret', 'history-caret')]),
                !othersOpen ? null : el('ul', { className: 'history-others-list' }, others.map(function (name) {
                    return el('li', {}, [el('button', {
                        type: 'button',
                        className: 'nk-btn nk-btn--secondary nk-btn--sm',
                        onClick: function () { pickCharacter(name); },
                    }, [el('span', { textContent: name })])]);
                })),
            ]),
        ]);
    }

    function showFace(node) {
        if (face.name !== viewing) {
            face.name = viewing;
            face.url = '';
            const name = viewing;
            Promise.resolve(window.nekoMemoryHer.image(name)).then(function (url) {
                if (face.name !== name || !url) return;
                face.url = String(url);
                panelEl.querySelectorAll('.history-face').forEach(showFace);
            }).catch(function () {
                // 取不到图就留着那颗星，下次再问
                if (face.name === name) face.name = '';
            });
            return;
        }
        if (!face.url || node.querySelector('img')) return;
        const img = el('img', { alt: '', draggable: 'false' });
        img.addEventListener('load', function () { node.classList.add('has-image'); });
        img.src = face.url;
        node.append(img);
    }

    function paintDays({ revealCurrent = false } = {}) {
        if (!refs) return;
        const state = dayState();
        const shown = refs.dayScroll.firstElementChild;
        // 正要换一条新的来读，它的第一批还没到：屏上原来的先留着，淡一点
        const waiting = Boolean(shown) && (Boolean(jump && !jump.error) || (state === 'loading' && shown !== feed.listEl));
        refs.shell.setAttribute('data-history-state', waiting ? 'ready' : state);
        refs.dayStage.classList.toggle('is-waiting', waiting);
        if (!waiting) swapNote(dayNote(state));
        if (!waiting) {
            paintToc(revealCurrent);
            paintFeedStatus();
        }
        paintOther();
        if (openPop === 'calendar') paintCalendar();
    }

    function swapNote(note) {
        const hadFocus = refs.dayNote.contains(document.activeElement);
        const wasHidden = refs.dayScroll.hidden;
        refs.dayNote.hidden = !note;
        refs.dayScroll.hidden = Boolean(note);
        refs.dayNote.replaceChildren(...(note ? [note] : []));
        // 藏起来过的框，滚到哪由我们自己记着放回去
        if (wasHidden && !note && feed.top) refs.dayScroll.scrollTop = feed.top;
        if (!hadFocus) return;
        // 刚按的那颗按钮没了：焦点给换上来的按钮，没有就给这一块自己
        (refs.dayNote.querySelector('button') || (note ? refs.dayNote : refs.dayScroll)).focus({ preventScroll: true });
    }

    function paintFeedStatus() {
        const status = feed.statusEl;
        if (!feed.days.size) {
            status.replaceChildren();
            return;
        }
        if (feed.busy) {
            status.replaceChildren(el('p', {
                textContent: feed.scanning ? htr('scanningMore', '还在往前找…') : olderText(true),
            }));
        } else if (feed.error) {
            status.replaceChildren(el('div', { className: 'history-status-error', role: 'alert' }, [
                el('span', { textContent: loadErrorText() }), retryButton(readOn, true),
            ]));
        } else {
            status.replaceChildren(...(feed.ended ? [el('p', { textContent: htr('endOfHistory', '都在这里了') })] : []));
        }
    }

    function olderText(busy) {
        if (feed.order === 'asc') {
            return busy ? htr('readingLater', '正在往后翻…') : htr('readLater', '继续往后翻');
        }
        return busy ? htr('readingEarlier', '正在往前翻…') : htr('readEarlier', '继续往前翻');
    }

    // ── 画：日子的目录 ──

    function currentDayInView(list) {
        const current = list.querySelector('.history-day[aria-current="true"]');
        if (!current) return false;
        const box = list.getBoundingClientRect();
        const rect = current.getBoundingClientRect();
        // 翻页途中只在边缘露出一小截时，重绘不要把日期拉回来。
        const x = rect.left + rect.width / 2;
        const y = rect.top + rect.height / 2;
        return x > box.left && x < box.right && y > box.top && y < box.bottom;
    }

    function paintToc(revealCurrent) {
        const list = refs.toc;
        const holder = list.contains(document.activeElement) ? document.activeElement.closest('[data-toc]') : null;
        // 没写日子的那几句要翻到头才凑得齐，凑齐之前不列：列了也点不到
        const days = Array.from(new Set(Array.from(feed.days.keys()).concat(Array.from(feed.pending.keys()).filter(Boolean)))).sort(compareDays);
        const nodes = [];
        if (feed.from && days.length) {
            const latest = link(htr('backToLatest', '回到最近'), backToLatest, 'history-latest');
            latest.setAttribute('data-toc', 'latest');
            nodes.push(latest);
        }
        let month = '';
        days.forEach(function (day) {
            const opens = Boolean(day) && day.slice(0, 7) !== month;
            if (opens) {
                month = day.slice(0, 7);
                nodes.push(el('h3', { className: 'history-month', textContent: formatDay(day, { year: 'numeric', month: 'long' }) }));
            }
            nodes.push(renderTocDay(day, opens));
        });
        if (feed.started && !feed.ended) {
            nodes.push(el('button', {
                type: 'button',
                className: 'history-older',
                'data-toc': 'older',
                'aria-busy': feed.busy ? 'true' : 'false',
                onClick: function () { if (!feed.busy) readOn(); },
            }, [el('span', { textContent: olderText(feed.busy) }), icon('caret', 'history-caret')]));
        }
        // 同步来的日期可能插在当前日期之前。原来看得见就跟随，用户已翻远则保留位置。
        const follow = revealCurrent || currentDayInView(list);
        const top = list.scrollTop;
        const left = list.scrollLeft;
        list.replaceChildren(...nodes);
        if (list.scrollTop !== top) list.scrollTop = top;
        if (list.scrollLeft !== left) list.scrollLeft = left;
        const day = currentDay ?? (feed.days.size ? days[0] : null);
        markCurrentDay(day, { reveal: follow || day !== currentDay });
        if (!holder) return;
        const again = nodes.find(function (node) { return node.getAttribute('data-toc') === holder.getAttribute('data-toc'); });
        (again || nodes[nodes.length - 1] || list).focus({ preventScroll: true });
    }

    function renderTocDay(day, opensMonth) {
        // 还没取全的那一天先不写句数。存的先后和日子对不上的时候（feed.mixed），单独取全过的才算数：
        // 补取没成的那一天，手上的几句不是全部
        const whole = !feed.mixed || !day || feed.whole.has(day);
        const rows = whole ? feed.days.get(day) : null;
        const count = rows ? String(rows.length) : '';
        return el('button', {
            type: 'button',
            className: 'history-day' + (opensMonth ? ' is-month' : ''),
            'data-toc': 'day:' + day,
            'data-day': day,
            'aria-label': dayLabel(day) + (rows ? ' · ' + htr('lineCount', '{{count}} 句', { count: rows.length }) : ''),
            onClick: function () {
                // 更换筛选条件后，首批数据到达前仍展示旧目录，不能用它改变新列表的选中日。
                if (!feed.days.has(day) && !feed.pending.has(day)) return;
                stopJump();
                missedDay = '';
                // 先选中点到的日期，避免补取记录时重绘目录误选第一天并切换声纹。
                currentDay = day;
                paintDays({ revealCurrent: true });
                goToDay(day, null, true);
            },
        }, [
            el('span', { className: 'history-day-name', textContent: day ? formatDay(day, { day: 'numeric' }) : dayLabel('') }),
            // 窄窗口里目录横成一行，没有月份的标题：每个月的第一天带着月份写
            opensMonth ? el('span', { className: 'history-day-full', textContent: formatDay(day, { month: 'short', day: 'numeric' }) }) : null,
            day ? el('span', { className: 'history-day-week', textContent: formatDay(day, { weekday: 'short' }).trim() }) : null,
            el('span', { className: 'history-day-count', textContent: count }),
        ]);
    }

    // 仅传日期和记录标识，不复制消息正文。
    function syncOrbitDay() {
        const inHistory = activeTab === 'history';
        const day = inHistory ? (currentDay ?? '') : '';
        const rows = inHistory && feed && feed.days.get(currentDay);
        window.dispatchEvent(new CustomEvent('neko:memory-orbit-day', {
            detail: { inHistory, day, ids: rows ? rows.map(entry => entry.id) : [] },
        }));
    }

    function markCurrentDay(day, { reveal = true } = {}) {
        currentDay = missedDay ? null : day;
        let current = null;
        refs.toc.querySelectorAll('.history-day').forEach(function (node) {
            const on = node.dataset.day === currentDay;
            if (on) node.setAttribute('aria-current', 'true');
            else node.removeAttribute('aria-current');
            if (on) current = node;
        });
        if (current && reveal) revealIn(refs.toc, current);
        if (activeTab === 'history') syncOrbitDay();
    }

    // 只滚这个框自己，不带着外面一起滚
    function revealIn(scroller, node) {
        const box = scroller.getBoundingClientRect();
        const rect = node.getBoundingClientRect();
        if (rect.top < box.top) scroller.scrollTop -= box.top - rect.top;
        else if (rect.bottom > box.bottom) scroller.scrollTop += rect.bottom - box.bottom;
        // 横着的目录右端有一截淡出，别停在那底下
        const fade = scroller.scrollWidth > scroller.clientWidth ? 28 : 0;
        if (rect.left < box.left) scroller.scrollLeft -= box.left - rect.left;
        else if (rect.right > box.right - fade) scroller.scrollLeft += rect.right - box.right + fade;
    }

    // 滚到某一天（rowId：那一天里的某一句）。是我们自己滚的这一段路上，目录上标着的不跟着一路跑过去。
    function goToDay(day, rowId, smooth) {
        const chapter = Array.from(feed.listEl.children).find(function (node) { return node.dataset.day === day; });
        if (!chapter) {
            // 目录最底下那天还没取全：先记着要去，取全了再过去
            if (feed.pending.has(day)) {
                feed.dayBeforeJump = dayAtScrollPosition();
                feed.wanted = day;
                feed.spyHeld = true;
                // 主动选日也可以重试，自动预取仍在失败时暂停。
                readOn();
            }
            return;
        }
        // 到了：先前点过、还在等着取全的那一天不再作数，别等它来了又把人带走
        feed.wanted = '';
        const row = rowId ? chapter.querySelector('[data-history-id="' + rowId + '"]') : null;
        const scroller = refs.dayScroll;
        const gap = row ? Math.max(0, (scroller.clientHeight - row.offsetHeight) / 3) : 20;
        const top = scroller.scrollTop + (row || chapter).getBoundingClientRect().top - scroller.getBoundingClientRect().top - gap;
        feed.spyHeld = true;
        markCurrentDay(day);
        scroller.scrollTo({ top: top, behavior: smooth && !prefersReducedMotion() ? 'smooth' : 'instant' });
        if (!row) return;
        row.classList.add('is-found');
        row.focus({ preventScroll: true });
    }

    function dayAtScrollPosition() {
        const line = refs.dayScroll.getBoundingClientRect().top + 72;
        let current = feed.listEl.firstElementChild;
        for (const chapter of feed.listEl.children) {
            if (chapter.getBoundingClientRect().top > line) break;
            current = chapter;
        }
        return current ? current.dataset.day : null;
    }

    function onDayScroll() {
        if (!refs.dayScroll.clientHeight) return;
        feed.top = refs.dayScroll.scrollTop;
        if (!feed.spyHeld) {
            const day = dayAtScrollPosition();
            if (day !== null && day !== currentDay) markCurrentDay(day);
        }
        readOnIfNear();
    }

    // 翻的是别人的：页头还是原来那一位，这里写清楚，一步就能回去。
    function paintOther() {
        const away = Boolean(viewing && pageCharacter && viewing !== pageCharacter);
        refs.other.hidden = !away;
        if (!away) return;
        // 名字要单独一个样子，所以先拿一个记号占着它的位置，再从那里切开
        const pieces = htr('viewingOther', '现在翻的是 {{name}} 的', { name: '\u0001' }).split('\u0001');
        // 每翻回来一批日子都会走到这里：要写的没变就不重画，键盘正停在「回到」那一颗上
        const back = htr('backToCharacter', '回到{{name}}', { name: pageCharacter });
        const said = JSON.stringify([viewing, pieces, back]);
        if (refs.otherSaid === said) return;
        refs.otherSaid = said;
        refs.other.replaceChildren(
            el('span', {}, [
                el('span', { className: 'history-other-word', textContent: pieces[0] }),
                el('b', { textContent: viewing }),
                el('span', { className: 'history-other-word', textContent: pieces[1] || '' }),
            ]),
            link(back, backToPageCharacter)
        );
    }

    // ── 找 ──

    function startSearch(query, role) {
        stopSearch();
        closePop(false);
        finding = false;
        search = {
            query: query,
            role: role || dayRole,
            entries: [],
            seen: new Set(),
            cursor: null,
            started: false,
            ended: false,
            busy: false,
            scanning: false,
            error: false,
            controller: null,
            selectedId: null,
            context: null,
        };
        refs.hits.replaceChildren();
        refs.hits.scrollTop = 0;
        refs.contextRows.replaceChildren();
        paintSearch();
        moreHits();
    }

    function stopSearch() {
        if (!search) return;
        if (search.controller) search.controller.abort();
        if (search.context && search.context.controller) search.context.controller.abort();
        search.controller = null;
        search.busy = false;
        search.scanning = false;
    }

    async function moreHits() {
        const target = search;
        if (!target || target.busy || target.ended || !canRead()) return;
        const controller = new AbortController();
        target.controller = controller;
        target.busy = true;
        target.error = false;
        paintResults();
        try {
            let fresh = 0;
            while (!fresh && !target.ended) {
                const page = await ask({
                    character: viewing, q: target.query, role: target.role, order: prefs.order, limit: HIT_PAGE_LIMIT, cursor: target.cursor,
                }, controller.signal);
                target.started = true;
                target.cursor = page.cursor;
                target.ended = page.cursor === null;
                page.rows.forEach(function (entry) {
                    if (target.seen.has(entry.id)) return;
                    target.seen.add(entry.id);
                    target.entries.push(entry);
                    refs.hits.append(renderHit(entry));
                    fresh += 1;
                });
                // 一段扫完一句都没有、后面还有：接着扫，扫到有为止
                target.scanning = !page.rows.length && !target.ended;
                paintResults();
                if (target.scanning) await pause(RESCAN_MS, controller.signal);
            }
        } catch (_error) {
            if (controller.signal.aborted || target !== search) return;
            target.error = true;
        }
        target.controller = null;
        target.busy = false;
        target.scanning = false;
        if (!target.error && target.selectedId === null && target.entries.length) selectHit(target.entries[0].id);
        paintSearch();
        if (!target.error) moreHitsIfNear();
    }

    function moreHitsIfNear() {
        if (!search || search.busy || search.ended || search.error) return;
        const scroller = refs.hits;
        if (!search.started || (scroller.clientHeight
                && scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight <= PREFETCH_PX)) moreHits();
    }

    function renderHit(entry) {
        const hers = entry.role !== 'user';
        const text = el('span', { className: 'history-hit-text' + (hers ? ' nk-voice' : '') });
        appendHighlightedText(text, entry, search.query, true);
        return el('li', { 'data-hit-id': entry.id }, [
            el('button', {
                type: 'button',
                className: 'history-hit',
                onClick: function () { selectHit(entry.id, true); },
                onKeydown: function (event) {
                    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
                    event.preventDefault();
                    const buttons = Array.from(refs.hits.querySelectorAll('.history-hit')).filter(function (button) { return button.offsetParent; });
                    const next = buttons[buttons.indexOf(event.currentTarget) + (event.key === 'ArrowDown' ? 1 : -1)];
                    if (next) next.focus();
                },
            }, [
                el('span', { className: 'history-hit-meta' }, [
                    el('span', { textContent: dayLabel(dayKeyOf(entry)) }),
                    el('span', { textContent: speakerName(entry.role) }),
                ]),
                text,
            ]),
        ]);
    }

    // 换一条只换右边：左边的清单不动。新的前后文到之前，原来那一段先留着。
    async function selectHit(id, picked) {
        const target = search;
        if (!target || !canRead()) return;
        if (target.context && target.context.controller) target.context.controller.abort();
        const entry = target.entries.find(function (item) { return item.id === id; });
        const context = { entry: entry, rows: null, error: false, controller: new AbortController() };
        target.selectedId = id;
        target.context = context;
        refs.hits.querySelectorAll('li').forEach(function (item) {
            const on = item.getAttribute('data-hit-id') === String(id);
            item.classList.toggle('is-open', on);
            if (on) item.firstElementChild.setAttribute('aria-current', 'true');
            else item.firstElementChild.removeAttribute('aria-current');
        });
        paintSearch();
        paintContext();
        // 窄窗口里点开的那一行换成了前后文：焦点跟着进去，不掉到页面上
        if (picked && isNarrow()) refs.context.focus({ preventScroll: true });
        try {
            const page = await ask({ character: viewing, anchor: id, q: target.query }, context.controller.signal);
            context.rows = page.rows;
        } catch (_error) {
            if (context.controller.signal.aborted) return;
            context.error = true;
        }
        context.controller = null;
        if (target !== search || target.context !== context) return;
        paintContext();
        if (picked && isNarrow()) revealIn(refs.hits, refs.context);
    }

    // 窄窗口里前后文摆在清单中间：只留挨着的几句，下一条结果还看得见；要看更多有「读这一整天」
    function contextAround(context) {
        if (!isNarrow()) return context.rows;
        const at = context.rows.findIndex(function (row) { return row.id === context.entry.id; });
        return context.rows.slice(Math.max(0, at - 1), at + 3);
    }

    function paintContext() {
        const context = search && search.context;
        if (!context) return;
        const day = dayKeyOf(context.entry);
        const waiting = !context.rows && !context.error;
        // 第一条还没读出来过：没有原来那一段可留，先摆三颗星
        const keepOld = waiting && refs.contextRows.childElementCount > 0;
        refs.context.classList.toggle('is-waiting', keepOld);
        // 屏上还是上一条的那一天，点下去去的却是新点的这一条的：对上了再让点
        refs.contextWhole.disabled = keepOld;
        if (!keepOld) {
            refs.contextDay.textContent = dayLabel(day);
            refs.contextWhole.hidden = !day;
            refs.contextRows.replaceChildren(waiting
                ? renderNote('loading', tr('memory.loading', '加载中...'))
                : context.error
                    ? renderNote('error', htr('contextError', '前后文没读出来，再试一次'), retryButton(function () { selectHit(context.entry.id, true); }, true))
                    : renderRows(contextAround(context), search.query, context.entry.id));
        }
        placeContext();
        if (keepOld || !context.rows || isNarrow()) return;
        // 找到的那一句停在舞台中间偏上
        const hit = refs.contextRows.querySelector('.is-hit');
        if (!hit) return;
        const scroller = refs.hitScroll;
        scroller.scrollTop += hit.getBoundingClientRect().top - scroller.getBoundingClientRect().top
            - Math.max(0, (scroller.clientHeight - hit.offsetHeight) / 3);
    }

    // 前后文摆在哪：宽窗口在右边的舞台上；窄窗口只有一栏，摆在点中的那一条底下。
    function placeContext() {
        const item = search && isNarrow()
            ? Array.from(refs.hits.children).find(function (node) { return node.getAttribute('data-hit-id') === String(search.selectedId); })
            : null;
        const home = item || refs.hitScroll;
        if (refs.context.parentNode !== home) home.append(refs.context);
    }

    function paintResults() {
        if (!search) return;
        const count = search.entries.length;
        refs.hitCount.textContent = !count ? '' : search.ended
            ? htr('lineCount', '{{count}} 句', { count: count })
            : htr('lineCountSoFar', '先找到 {{count}} 句', { count: count });
        refs.hits.hidden = !count;
        const status = refs.hitStatus;
        if (search.busy) {
            status.replaceChildren(el('p', {
                textContent: search.scanning ? htr('scanningMore', '还在往前找…') : htr('searching', '正在找…'),
            }));
        } else if (search.error) {
            status.replaceChildren(el('div', { className: 'history-status-error', role: 'alert' }, [
                el('span', { textContent: loadErrorText() }), retryButton(moreHits, true),
            ]));
        } else if (search.ended && !count) {
            status.replaceChildren(el('div', { className: 'history-nothing' }, [
                el('i', { className: 'nk-star', 'aria-hidden': 'true' }),
                el('p', { textContent: htr('noHits', '没有搜到「{{query}}」', { query: search.query }) }),
                el('p', { textContent: htr('noHitsHint', '换个短一点的词再试试') }),
            ]));
        } else {
            status.replaceChildren();
        }
    }

    function paintWho() {
        const roles = [['all', htr('speakerAll', '全部')], ['user', speakerName('user')], ['assistant', speakerName('assistant')]];
        const hadFocus = refs.who.contains(document.activeElement);
        refs.who.replaceChildren(...roles.map(function (pair, index) {
            const on = search.role === pair[0];
            return el('button', {
                type: 'button',
                role: 'radio',
                'aria-checked': on ? 'true' : 'false',
                'data-role': pair[0],
                tabindex: on ? '0' : '-1',
                onClick: function () { if (!on) startSearch(search.query, pair[0]); },
                onKeydown: function (event) {
                    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
                    if (!step) return;
                    event.preventDefault();
                    startSearch(search.query, roles[(index + step + roles.length) % roles.length][0]);
                },
            }, [el('span', { textContent: pair[1] })]);
        }));
        if (hadFocus) refs.who.querySelector('[aria-checked="true"]').focus();
    }

    function paintSearch() {
        if (!refs) return;
        const searching = Boolean(search);
        refs.shell.classList.toggle('is-searching', searching);
        refs.shell.classList.toggle('is-finding', finding && !searching);
        refs.byDay.hidden = searching;
        refs.foot.hidden = searching;
        refs.results.hidden = !searching;
        // 一条都没点中（还在找、没搜到）时，右边还是原来按天读的那一段
        const showHit = searching && search.selectedId !== null;
        const dayWasHidden = refs.dayStage.hidden;
        refs.hitStage.hidden = !showHit;
        refs.dayStage.hidden = showHit;
        if (dayWasHidden && !showHit && feed && feed.top) refs.dayScroll.scrollTop = feed.top;
        refs.clearBtn.hidden = !refs.searchInput.value && !searching;
        syncMenu();
        if (!searching) return;
        paintWho();
        paintResults();
    }

    // 清掉搜索，回到原来读到的地方
    function leaveSearch() {
        stopSearch();
        search = null;
        finding = false;
        refs.searchInput.value = '';
        // 前后文先搬回舞台那边，再清空清单：窄窗口里它就摆在清单中间
        refs.contextRows.replaceChildren();
        refs.hitScroll.append(refs.context);
        refs.hits.replaceChildren();
        paintSearch();
        if (feed.top && refs.dayScroll.scrollTop !== feed.top) refs.dayScroll.scrollTop = feed.top;
        // 找的这一会儿换过排序、换过人：原来那一条已经不作数了
        if (feed.order !== prefs.order || feed.role !== dayRole) startFeed(false);
        else readOnIfNear();
    }

    function readThatDay() {
        if (!search || !search.context) return;
        const entry = search.context.entry;
        leaveSearch();
        // 「一整天」就是两个人的话都在，不管平时只看谁的
        jumpToDay(dayKeyOf(entry), { rowId: entry.id, role: 'all' });
    }

    // ── 收进一颗按钮里的几样、小月历 ──

    function popOf(name) {
        return name === 'menu' ? { box: refs.menu, trigger: refs.moreBtn } : { box: refs.calendar, trigger: refs.jumpBtn };
    }

    function showPop(name) {
        if (openPop) closePop(false);
        openPop = name;
        const pop = popOf(name);
        if (name === 'menu') {
            syncMenu();
        } else {
            const today = keyOfDate(new Date());
            calendarFocus = currentDay && currentDay < today ? currentDay : today;
            calendarMonth = monthOf(calendarFocus);
            paintCalendar();
        }
        pop.box.hidden = false;
        pop.trigger.setAttribute('aria-expanded', 'true');
        if (name === 'calendar') focusCalendarDay();
    }

    function closePop(returnFocus) {
        if (!openPop) return;
        const pop = popOf(openPop);
        openPop = '';
        // 藏起来之前先把焦点接走，不然它掉到页面上
        const inside = pop.box.contains(document.activeElement);
        pop.box.hidden = true;
        pop.trigger.setAttribute('aria-expanded', 'false');
        if (returnFocus || inside) pop.trigger.focus({ preventScroll: true });
    }

    function isPopElsewhere(target) {
        if (!openPop || !(target instanceof Element)) return false;
        const pop = popOf(openPop);
        // 下拉的选项列表挂在页面最外层，点它不算点了别处
        return !pop.box.contains(target) && !pop.trigger.contains(target) && !target.closest('.nk-select__menu');
    }

    function buildMenu() {
        const UI = window.NekoUI;
        const row = function (label, control, id) {
            control.id = id;
            // 读屏念「发言人，全部」：名字后面带上它自己写着的那个值
            control.setAttribute('aria-labelledby', id + '-name ' + id);
            return el('div', { className: 'history-menu-row' }, [
                el('span', { id: id + '-name', className: 'history-menu-name', textContent: label }),
                control,
            ]);
        };
        refs.roleSelect = UI.createSelect({ options: [], value: dayRole, onChange: function (value) {
            dayRole = value;
            startFeed(true);
        } });
        refs.orderSelect = UI.createSelect({ options: [], value: prefs.order, onChange: function (value) {
            prefs.order = value === 'asc' ? 'asc' : 'desc';
            savePrefs();
            if (search) startSearch(search.query, search.role);
            else startFeed(true);
        } });
        refs.timeSwitch = UI.createSwitch({ checked: prefs.times, onChange: function (checked) {
            prefs.times = checked;
            savePrefs();
            refs.shell.setAttribute('data-history-times', prefs.times ? 'on' : 'off');
        } });
        refs.characterSelect = UI.createSelect({ options: [], value: viewing, onChange: pickCharacter });
        refs.roleRow = row(htr('speakerLabel', '发言人'), refs.roleSelect.element, 'memory-history-role-select');
        refs.characterRow = row(htr('whose', '看谁的'), refs.characterSelect.element, 'memory-history-character-select');
        refs.menu.replaceChildren(
            refs.roleRow,
            row(htr('orderLabel', '排序'), refs.orderSelect.element, 'memory-history-order-select'),
            row(htr('showTime', '显示时间'), refs.timeSwitch.element, 'memory-history-show-time-checkbox'),
            refs.characterRow,
            el('p', { className: 'history-menu-note', textContent: htr('savedOnlyNote', '刚聊完的要过一阵才会收进来') })
        );
    }

    // 每来一批结果都会走到这里。选项没变就不重设：重设会收起正打开着的列表，键盘停在里面的位置也跟着没了
    const shownOptions = new WeakMap();
    function setOptions(select, options, value) {
        const signature = JSON.stringify(options);
        if (shownOptions.get(select) !== signature) {
            shownOptions.set(select, signature);
            select.setOptions(options.map(function (pair) { return { value: pair[0], label: pair[1] }; }));
        }
        select.setValue(value);
    }

    function syncMenu() {
        if (!refs || !refs.roleSelect) return;
        setOptions(refs.roleSelect, [
            ['all', htr('speakerAll', '全部')], ['user', speakerName('user')], ['assistant', speakerName('assistant')],
        ], dayRole);
        setOptions(refs.orderSelect, [
            ['desc', htr('orderNewest', '最新在前')], ['asc', htr('orderOldest', '最早在前')],
        ], prefs.order);
        // 找的时候发言人露在结果顶上，这里就不再放一份
        refs.roleRow.hidden = Boolean(search);
        // 页头选着的那一位，加上只剩历史、页头里选不到的几位。没有这样的角色就不出这一行
        const names = archiveOnlyNames();
        if (pageCharacter) names.unshift(pageCharacter);
        if (viewing && !names.includes(viewing)) names.unshift(viewing);
        setOptions(refs.characterSelect, names.map(function (name) { return [name, name]; }), viewing);
        refs.characterRow.hidden = names.length < 2;
    }

    function monthOf(key) {
        const date = dateOfKey(key);
        return new Date(date.getFullYear(), date.getMonth(), 1);
    }

    function paintCalendar() {
        const today = keyOfDate(new Date());
        const year = calendarMonth.getFullYear();
        const month = calendarMonth.getMonth();
        const lead = (calendarMonth.getDay() + 6) % 7;
        const nextMonth = new Date(year, month + 1, 1);
        refs.calendarTitle.textContent = formatDay(keyOfDate(calendarMonth), { year: 'numeric', month: 'long' });
        const onNext = document.activeElement === refs.calendarNext;
        refs.calendarNext.disabled = keyOfDate(nextMonth) > today;
        const cells = [];
        // 总是六行：翻月份时小月历不忽高忽低，手底下的那颗箭头不挪地方
        for (let index = 0; index < 42; index += 1) {
            const date = new Date(year, month, 1 - lead + index);
            const key = keyOfDate(date);
            if (date.getMonth() !== month) {
                cells.push(el('span', { className: 'history-cal-day is-out', 'aria-hidden': 'true', textContent: date.getDate() }));
                continue;
            }
            const now = key === currentDay;
            const known = visitedDays.has(key);
            cells.push(el('button', {
                type: 'button',
                className: 'history-cal-day' + (known ? ' is-known' : '') + (now ? ' is-now' : ''),
                'data-date': key,
                'aria-label': dayLabel(key) + (known ? ' · ' + htr('knownDays', '翻到过的日子') : ''),
                'aria-current': now ? 'date' : null,
                disabled: key > today,
                tabindex: key === calendarFocus ? '0' : '-1',
                textContent: date.getDate(),
                onClick: function () { jumpToDay(key); },
            }));
        }
        const hadFocus = refs.calendarGrid.contains(document.activeElement);
        refs.calendarGrid.replaceChildren(...cells);
        // 翻到这个月就到头了，「下个月」点不动了：焦点别跟着丢
        if (hadFocus || (onNext && refs.calendarNext.disabled)) focusCalendarDay();
    }

    function focusCalendarDay() {
        const day = refs.calendarGrid.querySelector('[data-date="' + calendarFocus + '"]');
        if (day) day.focus({ preventScroll: true });
    }

    // 键盘：方向键走一天、一周，Home / End 到这一周的两头，PageUp / PageDown 换月。走不到未来。
    function moveCalendar(event) {
        const at = dateOfKey(calendarFocus);
        const weekday = (at.getDay() + 6) % 7;
        const days = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7, Home: -weekday, End: 6 - weekday }[event.key];
        const months = { PageUp: -1, PageDown: 1 }[event.key];
        if (days === undefined && months === undefined) return;
        event.preventDefault();
        if (months) {
            // 31 号翻到只有 30 天的月份：停在那个月的最后一天，不溢到下个月去
            const last = new Date(at.getFullYear(), at.getMonth() + months + 1, 0).getDate();
            at.setMonth(at.getMonth() + months, Math.min(at.getDate(), last));
        } else {
            at.setDate(at.getDate() + days);
        }
        const today = keyOfDate(new Date());
        const key = keyOfDate(at);
        calendarFocus = key > today ? today : key;
        calendarMonth = monthOf(calendarFocus);
        paintCalendar();
        focusCalendarDay();
    }

    function turnCalendar(months) {
        calendarMonth = new Date(calendarMonth.getFullYear(), calendarMonth.getMonth() + months, 1);
        // 键盘从这里走进格子时，落在这个月里的某一天上
        const today = keyOfDate(new Date());
        const first = keyOfDate(calendarMonth);
        calendarFocus = first.slice(0, 7) === today.slice(0, 7) ? today : first;
        paintCalendar();
    }

    // ── 角色 ──

    function pageNames() {
        return Array.from(document.querySelectorAll('#memory-file-list .cat-btn[data-catname]')).map(function (button) {
            return button.getAttribute('data-catname');
        });
    }

    // 只剩历史的：有归档、没有近期文件，页头的角色列表里没有它
    function archiveOnlyNames() {
        const known = new Set(pageNames().concat(pageCharacter || []));
        return archiveCharacters.filter(function (name) { return !known.has(name); });
    }

    function pickCharacter(name) {
        const picked = String(name || '').trim();
        if (!picked || picked === viewing) return;
        userPickedCharacter = picked !== pageCharacter;
        const hadFocus = panelEl.contains(document.activeElement);
        closePop(false);
        setViewing(picked);
        if (hadFocus && !panelEl.contains(document.activeElement)) refs.dayStage.focus({ preventScroll: true });
    }

    function backToPageCharacter() {
        pickCharacter(pageCharacter);
    }

    // 换一位来翻：上一位的话、日子、没回来的请求，一样都不留。正找着的词留着，接着在这一位里找。
    function setViewing(name) {
        viewing = name;
        visitedDays = new Set();
        othersOpen = false;
        closePop(false);
        const query = search ? search.query : '';
        stopSearch();
        search = null;
        startFeed(false);
        if (query && name) startSearch(query);
        else leaveSearch();
        syncMenu();
    }

    async function loadHistoryCharacters() {
        if (activeTab !== 'history' || !storageReady || window.__nekoMemoryLimitedMode || charactersController) return;
        const now = Date.now();
        if (now < charactersThrottleUntil || (charactersLoadedAt && now - charactersLoadedAt < CHARACTERS_TTL_MS)) return;
        const controller = new AbortController();
        charactersController = controller;
        try {
            const resp = await fetch('/api/chat-history/characters', {
                signal: controller.signal, cache: 'no-store', credentials: 'same-origin',
            });
            const data = resp.ok ? await resp.json() : null;
            if (controller.signal.aborted) return;
            if (!data || !Array.isArray(data.characters)) throw new Error('history_characters');
            archiveCharacters = data.characters.map(function (name) { return String(name || '').trim(); }).filter(Boolean);
            charactersLoadedAt = Date.now();
            syncMenu();
            if (!viewing) pickDefaultCharacter('');
            else if (dayState() === 'empty') paintDays();
        } catch (_error) {
            if (controller.signal.aborted) return;
            // 名单没取到：页头里的角色照样能看，过一会儿再取
            charactersThrottleUntil = Date.now() + CHARACTERS_THROTTLE_MS;
        } finally {
            if (charactersController === controller) charactersController = null;
        }
    }

    // 页头还没选出是哪一位：有「当前角色」就看它，没有就看名单里的第一位
    function pickDefaultCharacter(preferredName) {
        const names = pageNames().concat(archiveCharacters);
        if (viewing || !names.length) return;
        const preferred = String(preferredName || window.__nekoMemoryCurrentCatName || '').trim();
        setViewing(names.includes(preferred) ? preferred : names[0]);
    }

    function handleCharacterSelected(name, autoSelect) {
        if (!window.__nekoMemoryLimitedMode) storageReady = true;
        pageCharacter = name;
        // 页面自己替人选的那一下，不把人已经选好的换掉
        if (autoSelect && userPickedCharacter) {
            syncMenu();
            paintOther();
            return;
        }
        if (!autoSelect) userPickedCharacter = false;
        if (name === viewing) {
            syncMenu();
            paintOther();
            resume();
            return;
        }
        setViewing(name);
    }

    // 后台同步也会恢复读取，只有重新进入历史页时才主动定位当前日期。
    function resume({ revealCurrent = false } = {}) {
        if (!canRead()) return;
        if (!search) {
            paintDays({ revealCurrent });
            readOnIfNear();
            return;
        }
        if (!search.ended && !search.entries.length) moreHits();
        else {
            if (search.context && !search.context.rows && !search.context.error) selectHit(search.selectedId);
            moreHitsIfNear();
        }
    }

    function handleTabChanged(tab) {
        const wasHistory = activeTab === 'history';
        activeTab = tab;
        if (wasHistory || tab === 'history') syncOrbitDay();
        if (tab === 'history') {
            loadHistoryCharacters();
            resume({ revealCurrent: !wasHistory });
            return;
        }
        // 走开了：在路上的都作废，晚到的不往一块看不见的地方画
        closePop(false);
        stopJump();
        stopFeed();
        stopSearch();
    }

    function handleLimited() {
        storageReady = false;
        if (charactersController) charactersController.abort();
        charactersController = null;
        archiveCharacters = [];
        charactersLoadedAt = 0;
        charactersThrottleUntil = 0;
        userPickedCharacter = false;
        pageCharacter = '';
        setViewing('');
    }

    // ── 搭起来 ──

    function mountShell() {
        const searchInput = el('input', {
            type: 'search',
            id: 'memory-history-search-input',
            maxlength: '200',
            autocomplete: 'off',
            onInput: function () {
                refs.clearBtn.hidden = !searchInput.value && !search;
                // 把字删光就是不找了
                if (!searchInput.value && search) leaveSearch();
            },
        });
        const searchBtn = el('button', { type: 'submit', id: 'memory-history-search-btn', className: 'history-go' }, [icon('search')]);
        const clearBtn = el('button', {
            type: 'button',
            id: 'memory-history-clear-search-btn',
            className: 'history-go history-wipe',
            hidden: true,
            onClick: function () {
                leaveSearch();
                // 窄窗口里搜索框跟着收起来了：焦点给留下的那颗放大镜
                (searchInput.offsetParent ? searchInput : searchBtn).focus({ preventScroll: true });
            },
        }, [icon('close')]);
        const form = el('form', {
            className: 'history-search',
            role: 'search',
            onSubmit: function (event) {
                event.preventDefault();
                // 窄窗口里搜索框平时收成一颗放大镜：点它先把框露出来
                if (!searchInput.offsetParent) {
                    finding = true;
                    paintSearch();
                    searchInput.focus();
                    return;
                }
                const query = searchInput.value.trim();
                if (query) startSearch(query, search ? search.role : dayRole);
                else leaveSearch();
            },
        }, [el('div', { className: 'nk-field nk-field--row history-field' }, [searchBtn, searchInput, clearBtn])]);
        form.addEventListener('focusout', function (event) {
            if (!finding || search || searchInput.value || form.contains(event.relatedTarget)) return;
            finding = false;
            paintSearch();
        });
        const moreBtn = el('button', {
            type: 'button',
            id: 'memory-history-more-btn',
            className: 'nk-iconbtn nk-iconbtn--sm history-more',
            'aria-expanded': 'false',
            'aria-controls': 'memory-history-menu',
            onClick: function () {
                if (openPop === 'menu') closePop(true);
                else showPop('menu');
            },
        }, [icon('sliders')]);
        const menu = el('div', { id: 'memory-history-menu', className: 'history-pop history-menu', role: 'dialog', hidden: true });

        const toc = el('nav', { id: 'memory-history-toc', className: 'history-toc', tabindex: '-1' });
        const jumpBtn = el('button', {
            type: 'button',
            id: 'memory-history-jump-btn',
            className: 'nk-btn nk-btn--secondary nk-btn--sm history-jump',
            'aria-expanded': 'false',
            'aria-controls': 'memory-history-calendar',
            onClick: function () {
                if (openPop === 'calendar') closePop(true);
                else showPop('calendar');
            },
        }, [icon('calendar'), el('span')]);
        const calendarPrev = el('button', { type: 'button', className: 'history-cal-step', onClick: function () { turnCalendar(-1); } }, [icon('left')]);
        const calendarNext = el('button', { type: 'button', className: 'history-cal-step', onClick: function () { turnCalendar(1); } }, [icon('right')]);
        const calendarTitle = el('b', { 'aria-live': 'polite' });
        const calendarWeek = el('div', { className: 'history-cal-week', 'aria-hidden': 'true' });
        const calendarGrid = el('div', { className: 'history-cal-grid', onKeydown: moveCalendar });
        const calendarKey = el('span', { className: 'history-cal-key' });
        const calendarLatest = link('', backToLatest);
        const calendar = el('div', { id: 'memory-history-calendar', className: 'history-pop history-cal', role: 'dialog', hidden: true }, [
            el('header', { className: 'history-cal-head' }, [calendarPrev, calendarTitle, calendarNext]),
            calendarWeek,
            calendarGrid,
            el('footer', { className: 'history-cal-foot' }, [calendarKey, calendarLatest]),
        ]);

        const hitCount = el('b', { 'aria-live': 'polite' });
        const who = el('div', { className: 'history-who', role: 'radiogroup' });
        const hits = el('ol', { id: 'memory-history-hits', className: 'history-hits' });
        const hitStatus = el('div', { className: 'history-status', 'aria-live': 'polite' });
        const results = el('div', { id: 'memory-history-results', className: 'history-results', hidden: true }, [
            el('div', { className: 'history-results-head' }, [hitCount, who]),
            hits,
            hitStatus,
        ]);

        const other = el('p', { id: 'memory-history-other', className: 'history-other', hidden: true });
        function stepDays(direction) {
            return el('button', {
                type: 'button', className: 'orbit-step',
                onClick: function () {
                    toc.scrollBy({ left: direction * Math.max(120, toc.clientWidth - 80),
                        behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' });
                },
            }, [icon(direction < 0 ? 'left' : 'right')]);
        }
        const prevDays = stepDays(-1);
        const nextDays = stepDays(1);
        const byDay = el('div', { className: 'history-by-day' }, [other, prevDays, toc, nextDays]);
        const foot = el('div', { className: 'history-foot' }, [jumpBtn, calendar]);

        const dayScroll = el('div', { id: 'memory-history-items', className: 'history-scroll', tabindex: '0', role: 'region' });
        const dayNoteEl = el('div', { id: 'memory-history-note', className: 'history-note', tabindex: '-1', hidden: true });
        const dayStage = el('section', { className: 'history-stage', tabindex: '-1' }, [dayScroll, dayNoteEl]);

        const contextDay = el('h2');
        const contextWhole = link('', readThatDay);
        contextWhole.id = 'memory-history-whole-day-btn';
        const contextRows = el('div', { className: 'history-context-rows' });
        const context = el('section', { id: 'memory-history-context-items', className: 'history-chapter history-context', tabindex: '-1' }, [
            el('header', { className: 'history-head' }, [contextDay, contextWhole]),
            contextRows,
        ]);
        const hitScroll = el('div', { className: 'history-scroll history-hit-scroll', tabindex: '0', role: 'region' }, [context]);
        const hitStage = el('section', { className: 'history-stage', hidden: true }, [hitScroll]);

        const shell = el('div', {
            className: 'history-shell',
            'data-history-state': 'loading',
            'data-history-times': prefs.times ? 'on' : 'off',
        }, [
            el('aside', { className: 'history-side' }, [
                el('div', { className: 'history-find' }, [form, moreBtn, menu]),
                byDay,
                results,
                foot,
            ]),
            dayStage,
            hitStage,
        ]);
        refs = {
            shell, searchInput, searchBtn, clearBtn, moreBtn, menu, other, toc, byDay, prevDays, nextDays, foot, jumpBtn,
            calendar, calendarPrev, calendarNext, calendarTitle, calendarWeek, calendarGrid, calendarKey, calendarLatest,
            results, hitCount, who, hits, hitStatus, dayStage, dayScroll, dayNote: dayNoteEl,
            hitStage, hitScroll, context, contextDay, contextWhole, contextRows,
        };
        panelEl.replaceChildren(shell);

        dayScroll.addEventListener('scroll', onDayScroll, { passive: true });
        hits.addEventListener('scroll', moreHitsIfNear, { passive: true });
        // 目录点了滚过去的那一段路走完了，或者人自己动手滚了：目录重新跟着走
        ['scrollend', 'wheel', 'touchmove', 'keydown'].forEach(function (name) {
            dayScroll.addEventListener(name, function () { feed.spyHeld = false; }, { passive: true });
        });
        new ResizeObserver(readOnIfNear).observe(dayScroll);
        // 竖排目录、窄屏横条与圆盘日期条之间切换时重新定位，普通重绘不打断手动翻阅。
        let tocLayout;
        new ResizeObserver(function () {
            if (!toc.clientWidth || !toc.clientHeight) return;
            const layout = prevDays.offsetWidth ? 'orbit' : getComputedStyle(toc).flexDirection;
            if (tocLayout && tocLayout !== layout) {
                const current = toc.querySelector('.history-day[aria-current="true"]');
                if (current) revealIn(toc, current);
            }
            tocLayout = layout;
        }).observe(toc);
        shell.addEventListener('keydown', function (event) {
            if (event.key !== 'Escape' || event.defaultPrevented) return;
            if (openPop) closePop(true);
            else if (search && event.target !== searchInput) refs.clearBtn.click();
            else return;
            event.preventDefault();
            event.stopPropagation();
        });
        [menu, calendar].forEach(function (box) {
            box.addEventListener('focusout', function (event) {
                if (event.relatedTarget && isPopElsewhere(event.relatedTarget)) closePop(false);
            });
        });
        document.addEventListener('pointerdown', function (event) {
            if (isPopElsewhere(event.target)) closePop(false);
        }, true);
        window.matchMedia(NARROW_QUERY).addEventListener('change', function () {
            closePop(false);
            finding = false;
            paintSearch();
            if (search && search.context) paintContext();
        });
        buildMenu();
        applyCopy();
    }

    function applyCopy() {
        setLabel(refs.prevDays, tr('common.prevPage', '上一页'));
        setLabel(refs.nextDays, tr('common.nextPage', '下一页'));
        refs.searchInput.placeholder = htr('searchPlaceholder', '搜索历史对话中的文字');
        refs.searchInput.setAttribute('aria-label', htr('searchLabel', '搜索历史对话'));
        setLabel(refs.searchBtn, htr('searchBtn', '搜索'));
        setLabel(refs.clearBtn, htr('clearSearch', '清除'));
        setLabel(refs.moreBtn, htr('viewOptions', '怎么看'));
        refs.menu.setAttribute('aria-label', htr('viewOptions', '怎么看'));
        refs.toc.setAttribute('aria-label', htr('daysLabel', '日子'));
        refs.jumpBtn.title = htr('jumpToDay', '跳到某一天');
        refs.jumpBtn.setAttribute('aria-label', htr('jumpToDay', '跳到某一天'));
        refs.jumpBtn.lastElementChild.textContent = htr('jumpToDay', '跳到某一天');
        refs.calendar.setAttribute('aria-label', htr('jumpToDay', '跳到某一天'));
        setLabel(refs.calendarPrev, htr('prevMonth', '上个月'));
        setLabel(refs.calendarNext, htr('nextMonth', '下个月'));
        refs.calendarWeek.replaceChildren(...[4, 5, 6, 7, 8, 9, 10].map(function (day) {
            // 2021 年 1 月 4 日是星期一
            return el('span', { textContent: window.nekoMemoryDay.format(new Date(2021, 0, day), { weekday: 'narrow' }).trim() });
        }));
        refs.calendarKey.replaceChildren(el('i', { 'aria-hidden': 'true' }), htr('knownDays', '翻到过的日子'));
        refs.calendarLatest.firstElementChild.textContent = htr('backToLatest', '回到最近');
        refs.who.setAttribute('aria-label', htr('speakerLabel', '发言人'));
        refs.contextWhole.firstElementChild.textContent = htr('wholeDay', '读这一整天');
        refs.dayScroll.setAttribute('aria-label', tr('memory.tabHistory', '历史对话'));
        refs.hitScroll.setAttribute('aria-label', htr('contextTitle', '前后文'));
    }

    function repaintAll() {
        closePop(false);
        applyCopy();
        buildMenu();
        const top = refs.dayScroll.scrollTop;
        feed.listEl.replaceChildren();
        drawChapters(feed, Array.from(feed.days.keys()));
        refs.dayScroll.scrollTop = top;
        paintDays();
        if (search) {
            refs.hitScroll.append(refs.context);
            refs.hits.replaceChildren(...search.entries.map(renderHit));
            refs.hits.querySelectorAll('li').forEach(function (item) {
                const on = item.getAttribute('data-hit-id') === String(search.selectedId);
                item.classList.toggle('is-open', on);
                if (on) item.firstElementChild.setAttribute('aria-current', 'true');
            });
            refs.contextRows.replaceChildren();
        }
        paintSearch();
        if (search && search.context) paintContext();
    }

    function init() {
        panelEl = document.getElementById('memory-panel-history');
        if (!panelEl) return;
        feed = newFeed('');
        mountShell();
        if (window.nekoMemoryImprint && typeof window.nekoMemoryImprint.getActiveTab === 'function') {
            activeTab = window.nekoMemoryImprint.getActiveTab();
        } else {
            const selected = document.querySelector('#memory-view-tabs .memory-view-tab[aria-selected="true"]');
            if (selected) activeTab = selected.getAttribute('data-memory-tab') || 'imprint';
        }
        const current = document.querySelector('#memory-file-list .cat-btn[aria-current="true"]');
        if (current) {
            pageCharacter = current.getAttribute('data-catname') || '';
            viewing = pageCharacter;
        }
        paintDays();
        paintSearch();
        loadHistoryCharacters();
        readOnIfNear();

        window.addEventListener('neko:memory-character-selected', function (event) {
            const detail = (event && event.detail) || {};
            handleCharacterSelected(detail.catName ? String(detail.catName) : '', Boolean(detail.autoSelect));
        });
        window.addEventListener('neko:memory-storage-ready', function (event) {
            if (window.__nekoMemoryLimitedMode) return;
            storageReady = true;
            syncMenu();
            loadHistoryCharacters();
            if (activeTab === 'history') pickDefaultCharacter(event && event.detail && event.detail.currentCatName);
            resume();
        });
        window.addEventListener('neko:memory-tab-changed', function (event) {
            handleTabChanged((event && event.detail && event.detail.tab) || 'imprint');
        });
        window.addEventListener('neko:memory-limited-state', handleLimited);
        window.addEventListener('localechange', repaintAll);

        window.nekoMemoryHistory = {
            refresh: function () { startFeed(true); },
            isContextOpen: function () { return Boolean(search) && search.selectedId !== null; },
        };
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
