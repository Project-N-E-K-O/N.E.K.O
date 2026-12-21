/**
 * 设置窗口里的「快捷键」分区。只有桌面端有：键位存在桌面壳里，读写经读写层（NekoSettingsStore）走壳的接口；
 * 浏览器里、老版本的壳里 hotkeys 这个键不可用，这个分区就不出现。
 *
 * 和壳原来那页不一样的地方：没有「保存」按钮。每录一个键、清一个键，就把完整的一份键位交给壳存掉，当场生效；
 * 壳不收（引导移动键和别的键冲突）就画回原来的，并在那一行写明原因。
 *
 * 行用 avatar-ui-menu.js 交出来的零件（NekoAvatarMenu.kit），键位框是 NekoUI.createKeyRecorder，这个文件不定义任何控件的样子。
 * 键名、动作名见 frontend/app-shell/src/settings/app-settings-desktop-keys.ts；各动作的参数和答复见接口约定（hotkeys.save / setSession / setRecording）。
 */
(function () {
    'use strict';

    const menu = window.NekoAvatarMenu;
    if (!menu || typeof menu.registerSection !== 'function' || !menu.kit) return;
    const { tr, el, textNode, store, sget, savailable, follow, groupCard, rowShell, switchRow } = menu.kit;
    const H = 'avatarMenu.settings.hotkeys.';

    const canRun = (action) => {
        const current = store();
        return !!current && typeof current.canRun === 'function' && current.canRun(action) === true;
    };
    const run = (action, payload) => {
        const current = store();
        if (!current || typeof current.run !== 'function') return Promise.resolve({ ok: false });
        return current.run(action, payload);
    };

    // ── 按键怎么写成字符串 ──────────────────────────────────
    // 格式必须和壳一致，两段都是照壳的代码搬的（lanlan_frd：src/renderer/settings/settings.js 的 parseKeyEvent、
    // src/shared/vrm-guided-shortcut.js 的 recordMovementShortcut）。壳那边改了，这里要跟着改。

    // 全局键：修饰键按 Ctrl、Alt、Shift、Meta 的顺序，和主键用 + 连起来。壳把这个字符串原样交给系统去注册
    const GLOBAL_KEY_NAMES = { ' ': 'Space', ArrowUp: 'Up', ArrowDown: 'Down', ArrowLeft: 'Left', ArrowRight: 'Right', Escape: 'Esc' };
    const GLOBAL_NAMED_KEYS = ['Space', 'Tab', 'Enter', 'Backspace', 'Delete', 'Home', 'End', 'PageUp', 'PageDown', 'Up', 'Down', 'Left', 'Right', 'Esc'];
    function parseGlobalKey(event) {
        const parts = [];
        if (event.ctrlKey) parts.push('Ctrl');
        if (event.altKey) parts.push('Alt');
        if (event.shiftKey) parts.push('Shift');
        if (event.metaKey) parts.push('Meta');
        let key = event.key;
        if (['Control', 'Alt', 'Shift', 'Meta'].includes(key)) return null;
        key = GLOBAL_KEY_NAMES[key] || key;
        const functionKey = /^F(\d{1,2})$/.exec(key);
        if (functionKey) {
            const number = Number(functionKey[1]);
            if (number < 1 || number > 24) return null;
            parts.push(`F${number}`);
        } else if (/^[a-zA-Z]$/.test(key)) parts.push(key.toUpperCase());
        else if (/^[0-9]$/.test(key)) parts.push(key);
        else if (key.length === 1 || GLOBAL_NAMED_KEYS.includes(key)) parts.push(key);
        else return null;
        return parts.join('+');
    }

    // 引导移动键：不是全局键，只在她的窗口里按住才有用，所以按键盘上的位置（event.code）记，换了键盘布局也是同一个键
    const MOVEMENT_KEY_NAMES = {
        Space: 'Space', Tab: 'Tab', Enter: 'Enter', Escape: 'Esc', Backspace: 'Backspace',
        Delete: 'Delete', Insert: 'Insert', Home: 'Home', End: 'End', PageUp: 'PageUp', PageDown: 'PageDown',
        ArrowUp: 'Up', ArrowDown: 'Down', ArrowLeft: 'Left', ArrowRight: 'Right',
        Minus: '-', Equal: '=', BracketLeft: '[', BracketRight: ']', Backslash: '\\',
        Semicolon: ';', Quote: "'", Comma: ',', Period: '.', Slash: '/', Backquote: '`'
    };
    function parseMovementKey(event) {
        if (!event || event.isComposing || event.keyCode === 229) return null;
        const code = event.code || '';
        if (code === 'Tab' && !event.ctrlKey && !event.altKey && !event.metaKey) return null;
        let key = Object.prototype.hasOwnProperty.call(MOVEMENT_KEY_NAMES, code) ? MOVEMENT_KEY_NAMES[code] : null;
        if (/^Key[A-Z]$/.test(code)) key = code.slice(3);
        else if (/^Digit[0-9]$/.test(code)) key = code.slice(5);
        else if (/^F([1-9]|1[0-9]|2[0-4])$/.test(code)) key = code;
        if (!key) return null;
        const parts = [];
        if (event.ctrlKey) parts.push('Ctrl');
        if (event.altKey) parts.push('Alt');
        if (event.shiftKey) parts.push('Shift');
        if (event.metaKey) parts.push('Meta');
        return parts.concat(key).join('+');
    }

    // ── 动作 ────────────────────────────────────────────────
    // 顺序、名字、说明照壳原来那页（settings.js 的 HOTKEY_ACTIONS，文案在 src/main/i18n/tray-menu-locales.js 的 hotkey*）。
    // 引导移动键单独一张卡：它只在她的窗口里生效，不归「全局快捷键」的总开关管
    const GUIDED = 'vrmGuidedMovement';
    const GLOBAL_ACTIONS = [
        ['toggleVoiceSession', 'voiceSession', '语音会话', '开始或结束语音对话'],
        ['toggleScreenShare', 'screenShare', '屏幕分享', '开始或结束屏幕分享'],
        ['triggerScreenshot', 'screenshot', '触发截图', '截取当前屏幕'],
        ['toggleMute', 'mute', '静音切换', '打开或关闭麦克风静音'],
        ['toggleReactChatWindow', 'toggleChat', '切换对话框', '显示或隐藏聊天窗口'],
        ['toggleJukeboxWindow', 'toggleJukebox', '打开或关闭点歌台', '显示或隐藏点歌台窗口'],
        ['focusReactChatInput', 'focusChatInput', '聚焦聊天输入框', '展开聊天窗口并选中文本框'],
        ['selectGalgameChoiceA', 'galgameA', 'Gal A 选项', '选择当前 Gal 模式的 A 选项'],
        ['selectGalgameChoiceB', 'galgameB', 'Gal B 选项', '选择当前 Gal 模式的 B 选项'],
        ['selectGalgameChoiceC', 'galgameC', 'Gal C 选项', '选择当前 Gal 模式的 C 选项'],
        ['toggleAllUI', 'toggleAllUI', '隐藏或恢复全部界面', '一键隐藏或恢复所有界面元素']
    ];
    const ALL_IDS = [GUIDED].concat(GLOBAL_ACTIONS.map(([id]) => id));

    const sameKey = (a, b) => typeof a === 'string' && typeof b === 'string' && a !== '' && a.toLowerCase() === b.toLowerCase();

    function readHotkeys() {
        const source = sget('hotkeys');
        const result = {};
        ALL_IDS.forEach((id) => { result[id] = source && typeof source[id] === 'string' ? source[id] : ''; });
        return result;
    }
    const signature = () => {
        try { return JSON.stringify(sget('hotkeys') || {}); } catch (_) { return ''; }
    };

    // ── 停在这个分区时，壳要暂停全局键 ──────────────────────
    // 不然录 F2 的那一下会真的开语音。进出这个分区、窗口关掉时各说一声（窗口最小化、崩溃时壳自己会恢复）
    let sessionActive = false;
    function setSession(active) {
        if (active === sessionActive) return;
        sessionActive = active;
        void run('hotkeys.setSession', { active });
    }
    window.addEventListener('neko-settings-section-changed', (event) => {
        const detail = (event && event.detail) || {};
        setSession(detail.section === 'hotkeys' && canRun('hotkeys.setSession'));
    });
    window.addEventListener('neko-settings-window-closed', () => setSession(false));

    // ── 分区 ────────────────────────────────────────────────

    function buildHotkeysSection(manager, prefix, pane) {
        // confirmed：壳确认存下了的一份；shown：界面上画的一份（刚改、还在等壳答复时比 confirmed 新）
        let confirmed = readHotkeys();
        let shown = confirmed;
        let seen = signature();
        let pending = 0;
        let queue = Promise.resolve();
        const rows = Object.create(null);

        pane.appendChild(textNode('p', 'nk-set__lead', H + 'lead', '点一下键位框，再按想要的键或组合键；按 Esc 是不录了'));

        // 这一行出了错：说明那一句换成错在哪（警示色），键位框标红。下次动这一行、或者存成功了就恢复
        function showError(target, message) {
            if (!target) return;
            target.hint.textContent = message;
            target.hint.removeAttribute('data-i18n');
            target.hint.classList.add('nk-invalid-note');
            if (target.recorder) target.recorder.setInvalid(true);
        }
        function clearError(target) {
            if (!target || !target.hint.classList.contains('nk-invalid-note')) return;
            target.hint.textContent = tr(target.hintKey, target.hintText);
            target.hint.setAttribute('data-i18n', target.hintKey);
            target.hint.classList.remove('nk-invalid-note');
            if (target.recorder) target.recorder.setInvalid(false);
        }

        const paint = () => {
            ALL_IDS.forEach((id) => { if (rows[id]) rows[id].recorder.setValue(shown[id] || ''); });
            if (typeof resetRow.sync === 'function') resetRow.sync();
        };

        // 把完整的一份交给壳。先按新的画，壳答复没成就画回壳确认过的那一份。一次只发一份，后改的排在后面
        function save(draft, target) {
            shown = draft;
            pending += 1;
            paint();
            queue = queue.then(() => run('hotkeys.save', { hotkeys: draft })).then((answer) => answer, () => ({ ok: false })).then((answer) => {
                pending -= 1;
                if (answer && answer.ok) {
                    confirmed = draft;
                    clearError(target);
                } else {
                    shown = confirmed;
                    showError(target, answer && typeof answer.error === 'string' && answer.error
                        ? answer.error
                        : tr(H + 'saveFailed', '没存上，请再试一次'));
                }
                if (pending === 0) adopt();
            });
            return queue;
        }

        function change(id, value) {
            const target = rows[id];
            const previous = shown[id] || '';
            clearError(target);
            if (value === previous) { target.recorder.setValue(previous); return; }
            // 壳只查引导移动键和别的键冲不冲突；全局动作之间用了同一个键，这里先拦下来
            if (value && id !== GUIDED) {
                const taken = GLOBAL_ACTIONS.find(([other]) => other !== id && sameKey(shown[other], value));
                if (taken) {
                    target.recorder.setValue(previous);
                    showError(target, tr(H + 'conflict', '「{{name}}」已经在用 {{key}}', { name: tr(H + taken[1], taken[2]), key: value }));
                    return;
                }
            }
            save(Object.assign({}, shown, { [id]: value }), target);
        }

        function keyRow(id, slug, title, hint, tipKey, tip) {
            const titleKey = H + slug;
            const hintKey = H + slug + 'Hint';
            const row = rowShell('nk-setrow', { titleKey, title, hintKey, hint, tipKey, tip });
            row.setAttribute('data-nk-hotkey', id);
            const target = { hint: row.querySelector('.nk-setrow__hint'), hintKey, hintText: hint, recorder: null };
            target.recorder = window.NekoUI.createKeyRecorder({
                value: shown[id] || '',
                placeholderKey: H + 'unset', placeholder: '未设置',
                recordingTextKey: H + 'pressKey', recordingText: '请按键…',
                ariaLabelKey: titleKey, ariaLabel: title,
                clearLabelKey: H + 'clear', clearLabel: '清除',
                parse: id === GUIDED ? parseMovementKey : parseGlobalKey,
                onRecord: (value) => change(id, value),
                onClear: () => change(id, ''),
                onFocusChange: (active) => {
                    if (active) clearError(target);
                    void run('hotkeys.setRecording', { active });
                }
            });
            const ctl = el('div', 'nk-setrow__ctl');
            ctl.appendChild(target.recorder.element);
            row.appendChild(ctl);
            rows[id] = target;
            return row;
        }

        // 全局快捷键：卡头就是总开关，关着时下面几行变淡（键位照样能改，只是按了不起作用）
        const globalCard = groupCard();
        const master = switchRow({
            key: 'hotkeysEnabled',
            titleKey: H + 'global', title: '全局快捷键',
            hintKey: H + 'globalHint', hint: '在别的程序里也能用下面这些键'
        });
        master.classList.add('nk-setrow--head');
        globalCard.appendChild(master);
        GLOBAL_ACTIONS.forEach(([id, slug, title, hint]) => globalCard.appendChild(keyRow(id, slug, title, hint)));
        const syncCard = () => globalCard.setAttribute('data-nk-off', sget('hotkeysEnabled') === true ? 'false' : 'true');
        pane.appendChild(globalCard);

        // 只在她的窗口里生效的那一个
        const localCard = groupCard(H + 'localGroup', '只在她的窗口里');
        localCard.appendChild(keyRow(
            GUIDED, 'guidedMovement', 'VRM 移动选点', '她的窗口有焦点时按住这个键，再点画面选位置',
            H + 'guidedMovementTip', '清空就是停用。它不是全局键，不受上面「全局快捷键」开关影响。'
        ));
        pane.appendChild(localCard);

        // 恢复默认：也是存一份（默认的那一份），已经是默认时按不了
        const resetRow = { hintKey: H + 'resetHint', hintText: '把上面所有键位改回刚装好时的样子', recorder: null };
        const resetCard = groupCard();
        const resetShell = rowShell('nk-setrow', {
            titleKey: H + 'reset', title: '恢复默认',
            hintKey: resetRow.hintKey, hint: resetRow.hintText
        });
        resetRow.hint = resetShell.querySelector('.nk-setrow__hint');
        const defaults = () => {
            const source = sget('defaultHotkeys');
            const result = {};
            ALL_IDS.forEach((id) => { result[id] = source && typeof source[id] === 'string' ? source[id] : ''; });
            return result;
        };
        const resetButton = window.NekoUI.createButton({
            variant: 'secondary', size: 'sm', labelKey: H + 'resetButton', label: '恢复默认',
            onClick: (event) => {
                event.stopPropagation();
                if (resetButton.disabled) return;
                Object.keys(rows).forEach((id) => clearError(rows[id]));
                clearError(resetRow);
                save(defaults(), resetRow);
            }
        });
        resetRow.sync = () => {
            const target = defaults();
            resetButton.disabled = pending > 0 || ALL_IDS.every((id) => (shown[id] || '') === target[id]);
        };
        const resetCtl = el('div', 'nk-setrow__ctl');
        resetCtl.appendChild(resetButton);
        resetShell.appendChild(resetCtl);
        resetCard.appendChild(resetShell);
        pane.appendChild(resetCard);

        // 壳那边的键位变了（别处改的、存完以后壳推回来的）：没有正在等答复的改动时，以壳的为准
        function adopt() {
            const now = signature();
            if (pending === 0 && now !== seen) {
                seen = now;
                confirmed = readHotkeys();
                shown = confirmed;
            }
            syncCard();
            paint();
        }
        globalCard._nkSync = adopt;
        follow(globalCard, ['hotkeys', 'defaultHotkeys', 'hotkeysEnabled']);
        adopt();
    }

    menu.registerSection({
        id: 'hotkeys',
        icon: 'keycap',
        titleKey: 'avatarMenu.settings.nav.hotkeys',
        title: '快捷键',
        group: 'app',
        // 排在「桌面」后面、「关于」前面（这个文件在 avatar-ui-menu-app.js 之后加载，靠 after 插回中间）
        after: 'desktop',
        available: () => savailable('hotkeys'),
        build: buildHotkeysSection
    });
})();
