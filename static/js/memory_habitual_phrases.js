/*
 * Habitual-phrase pages of the memory browser's "repeated expressions" sheet.
 *
 * Shows, for the character the sheet targets, which phrases the next session
 * start will ask her to say another way, why each one is (or is not)
 * suppressed, the rules behind the list, and lets the user allow a phrase,
 * force one the review kept, undo either, or recompute the list now. Allowed
 * phrases have a page of their own.
 *
 * memory_browser.js owns the sheet, the target and the storage / import locks;
 * it announces the latter two through `neko:habitual-phrases-target`, and lends
 * its small sheet helpers as `window.nekoMemorySheet`. Everything rendered here
 * that comes from her replies is set as text, never parsed as markup.
 */
(function () {
    'use strict';

    const VERDICT_KEYS = {
        normal: ['memory.habitualVerdictNormal', 'ordinary wording'],
        topic: ['memory.habitualVerdictTopic', 'a topic'],
        name: ['memory.habitualVerdictName', 'a name or title'],
        card: ['memory.habitualVerdictCard', 'from her character card']
    };

    let target = '';
    let ready = false;
    let busy = false;
    let panel = null;
    // Whose list `panel` is. A reload for the same character keeps it on screen until the new one arrives.
    let panelName = '';
    let requestId = 0;
    // One line that is not part of the list: a result, or the reason there is no list.
    // Kept as a key, so that it follows the interface language.
    let feedback = null;
    let loadFailed = false;
    // The row that is open, and whether this paint is the one that opened it.
    let openPhrase = '';
    let entering = false;
    // Where the focus goes back to once the buttons work again: they all go dead while something is sent.
    let held = null;

    function interpolate(text, options) {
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
        return interpolate(text, options);
    }

    // What the chat client falls back to for a character with no stored
    // conversation language; the server uses it to predict the next session.
    function uiLanguage() {
        try {
            if (window.i18next && window.i18next.language) return window.i18next.language;
            if (window.i18n && window.i18n.language) return window.i18n.language;
        } catch (_) { /* fall through */ }
        return '';
    }

    function formatTime(seconds) {
        return window.nekoMemorySheet.time(seconds, {
            month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
        }) || '—';
    }

    function formatDate(seconds) {
        return window.nekoMemorySheet.time(seconds, { month: 'short', day: 'numeric' }) || '—';
    }

    function element(tag, className, text) {
        return window.nekoMemorySheet.element(tag, className, text);
    }

    function byId(id) {
        return document.getElementById(id);
    }

    function phraseKey(entry) {
        return String(entry.normalized_phrase || entry.phrase || '');
    }

    function syncButtons() {
        const locked = busy || !ready || !target;
        const active = document.activeElement;
        const recompute = byId('memory-habitual-recompute');
        const retry = byId('memory-habitual-retry');
        Array.from(document.querySelectorAll('#memory-insights-panel [data-habitual-action]'))
            .concat(recompute || [], retry || [])
            .forEach(function (button) {
                // Going dead under the focus: its row keeps the focus, or else the page it is on does,
                // so that Esc and Tab still belong to the sheet.
                if (locked && button === active) {
                    const row = button.closest('li');
                    const key = row && row.dataset.rowFocus;
                    if (!key || !window.nekoMemorySheet.focus(row, key)) {
                        const page = button.closest('[data-sheet-scroll]');
                        held = { page: page, button: button, key: button.dataset.sheetFocus || '' };
                        page.focus({ preventScroll: true });
                    }
                }
                button.disabled = locked;
            });
        if (recompute) recompute.setAttribute('aria-busy', busy ? 'true' : 'false');
        if (retry) retry.hidden = !loadFailed;
        if (locked || !held) return;
        const back = held;
        held = null;
        if (document.activeElement !== back.page) return;
        if (back.button.isConnected) back.button.focus({ preventScroll: true });
        else if (!window.nekoMemorySheet.focus(back.page, back.key)) window.nekoMemorySheet.focus(back.page, '');
    }

    function renderLogic(rules) {
        const logic = byId('memory-habitual-logic-list');
        if (!logic) return;
        logic.textContent = '';
        const values = {
            sessions: rules.min_sessions,
            gap: rules.session_gap_minutes,
            max: rules.max_items,
            hours: rules.refresh_interval_hours,
            days: rules.max_age_days
        };
        const rows = [
            ['memory.habitualDescription', 'When she leans on the same wording across several chats, each chat opens by asking her to say it another way; you can allow or suppress any of them']
        ];
        // The numbers in the rest come from the server; without them the sentences have holes.
        if (panel) {
            rows.push(
                ['memory.habitualLogicCandidates', 'Wording counts only after it appears in at least {{sessions}} separate chats; a gap of more than {{gap}} minutes starts a new chat'],
                ['memory.habitualLogicExclusions', 'Wording from her character card, your names and nicknames, things she quotes and pure filler words never count'],
                ['memory.habitualLogicReview', 'The model then judges whether each one really is a catchphrase; ones it has not seen yet are suppressed by the rules'],
                ['memory.habitualLogicLimits', 'At most {{max}} at a time, recomputed about every {{hours}} hours when idle; ones she stops using drop off, and after {{days}} days without an update she is no longer reminded'],
                ['memory.habitualLogicOverrides', 'Your choices outrank the model and apply from the next chat; allowing one also allows anything that contains it']
            );
        }
        rows.forEach(function (pair) {
            logic.appendChild(element('li', '', translate(pair[0], pair[1], values)));
        });
    }

    // The sentence on top: what the next chat does with this list.
    function leadLine(data) {
        const rules = data.rules || {};
        const switches = data.switches || {};
        if (!switches.natural_expression) {
            return { tone: 'warning', text: translate('memory.habitualStatusSwitchOff', '"Natural Expression" is off, so she is not reminded') };
        }
        if (data.stale) {
            return { tone: 'warning', text: translate('memory.habitualStatusStale', 'This list has not been updated in over {{days}} days, so she is not reminded', { days: rules.max_age_days }) };
        }
        if (typeof data.computed_at !== 'number') {
            return { text: translate('memory.habitualNotComputed', 'Not computed yet; it runs on its own when idle, or press "Recompute now"') };
        }
        if (!data.language_matches) {
            return { tone: 'warning', text: translate('memory.habitualStatusLanguage', 'This list was made for another language, so she is not reminded') };
        }
        if (Array.isArray(data.injected) && data.injected.length) {
            return { text: translate('memory.habitualStatusActive', 'The next chat will open by asking her to rephrase these: {{count}}', { count: data.injected.length }) };
        }
        return { text: translate('memory.habitualStatusNone', 'The next chat will open without a reminder') };
    }

    function statusLines(data) {
        const switches = data.switches || {};
        const review = data.review || {};
        const source = data.source || {};
        const lines = [Object.assign({ lead: true }, leadLine(data))];
        if (typeof data.computed_at === 'number') {
            lines.push({
                text: translate('memory.habitualComputedAt', 'Computed {{time}}, next around {{next}}', {
                    time: formatTime(data.computed_at),
                    next: formatTime(data.next_refresh_at)
                }),
                more: translate('memory.habitualWindow', 'Latest replies: {{replies}}, chats: {{sessions}}', {
                    replies: source.analyzed_reply_count || 0,
                    sessions: source.session_count || 0
                }),
                moreTitle: translate('memory.habitualWindowRange', 'Range: {{from}} to {{to}}', {
                    from: formatDate(source.window_start_at),
                    to: formatDate(source.window_end_at)
                })
            });
        }
        if (!switches.review) {
            lines.push({ text: translate('memory.habitualStatusReviewOff', '"Powerful Memory Mode" is off: new ones are not reviewed by the model, only by the rules') });
        } else if (review.status === 'failed') {
            lines.push({ tone: 'warning', text: translate('memory.habitualStatusReviewFailed', 'The last model review did not go through; unjudged ones follow the rules for now') });
        }
        return lines;
    }

    function renderStatus() {
        const status = byId('memory-habitual-status');
        if (!status) return;
        const lines = panel ? statusLines(panel) : [];
        if (feedback) {
            lines.push({ lead: !panel, tone: feedback.tone, text: translate(feedback.key, feedback.fallback) });
        }
        // Repainting the same words would make a screen reader say them again.
        const signature = JSON.stringify(lines);
        if (status.dataset.lines === signature) return;
        status.dataset.lines = signature;
        status.textContent = '';
        lines.forEach(function (line) {
            const row = element('p', line.lead ? 'is-lead' : '');
            if (line.tone) row.classList.add('is-' + line.tone);
            row.appendChild(element('span', '', line.text));
            if (line.more) {
                const more = element('span', '', line.more);
                more.title = line.moreTitle;
                row.appendChild(more);
            }
            status.appendChild(row);
        });
    }

    // The short word after a phrase. `full` is the open row, which also says what the group already implies.
    function stateTag(entry, injected, usable, rules, full) {
        const state = entry.state;
        if (state === 'kept') {
            const verdict = VERDICT_KEYS[(entry.review && entry.review.verdict) || ''] || VERDICT_KEYS.normal;
            const word = translate(verdict[0], verdict[1]);
            return full ? translate('memory.habitualTagKept', 'judged: {{verdict}}', { verdict: word }) : word;
        }
        if (!entry.suppressed) {
            return translate('memory.habitualTagOverCap', 'over the limit of {{max}}', { max: rules.max_items });
        }
        if (usable && !injected.has(entry.phrase)) {
            return translate('memory.habitualTagOverBudget', 'no room left, skipped in the next chat');
        }
        if (state === 'forced') return translate('memory.habitualTagForced', 'suppressed by you');
        if (state === 'habit') return full ? translate('memory.habitualTagHabit', 'judged a catchphrase') : '';
        return translate('memory.habitualTagUnreviewed', 'not reviewed yet');
    }

    function actionButton(variant, action, phrase, key, fallback) {
        const button = window.nekoMemorySheet.button(variant, translate(key, fallback), 'habitual:' + phrase + ':' + action);
        button.dataset.habitualAction = action;
        button.dataset.habitualPhrase = phrase;
        return button;
    }

    function entryActions(entry) {
        if (entry.state === 'forced') {
            return [
                actionButton('tonal', 'allow', entry.phrase, 'memory.habitualAllow', 'Allow'),
                actionButton('secondary', 'clear', entry.phrase, 'memory.habitualClear', 'Undo my choice')
            ];
        }
        if (entry.state === 'kept') {
            return [actionButton('tonal', 'suppress', entry.phrase, 'memory.habitualSuppress', 'Suppress')];
        }
        return [actionButton('tonal', 'allow', entry.phrase, 'memory.habitualAllow', 'Allow')];
    }

    // A quote with the phrase itself underlined wherever it comes up.
    function renderExcerpt(excerpt, phrase) {
        const quote = element('q', 'nk-voice memory-habitual-excerpt');
        const text = String(excerpt);
        const needle = String(phrase || '');
        let from = 0;
        let at = needle ? text.indexOf(needle) : -1;
        while (at !== -1) {
            if (at > from) quote.appendChild(document.createTextNode(text.slice(from, at)));
            quote.appendChild(element('mark', '', needle));
            from = at + needle.length;
            at = text.indexOf(needle, from);
        }
        if (from < text.length) quote.appendChild(document.createTextNode(text.slice(from)));
        return quote;
    }

    function renderEntryBody(entry) {
        const body = element('div', 'memory-sheet-open memory-habitual-open');
        body.classList.toggle('is-entering', entering);
        body.appendChild(element('p', 'memory-sheet-meta', translate(
            'memory.habitualStats',
            'chats: {{sessions}} · days: {{days}} · said: {{count}} · last {{last}}',
            {
                sessions: entry.session_count || 0,
                days: entry.day_count || 0,
                count: entry.occurrence_count || 0,
                last: formatDate(entry.last_seen_at)
            }
        )));
        const why = element('dl', 'memory-habitual-why');
        const reason = entry.review && typeof entry.review.reason === 'string' ? entry.review.reason.trim() : '';
        if (reason) {
            why.appendChild(element('dt', '', translate('memory.habitualReason', 'The model says')));
            why.appendChild(element('dd', '', reason));
        }
        const excerpts = Array.isArray(entry.excerpts) ? entry.excerpts : [];
        if (excerpts.length) {
            why.appendChild(element('dt', '', translate('memory.habitualExcerpts', 'She said')));
            const quotes = element('dd');
            excerpts.forEach(function (excerpt) { quotes.appendChild(renderExcerpt(excerpt, entry.phrase)); });
            why.appendChild(quotes);
        }
        if (why.childElementCount) body.appendChild(why);
        const row = element('div', 'memory-sheet-acts');
        entryActions(entry).forEach(function (button) { row.appendChild(button); });
        body.appendChild(row);
        return body;
    }

    function toggleEntry(key) {
        openPhrase = openPhrase === key ? '' : key;
        entering = true;
        renderEntries();
        entering = false;
        syncButtons();
        const current = document.querySelector('#memory-habitual .is-current');
        if (current) current.scrollIntoView({ block: 'nearest' });
    }

    function renderEntryRow(entry, injected, usable, rules) {
        const key = phraseKey(entry);
        const open = openPhrase === key;
        const item = element('li', 'memory-sheet-item memory-habitual-entry');
        item.classList.toggle('is-current', open);
        item.classList.toggle('is-quiet', !entry.suppressed);
        item.dataset.state = String(entry.state || '');
        item.dataset.rowFocus = 'habitual:' + key;
        const toggle = element('button', 'memory-habitual-row');
        toggle.type = 'button';
        toggle.dataset.sheetFocus = 'habitual:' + key;
        toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
        const paw = element('i', entry.suppressed ? 'memory-habitual-paw' : '');
        paw.setAttribute('aria-hidden', 'true');
        toggle.appendChild(paw);
        const what = element('span', 'memory-habitual-what');
        const phrase = element('span', 'memory-sheet-phrase nk-voice', entry.phrase);
        window.NekoUI.attachMarquee(phrase, toggle);
        what.appendChild(phrase);
        const tag = stateTag(entry, injected, usable, rules, open);
        if (tag) what.appendChild(element('span', 'memory-sheet-meta', tag));
        toggle.appendChild(what);
        // Open, the same numbers are written out in full under the phrase.
        toggle.appendChild(element('span', 'memory-sheet-meta', open ? '' : translate(
            'memory.habitualChats', 'chats: {{sessions}}', { sessions: entry.session_count || 0 }
        )));
        toggle.appendChild(element('span', 'memory-sheet-meta', open ? '' : translate(
            'memory.habitualLast', 'last {{date}}', { date: formatDate(entry.last_seen_at) }
        )));
        // 展开箭头：图标登记表的 chev-down（memory_browser.js 先加载，借它的小函数）
        const caret = typeof window.nekoMemoryIcon === 'function'
            ? window.nekoMemoryIcon('chev-down', 'nk-icon--sm memory-sheet-caret')
            : element('i', 'memory-sheet-caret');
        caret.setAttribute('aria-hidden', 'true');
        toggle.appendChild(caret);
        toggle.addEventListener('click', function () { toggleEntry(key); });
        item.appendChild(toggle);
        if (open) item.appendChild(renderEntryBody(entry));
        return item;
    }

    function panelEntries() {
        return panel && Array.isArray(panel.entries) ? panel.entries : [];
    }

    // Suppressed ones first, the rest after them. Allowed ones are on their own page.
    function renderEntries() {
        const heldList = byId('memory-habitual-list');
        const keptList = byId('memory-habitual-kept-list');
        if (!heldList || !keptList) return;
        const rules = (panel && panel.rules) || {};
        const injected = new Set(panel && Array.isArray(panel.injected) ? panel.injected : []);
        const usable = Boolean(panel) && typeof panel.computed_at === 'number' && !panel.stale && !!panel.language_matches;
        const entries = panelEntries().filter(function (entry) { return entry.state !== 'allowed'; });
        const suppressed = entries.filter(function (entry) { return entry.suppressed; });
        const released = entries.filter(function (entry) { return !entry.suppressed; });
        window.nekoMemorySheet.repaint(heldList.closest('[data-sheet-scroll]'), function () {
            [[heldList, suppressed], [keptList, released]].forEach(function (pair) {
                pair[0].textContent = '';
                pair[1].forEach(function (entry) {
                    pair[0].appendChild(renderEntryRow(entry, injected, usable, rules));
                });
            });
            if (panel && typeof panel.computed_at === 'number' && !entries.length) {
                heldList.appendChild(element('li', 'memory-sheet-hint', translate('memory.habitualEmpty', 'No catchphrases found for now')));
            }
            byId('memory-habitual-held-title').hidden = !suppressed.length;
            byId('memory-habitual-kept-title').hidden = !released.length;
        });
        byId('memory-habitual-count').textContent = suppressed.length || '';
    }

    // The ones the user allowed, newest first, then the ones let through because they contain one of those.
    function renderAllowed() {
        const list = byId('memory-habitual-allowed-list');
        const hint = byId('memory-habitual-allowed-hint');
        if (!list || !hint) return;
        const entries = panelEntries().filter(function (entry) { return entry.state === 'allowed'; });
        const own = panel ? ((panel.overrides || {}).allowed || []).slice().reverse() : [];
        const ownKeys = new Set(own.map(phraseKey));
        const rows = own.map(function (item) {
            return {
                phrase: item.phrase,
                entry: entries.find(function (entry) { return phraseKey(entry) === phraseKey(item); }),
                own: true
            };
        }).concat(entries.filter(function (entry) { return !ownKeys.has(phraseKey(entry)); }).map(function (entry) {
            return { phrase: entry.phrase, entry: entry, own: false };
        }));
        window.nekoMemorySheet.repaint(list.closest('[data-sheet-scroll]'), function () {
            list.textContent = '';
            rows.forEach(function (row) {
                const line = element('li', 'memory-sheet-item memory-habitual-allowed-item');
                const phrase = element('span', 'memory-sheet-phrase nk-voice', row.phrase);
                window.NekoUI.attachMarquee(phrase, line);
                line.appendChild(phrase);
                line.appendChild(element('span', 'memory-sheet-meta', row.entry ? [
                    translate('memory.habitualChats', 'chats: {{sessions}}', { sessions: row.entry.session_count || 0 }),
                    translate('memory.habitualLast', 'last {{date}}', { date: formatDate(row.entry.last_seen_at) })
                ].join(' · ') : ''));
                line.appendChild(row.own
                    ? actionButton('secondary', 'clear', row.phrase, 'memory.habitualRestore', 'Stop allowing')
                    : element('span', 'memory-sheet-meta', translate('memory.habitualAllowedFollows', 'contains an allowed one')));
                list.appendChild(line);
            });
        });
        // Nothing to list: say why, in the words the first page uses when it has no list either.
        let why = '';
        if (!rows.length && panel) why = translate('memory.habitualAllowedEmpty', 'Nothing is allowed yet');
        else if (!rows.length && feedback) why = translate(feedback.key, feedback.fallback);
        hint.hidden = !why;
        hint.textContent = why;
        hint.classList.toggle('is-error', !panel && loadFailed);
        byId('memory-habitual-allowed-count').textContent = rows.length || '';
    }

    function render() {
        renderLogic((panel && panel.rules) || {});
        renderStatus();
        renderEntries();
        renderAllowed();
        syncButtons();
    }

    function dropPanel() {
        panel = null;
        panelName = '';
        openPhrase = '';
    }

    async function readPanel(response) {
        let data = null;
        try {
            data = await response.json();
        } catch (_) {
            data = null;
        }
        if (!response.ok || !data || data.success !== true) {
            const error = new Error((data && data.error) || ('HTTP ' + response.status));
            error.status = response.status;
            throw error;
        }
        return data;
    }

    async function load() {
        const id = ++requestId;
        const name = target;
        loadFailed = false;
        feedback = null;
        if (panelName !== name || !ready) dropPanel();
        if (!name) feedback = { key: 'memory.habitualNoCharacter', fallback: 'Choose a character first' };
        else if (ready) feedback = { key: 'memory.habitualLoading', fallback: 'Loading her catchphrases…' };
        render();
        if (!name || !ready) return;
        try {
            const response = await fetch('/api/memory/habitual_phrases?character_name='
                + encodeURIComponent(name)
                + '&ui_language=' + encodeURIComponent(uiLanguage()));
            const data = await readPanel(response);
            if (id !== requestId) return;
            panel = data;
            panelName = name;
            feedback = null;
        } catch (error) {
            if (id !== requestId) return;
            console.error('Failed to load habitual phrases:', error);
            loadFailed = true;
            feedback = {
                tone: 'error',
                key: 'memory.habitualLoadFailed',
                fallback: 'Could not load her catchphrases; please try again shortly'
            };
        }
        render();
    }

    async function post(url, body, failureKey, failureFallback) {
        if (busy || !ready || !target) return;
        const id = ++requestId;
        const name = target;
        busy = true;
        syncButtons();
        try {
            const response = await fetch(url, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(Object.assign(
                    { character_name: name, ui_language: uiLanguage() || null }, body
                ))
            });
            const data = await readPanel(response);
            if (id !== requestId || name !== target) return;
            panel = data;
            panelName = name;
            feedback = null;
            loadFailed = false;
        } catch (error) {
            if (id !== requestId || name !== target) return;
            console.error('Habitual phrase request failed:', error);
            feedback = error && error.status === 409
                ? { tone: 'warning', key: 'memory.habitualRecomputeBusy', fallback: 'Already recomputing; please wait' }
                : { tone: 'error', key: failureKey, fallback: failureFallback };
        } finally {
            // Otherwise a newer request, or another character, owns the lock now.
            if (id === requestId && name === target) {
                busy = false;
                render();
            }
        }
    }

    function recompute() {
        if (busy || !ready || !target) return;
        feedback = { key: 'memory.habitualRecomputing', fallback: 'Recomputing; this can take a minute or two…' };
        renderStatus();
        post(
            '/api/memory/habitual_phrases/recompute', {},
            'memory.habitualRecomputeFailed', 'Could not recompute; please try again shortly'
        );
    }

    function override(action, phrase) {
        post(
            '/api/memory/habitual_phrases/override', { phrase: phrase, action: action },
            'memory.habitualSaveFailed', 'Could not save; please try again shortly'
        );
    }

    function panelVisible() {
        const host = document.getElementById('memory-insights-panel');
        return !!host && !host.hidden;
    }

    document.addEventListener('neko:habitual-phrases-target', function (event) {
        const detail = (event && event.detail) || {};
        const name = String(detail.name || '');
        const isReady = !!detail.ready;
        const changed = name !== target || isReady !== ready;
        target = name;
        ready = isReady;
        if (!changed && !detail.reload) {
            syncButtons();
            return;
        }
        busy = false;
        if (!panelVisible()) {
            // Fetched on the next open, which always asks for a reload.
            requestId += 1;
            feedback = null;
            loadFailed = false;
            dropPanel();
            render();
            return;
        }
        load();
    });

    document.addEventListener('click', function (event) {
        const button = event.target && event.target.closest
            ? event.target.closest('#memory-insights-panel [data-habitual-action], #memory-habitual-recompute, #memory-habitual-retry')
            : null;
        if (!button || button.disabled) return;
        if (button.id === 'memory-habitual-recompute') {
            recompute();
            return;
        }
        if (button.id === 'memory-habitual-retry') {
            // The button leaves together with the error it belongs to.
            button.closest('[data-sheet-scroll]').focus({ preventScroll: true });
            load();
            return;
        }
        override(button.dataset.habitualAction, button.dataset.habitualPhrase || '');
    });

    window.addEventListener('localechange', render);
})();
