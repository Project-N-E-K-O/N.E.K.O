// Loaded only by the isolated /memory_browser?yui15_practice=1 route.
// This controller owns exactly one local example and exposes only progress.
(function () {
    'use strict';

    window.startRecentPractice = function (renderRow) {
        const byId = id => document.getElementById(id);
        const tab = byId('memory-tab-recent');
        const panel = byId('memory-panel-recent');
        const stage = panel.querySelector('.recent-stage');
        const list = byId('memory-chat-edit');
        const save = byId('save-memory-btn');
        const discard = byId('discard-memory-btn');
        const bar = byId('memory-save-bar');
        const status = byId('memory-unsaved-count');
        // Keep the page's original tab, row, editor and save controls. The rest
        // of the normal page is never initialized and has no place in this route.
        panel.replaceChildren(stage);
        document.body.replaceChildren(tab, panel);
        window.mountRecentPractice = function ({before, after, lang, strings, hint}) {
            delete window.mountRecentPractice;
            document.documentElement.lang = lang;
            document.title = strings.tabRecent;
            window.t = key => strings[key.replace(/^memory\./, '')];
            tab.textContent = strings.tabRecent;
            stage.setAttribute('aria-label', strings.tabRecent);
            save.textContent = strings.save;
            discard.textContent = strings.recentDiscard;
            byId('save-row').style.display = '';
            const msg = { role: 'user', text: before };
            const state = { opened: false, saved: false };
            const editor = {
                key: () => 'example',
                icon: () => window.NekoIcons.create('edit', {className:'nk-icon--sm'}),
                changed: () => msg.text !== before,
                edit: null,
                pointerDown: false,
                begin() {
                    editor.edit = { msg, value: msg.text };
                    redraw();
                    list.querySelector('textarea').focus();
                },
                change() {
                    const ready = editor.edit.value.trim() === after;
                    list.querySelector('[data-recent-focus$=":done"]').disabled = !ready;
                },
                finish(done, focus) {
                    if (!editor.edit) return;
                    if (done && editor.edit.value.trim() !== after) return;
                    if (done) msg.text = after;
                    editor.edit = null;
                    redraw();
                    if (focus) (bar.hidden ? list.querySelector('.chat-bubble') : save).focus();
                }
            };
            function redraw() {
                const row = renderRow({msg, position:1, parts:{body:msg.text}}, editor);
                list.replaceChildren(row);
                if (editor.edit) {
                    const input = row.querySelector('textarea');
                    input.placeholder = after;
                    input.setAttribute('aria-description', hint);
                    input.maxLength = 160;
                    editor.change();
                }
                bar.hidden = !editor.changed() || Boolean(editor.edit);
                status.textContent = strings.recentChanges.replace(/\{\{\s*count\s*\}\}/g,'1');
            }
            tab.onclick = () => {
                if (state.opened) return;
                state.opened = true;
                tab.setAttribute('aria-selected','true');
                panel.hidden = false;
                redraw();
            };
            discard.onclick = () => {
                msg.text = before;
                redraw();
            };
            save.onclick = () => {
                if (!state.opened || editor.edit || msg.text !== after) return;
                state.saved = true;
                panel.inert = true;
                bar.hidden = true;
            };
            document.body.classList.add('yui15-d07-ready');
            return () => ({ ...state });
        };
    };
})();
