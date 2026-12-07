// 体验页：把样式库和设置窗口的真东西摆出来，加一块调节面板。
// 这里不画任何控件、不定义任何主题颜色；只负责「摆」「调变量」「把调过的数值抄出来」。
(function () {
    'use strict';

    const root = document.documentElement;
    // 主题和配色是产品里真的那一套（static/theme-manager.js），playground-env.js 在它上面包了一层体验页用的写法
    const theme = window.pgTheme;
    const UI = () => window.NekoUI || {};
    const can = (name) => typeof UI()[name] === 'function';
    const store = () => window.NekoSettingsStore || null;
    const fakeShell = () => window.__nekoFakeShell || null;
    const errors = [];
    window.__pgErrors = errors;

    function h(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined && text !== null) node.textContent = text;
        return node;
    }
    const icon = (name) => (can('icon') ? UI().icon(name) : h('span'));
    const flash = (node) => { if (node && can('flash')) UI().flash(node); };

    // 一块没建出来不能拖垮整页：记下来，原地留一句说明
    function safe(label, host, build) {
        try {
            build();
        } catch (error) {
            errors.push(`${label}: ${error && error.message ? error.message : error}`);
            if (host) host.appendChild(h('div', 'pg-fail', `「${label}」这一块没建出来：${error && error.message ? error.message : error}`));
        }
    }

    let toastTimer = 0;
    function toast(text) {
        const node = document.getElementById('pg-toast');
        node.textContent = text;
        node.setAttribute('data-show', 'true');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => node.setAttribute('data-show', 'false'), 2600);
    }

    // ── 颜色和对比度 ────────────────────────────────────────
    const probe = document.createElement('canvas').getContext('2d');
    function toRgb(css) {
        if (!css) return null;
        probe.fillStyle = '#000000';
        probe.fillStyle = String(css).trim();
        const value = probe.fillStyle;
        if (value[0] === '#') return [1, 3, 5].map((at) => parseInt(value.slice(at, at + 2), 16));
        const found = value.match(/rgba?\(([^)]+)\)/);
        return found ? found[1].split(',').slice(0, 3).map((part) => Math.round(Number(part))) : null;
    }
    const toHex = (rgb) => '#' + rgb.map((part) => Math.max(0, Math.min(255, Math.round(part))).toString(16).padStart(2, '0')).join('');
    function luminance(rgb) {
        const [r, g, b] = rgb.map((part) => {
            const s = part / 255;
            return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
        });
        return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    }
    function contrast(a, b) {
        const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
        return (hi + 0.05) / (lo + 0.05);
    }
    const mix = (a, b) => a.map((part, i) => (part + b[i]) / 2);

    // ── 变量：读、调、按主题各记各的 ─────────────────────────
    // 有哪几套配色从登记表读（window.nekoTheme.palettes，含做好了还没放出的），不在这里写死。
    // 下面说的「皮」就是一套配色，用它的 id 认：qingchuang = 晴窗，xinghui = 星辉，blackgold = 黑金……
    const SKIN_LIST = theme.skins();
    const SKIN_TITLES = Object.fromEntries(SKIN_LIST.map((entry) => [entry.id, entry.label]));
    const SKINS = SKIN_LIST.map((entry) => entry.id);
    const DAY_SKIN = 'qingchuang';
    const cssVar = (name) => getComputedStyle(root).getPropertyValue(name).trim();
    const tuned = Object.fromEntries(SKINS.map((id) => [id, {}]));
    const themeNow = () => theme.skin();
    const isTuned = (name) => Object.prototype.hasOwnProperty.call(tuned[themeNow()], name);
    const afterTune = [];
    function setVar(name, value) {
        tuned[themeNow()][name] = value;
        root.style.setProperty(name, value);
        afterTune.forEach((fn) => fn());
    }
    function clearVar(name) {
        delete tuned[themeNow()][name];
        root.style.removeProperty(name);
        afterTune.forEach((fn) => fn());
    }
    // 没调过时的值（样式库给的）。只在这个主题下、这个变量没调时才读得到，读到就记下
    const defaults = Object.fromEntries(SKINS.map((id) => [id, {}]));
    function defaultOf(name) {
        const bucket = defaults[themeNow()];
        if (!isTuned(name)) bucket[name] = cssVar(name);
        return bucket[name];
    }

    const readouts = [];
    function varList(names) {
        const list = h('div', 'pg-vars');
        names.forEach((name) => {
            const line = h('div');
            const code = h('code');
            line.appendChild(code);
            list.appendChild(line);
            readouts.push(() => { code.textContent = `${name}: ${cssVar(name) || '（样式库里还没有）'}`; });
        });
        return list;
    }
    const refreshReadouts = () => readouts.forEach((fn) => fn());
    afterTune.push(refreshReadouts);

    // ── 一、四样东西 ────────────────────────────────────────
    function buildThings(host) {
        const card = (title, note, demo, names) => {
            const box = h('article', 'pg-thing');
            const head = h('h3', '', title);
            if (note) head.appendChild(h('small', '', note));
            box.appendChild(head);
            box.appendChild(demo);
            box.appendChild(varList(names));
            host.appendChild(box);
        };
        const swatch = (glass, iconName, name, hint) => {
            const node = h('div', `nk ${glass} pg-swatch`);
            node.appendChild(icon(iconName));
            const text = h('div', 'pg-swatch__text');
            text.appendChild(h('span', 'pg-swatch__name', name));
            text.appendChild(h('span', 'pg-swatch__hint', hint));
            node.appendChild(text);
            return node;
        };

        card('玻璃 · 晴空', '星辉里是夜空', swatch('nk-glass--sky', 'cat', '她在窗边等你', '贴着她的小面板、大窗口的导航栏'),
            ['--nk-sky-a', '--nk-sky-b', '--nk-ink-sky', '--nk-icon', '--nk-refract-opacity']);
        card('玻璃 · 冰晶', '星辉里是暗玻璃', swatch('nk-glass--ice', 'sliders', '内容都放在这上面', '大窗口的内容区、没有导航的整页'),
            ['--nk-glass-ice', '--nk-ink', '--nk-ink-2']);

        const onIce = h('div', 'nk nk-glass--ice pg-swatch');
        const inner = h('div', 'nk-card');
        const innerText = h('div', 'pg-swatch__text');
        innerText.appendChild(h('span', 'pg-swatch__name', '一张卡片'));
        innerText.appendChild(h('span', 'pg-swatch__hint', '托着一组设置，放在冰晶上'));
        inner.appendChild(innerText);
        onIce.appendChild(inner);
        card('卡片', '', onIce, ['--nk-card', '--nk-card-edge', '--nk-card-shadow']);

        const litRow = h('div', 'nk pg-row');
        const lit = h('span', 'pg-lit');
        lit.appendChild(icon('chat'));
        lit.appendChild(h('span', '', '点亮的东西'));
        litRow.appendChild(lit);
        card('点亮', '开着、选中、当前所在', litRow, ['--nk-lit-a', '--nk-lit-b', '--nk-on-lit', '--nk-lit-shadow', '--nk-lit-glow']);

        const pawRow = h('div', 'nk nk-glass--ice pg-swatch pg-row');
        const knob = h('span', 'pg-knob');
        knob.appendChild(h('i', 'pg-paw'));
        pawRow.appendChild(knob);
        pawRow.appendChild(h('i', 'nk-pawmark is-on'));
        const pawText = h('div', 'pg-swatch__text');
        pawText.appendChild(h('span', 'pg-swatch__name', '肉垫 = 开着'));
        pawText.appendChild(h('span', 'pg-swatch__hint', '左：开关滑钮上的；右：勾选格里的'));
        pawRow.appendChild(pawText);
        card('暖的记号 · 肉垫', '', pawRow, ['--nk-pink', '--nk-on-lit-mark']);

        const starRow = h('div', 'nk nk-glass--sky pg-swatch pg-row');
        starRow.appendChild(h('i', 'nk-star pg-star-lg'));
        const cornered = h('span', 'pg-lit nk-starcorner', '当前所在');
        starRow.appendChild(cornered);
        card('星', '小记号、长在点亮的东西角上的那一颗', starRow, ['--nk-star', '--nk-star-corner']);
    }

    // ── 二、控件 ────────────────────────────────────────────
    function parseKey(event) {
        const key = event.key;
        if (['Control', 'Alt', 'Shift', 'Meta'].indexOf(key) >= 0) return null;
        const parts = [];
        if (event.ctrlKey) parts.push('Ctrl');
        if (event.altKey) parts.push('Alt');
        if (event.shiftKey) parts.push('Shift');
        if (event.metaKey) parts.push('Meta');
        parts.push(key === ' ' ? 'Space' : (key.length === 1 ? key.toUpperCase() : key));
        return parts.join('+');
    }

    function memoryVolume(max, base) {
        let volume = 100;
        let muted = false;
        const listeners = new Set();
        const tell = () => listeners.forEach((listener) => listener(true));
        return {
            max, base,
            get: () => volume,
            preview: (next) => { volume = next; },
            commit: (next) => { volume = next; tell(); },
            isMuted: () => muted,
            setMuted: (next) => { muted = next === true; tell(); },
            subscribe: (listener) => { listeners.add(listener); return () => listeners.delete(listener); }
        };
    }

    function buildControlSet(glass, title) {
        const box = h('div', `nk ${glass} pg-glass`);
        box.setAttribute('data-nk-menu-host', '');
        box.appendChild(h('h3', '', title));
        const row = (name, factory, fill) => {
            if (factory && !can(factory)) return;
            const line = h('div', 'pg-ctl');
            const label = h('div', 'pg-ctl__name', name);
            label.appendChild(h('small', '', factory ? `NekoUI.${factory}` : '类名'));
            const body = h('div', 'pg-ctl__body');
            line.appendChild(label);
            line.appendChild(body);
            box.appendChild(line);
            safe(`${title} · ${name}`, body, () => fill(body));
        };

        row('开关', 'createSwitch', (body) => {
            body.appendChild(UI().createSwitch({ checked: true, ariaLabel: '开着的开关' }).element);
            body.appendChild(UI().createSwitch({ checked: false, ariaLabel: '关着的开关' }).element);
            body.appendChild(UI().createSwitch({ checked: true, disabled: true, ariaLabel: '不能点的开关' }).element);
        });
        row('勾选格', 'createCheck', (body) => {
            const grid = h('div', 'nk-checks');
            grid.appendChild(UI().createCheck({ title: '屏幕分享', checked: true }).element);
            grid.appendChild(UI().createCheck({ title: '新闻网站', checked: false }).element);
            grid.appendChild(UI().createCheck({ title: '音乐推荐', hint: '带一句说明的格子', checked: true }).element);
            body.appendChild(grid);
            if (can('fitChecks')) UI().fitChecks(grid);
        });
        row('档位', 'createTrack', (body) => {
            body.appendChild(UI().createTrack({
                options: [{ value: 'low', label: '少' }, { value: 'mid', label: '适中' }, { value: 'high', label: '多' }],
                value: 'mid', ariaLabel: '搭话频率'
            }).element);
            body.appendChild(UI().createTrack({
                options: [{ value: 'a', label: '紧凑' }, { value: 'b', label: '完整' }],
                value: 'a', ariaLabel: '两档'
            }).element);
        });
        row('滑条', 'createSlider', (body) => {
            body.appendChild(UI().createSlider({ min: 0, max: 100, step: 1, value: 60, ariaLabel: '滑条' }).element);
        });
        row('音量（带增强区）', 'createVolume', (body) => {
            const control = UI().createVolume({ source: memoryVolume(200, 100), ariaLabel: '她的音量' });
            const line = h('span', 'pg-volline');
            [control.button, control.slider, control.value].forEach((part) => { if (part instanceof Node) line.appendChild(part); });
            body.appendChild(line);
        });
        row('下拉', 'createSelect', (body) => {
            body.appendChild(UI().createSelect({
                options: [
                    { value: 'zh', label: '简体中文' }, { value: 'en', label: 'English' }, { value: 'ja', label: '日本語' },
                    { value: 'ko', label: '한국어' }, { value: 'ru', label: 'Русский' }
                ],
                value: 'zh', ariaLabel: '语言'
            }).element);
        });
        row('输入框', 'createField', (body) => {
            body.appendChild(UI().createField({ type: 'text', value: 'neko.example.com', placeholder: '可信域名', ariaLabel: '文字' }).element);
            body.appendChild(UI().createField({ type: 'number', value: 48911, min: 1, max: 65535, ariaLabel: '端口' }).element);
        });
        row('键位框', 'createKeyRecorder', (body) => {
            const recorder = UI().createKeyRecorder({
                value: 'F2', ariaLabel: '键位', parse: parseKey, clearLabel: '清除',
                onRecord: (value) => recorder.setValue(value),
                onClear: () => recorder.setValue('')
            });
            body.appendChild(recorder.element);
        });
        row('音量条', 'createMeter', (body) => {
            const meter = UI().createMeter({ ariaLabel: '麦克风音量' });
            meter.set(35, 'normal');
            body.appendChild(meter.element);
            let timer = 0;
            const button = h('button', 'pg-btn', '让它动');
            button.type = 'button';
            button.addEventListener('click', () => {
                if (timer) { clearInterval(timer); timer = 0; button.textContent = '让它动'; meter.set(0, 'idle'); return; }
                button.textContent = '停';
                let t = 0;
                timer = setInterval(() => {
                    t += 1;
                    const level = Math.max(0, Math.min(100, 48 + 44 * Math.sin(t / 6) + 14 * Math.sin(t / 1.7)));
                    meter.set(level, level > 92 ? 'clipping' : level > 80 ? 'high' : level < 14 ? 'low' : 'normal');
                }, 80);
            });
            body.appendChild(button);
        });
        row('折叠组', 'createDisclosure', (body) => {
            const group = UI().createDisclosure({ title: '改了要重启', hint: '点标题展开' });
            group.body.appendChild(h('p', 'pg-note', '折叠组里放的是不常动的设置。'));
            body.appendChild(group.element);
        });
        row('按钮', 'createButton', (body) => {
            [['primary', '主按钮'], ['secondary', '次按钮'], ['tonal', '浅底'], ['ghost', '幽灵'], ['danger', '危险']].forEach(([variant, label]) => {
                const button = UI().createButton({ variant, label });
                if (variant === 'primary') button.addEventListener('click', () => flash(button));
                body.appendChild(button);
            });
            body.appendChild(UI().createButton({ variant: 'primary', size: 'sm', label: '小' }));
            body.appendChild(UI().createButton({ variant: 'primary', size: 'lg', label: '大' }));
            body.appendChild(UI().createButton({ variant: 'secondary', icon: 'external', label: '带图标' }));
            body.appendChild(UI().createButton({ variant: 'primary', label: '不能点', disabled: true }));
        });
        row('图标钮', null, (body) => {
            [['nk-iconbtn nk-iconbtn--sm', 'moon'], ['nk-iconbtn', 'gear'], ['nk-iconbtn nk-iconbtn--lg', 'mic'], ['nk-iconbtn nk-iconbtn--solid', 'star']].forEach(([className, name]) => {
                const button = h('button', className);
                button.type = 'button';
                button.setAttribute('aria-label', name);
                button.appendChild(icon(name));
                body.appendChild(button);
            });
        });
        return box;
    }

    function buildControls(host) {
        host.appendChild(buildControlSet('nk-glass--sky', '放在晴空上（星辉里是夜空）'));
        host.appendChild(buildControlSet('nk-glass--ice', '放在冰晶上（星辉里是暗玻璃）'));
    }

    // ── 设置的两种来源 ──────────────────────────────────────
    // 没壳：浏览器里的样子。值在这张页面的内存里，照 tests/frontend/test_settings_store_window.py 的那一份
    const MEMORY_VALUES = {
        proactiveChatEnabled: true, proactiveChatInterval: 15,
        proactiveVisionChatEnabled: true, proactiveNewsChatEnabled: false, proactiveCommunityChatEnabled: false,
        proactiveVideoChatEnabled: true, proactivePersonalChatEnabled: false, proactiveMusicEnabled: true,
        proactiveMemeEnabled: true, proactiveMiniGameInviteEnabled: true, proactiveTheaterInviteEnabled: false,
        allowInterrupt: true, mergeMessagesEnabled: false, textGuardMaxLength: 300,
        focusCognitionEnabled: true, autoMemoryRecallEnabled: true, slopFilterEnabled: true, activityContextPromptEnabled: true,
        proactiveVisionEnabled: true, proactiveVisionInterval: 15, captureSelfUiMaskEnabled: true,
        avatarReactionBubbleEnabled: true, mouseTrackingEnabled: true, live2dFullscreenTrackingEnabled: false,
        lockedHoverFadeEnabled: true, modelClickShakeEnabled: true, renderQuality: 'medium', targetFrameRate: 60,
        autoCatEnabled: true, gravityCatEnabled: false, catAudioEnabled: true,
        speakerVolume: 100, speakerMuted: false, sfxVolume: 100, sfxMuted: false, spatialAudioEnabled: true,
        noiseReductionEnabled: true, microphoneGainDb: 0, selectedMicrophoneId: '', selectedSpeakerId: '',
        independentAsrEnabled: false, voiceInputResourceOptimizationEnabled: true, independentAsrProviderPreference: 'auto',
        asrState: { supported: true, slotActive: false, slotUnavailable: false, callActive: false, pendingNextCall: false, blockedThisCall: false, localAsrAvailable: false },
        subtitleEnabled: false, userLanguage: 'zh', subtitleOpacity: 95, subtitleFontSize: 26, subtitleColorScheme: 'default', subtitleDanmakuMode: false,
        menuOpacity: 100, chatOpacity: 100, communityEntryHidden: false, forgeDropEffectsEnabled: true,
        visitEnabled: false, visitVoiceEnabled: true, autostartEnabled: false, autostartSupported: false
    };
    const memoryValues = JSON.parse(JSON.stringify(MEMORY_VALUES));
    const THEME_KEYS = ['theme', 'palette', 'paletteOptions'];
    const ownKey = (key) => Object.prototype.hasOwnProperty.call(memoryValues, key);
    const memoryProvider = {
        name: 'playground-memory',
        keys: () => Object.keys(memoryValues).concat(THEME_KEYS),
        has: (key) => THEME_KEYS.indexOf(key) >= 0 || ownKey(key),
        isAvailable: (key) => THEME_KEYS.indexOf(key) >= 0 || ownKey(key),
        settlesLater: () => false,
        get: (key) => {
            if (key === 'theme') return theme.name();
            if (key === 'palette') return theme.skin();
            // 设置里只列放出的配色，和产品一样（顶栏那一排才列全部）
            if (key === 'paletteOptions') return theme.skins().filter((entry) => entry.released);
            return memoryValues[key];
        },
        preview: (key, value) => { if (ownKey(key)) memoryValues[key] = value; },
        set: (key, value) => {
            if (key === 'theme') { theme.set(value); return Promise.resolve(true); }
            if (key === 'palette') return Promise.resolve(theme.setSkin(value) === true);
            if (key === 'paletteOptions') return Promise.resolve(false);
            if (!ownKey(key)) return Promise.resolve(false);
            memoryValues[key] = value;
            return Promise.resolve(true);
        },
        read: () => Promise.resolve(Object.assign({ provider: 'playground-memory', theme: theme.name() }, memoryValues))
    };

    let source = 'shell';
    function useSource(kind) {
        const settings = store();
        if (!settings) return;
        const fake = fakeShell();
        if (kind === 'shell' && fake) {
            settings.use(null);          // 先回到页面自己的来源：假壳只在没有别的来源时才肯换进去
            fake.install();
            source = 'shell';
        } else {
            if (fake) fake.uninstall();
            settings.use(memoryProvider);
            source = 'memory';
        }
    }

    // 主题和设置里的「主题」是一回事：谁改了都要对齐
    function wireTheme() {
        const settings = store();
        if (settings) {
            settings.subscribe(() => {
                const value = settings.get('theme');
                if ((value === 'dark' || value === 'light') && value !== theme.name()) theme.set(value);
            });
        }
        theme.onChange((next) => {
            const fake = fakeShell();
            if (source === 'shell' && fake && fake.state && fake.state.darkMode !== (next === 'dark')) {
                fake.patchSnapshot({ appearanceMode: next, darkMode: next === 'dark' });
                fake.pushChange();
            } else if (settings) {
                // 同一种底上换了一套配色（比如星辉换黑金），或者用的是内存里的来源：来源自己不知道，告诉界面重画
                settings.notifyExternalChange('theme');
                settings.notifyExternalChange('palette');
            }
        });
    }

    // ── 三、面板 ────────────────────────────────────────────
    const PREFIX = 'live2d';
    let lastSection = 'chat';
    let stage = null;

    function openStage(section) {
        const menu = window.NekoAvatarMenu;
        if (!menu || !stage) return;
        const empty = stage.querySelector('.pg-stage__empty');
        if (empty) empty.remove();
        const made = menu.openSettings(null, PREFIX, section || lastSection || 'chat');
        const scrim = made instanceof Node ? made : document.querySelector('.nk-set-scrim.neko-dialog-overlay');
        // 真页面里它盖住整页；这里把它挪进一个框里，免得把这张页面挡住
        if (scrim && scrim.parentNode !== stage) stage.appendChild(scrim);
    }

    function buildSettingsStage() {
        stage = document.getElementById('pg-settings-stage');
        window.addEventListener('neko-settings-section-changed', (event) => {
            if (event.detail && event.detail.section) lastSection = event.detail.section;
        });
        window.addEventListener('neko-settings-window-closed', () => {
            if (stage.querySelector('.pg-stage__empty')) return;
            const empty = h('div', 'pg-stage__empty');
            const button = h('button', 'pg-btn', '设置窗口关掉了，点这里重新打开');
            button.type = 'button';
            button.addEventListener('click', () => openStage());
            empty.appendChild(button);
            stage.appendChild(empty);
        });
        const picker = document.getElementById('pg-source');
        const paint = () => picker.querySelectorAll('button').forEach((button) => {
            button.setAttribute('aria-pressed', String(button.getAttribute('data-source') === source));
        });
        if (!fakeShell()) picker.querySelector('[data-source="shell"]').disabled = true;
        picker.addEventListener('click', (event) => {
            const button = event.target.closest('button[data-source]');
            if (!button || button.disabled) return;
            useSource(button.getAttribute('data-source'));
            paint();
            openStage();
        });
        document.getElementById('pg-reopen').addEventListener('click', () => openStage());
        paint();
        openStage('chat');
    }

    // 旧开关项：真页面里是 static/avatar/avatar-ui-popup.js 的 createSettingsToggleItem 建的（那个脚本这里不加载）。
    // 这里照它的结构建一个：[藏起来的 checkbox][label][滑块（里面一个滑钮）]，值存在当前的来源里
    function fakeToggleItem(config) {
        const item = h('div', `${PREFIX}-toggle-item ${PREFIX}-toggle-item-slider`);
        item.id = `${PREFIX}-toggle-${config.id}`;
        item.setAttribute('role', 'switch');
        item.tabIndex = 0;
        item.setAttribute('aria-label', config.label);
        item.style.padding = '8px 12px';
        const checkbox = h('input');
        checkbox.type = 'checkbox';
        checkbox.id = `${PREFIX}-${config.id}`;
        checkbox.setAttribute('aria-hidden', 'true');
        checkbox.tabIndex = -1;
        Object.assign(checkbox.style, { position: 'absolute', width: '1px', height: '1px', margin: '-1px', padding: '0', overflow: 'hidden', clip: 'rect(0, 0, 0, 0)', border: '0' });
        const label = h('label', `${PREFIX}-toggle-label`, config.label);
        Object.assign(label.style, { cursor: 'pointer', userSelect: 'none', fontSize: '13px', display: 'flex', alignItems: 'center', lineHeight: '1', height: '20px' });
        const indicator = h('div', `${PREFIX}-toggle-indicator ${PREFIX}-toggle-slider`);
        indicator.setAttribute('role', 'presentation');
        indicator.setAttribute('aria-hidden', 'true');
        indicator.appendChild(h('div', `${PREFIX}-toggle-checkmark ${PREFIX}-toggle-thumb`));
        item.appendChild(checkbox);
        item.appendChild(label);
        item.appendChild(indicator);

        const key = config.storageKey;
        let local = true;
        const usable = () => !!store() && !!key && store().isAvailable(key);
        const read = () => (usable() ? store().get(key) === true : local);
        const paint = () => {
            const on = read();
            checkbox.checked = on;
            item.setAttribute('aria-checked', String(on));
            indicator.setAttribute('aria-checked', String(on));
        };
        const toggle = () => {
            const next = !read();
            if (usable()) store().set(key, next).then(paint, paint);
            else { local = next; paint(); }
        };
        item.addEventListener('click', toggle);
        item.addEventListener('keydown', (event) => {
            if (event.key !== 'Enter' && event.key !== ' ') return;
            event.preventDefault();
            toggle();
        });
        if (store()) store().subscribe(paint);
        paint();
        return item;
    }

    function buildOrb(id, iconName, title, active) {
        const wrap = h('div');
        wrap.setAttribute('data-nk-orb-wrap', id);
        const button = h('div', `${PREFIX}-floating-btn nk-orb`);
        button.id = `${PREFIX}-btn-${id}`;
        button.setAttribute('data-nk-orb', id);
        button.setAttribute('role', 'button');
        button.tabIndex = 0;
        button.setAttribute('aria-label', title);
        button.setAttribute('data-active', active ? 'true' : 'false');
        const face = h('span', 'nk-orb__face');
        face.setAttribute('aria-hidden', 'true');
        button.appendChild(face);
        const layers = h('span', 'nk-orb__icons');
        const create = (className) => (window.NekoIcons && typeof window.NekoIcons.create === 'function'
            ? window.NekoIcons.create(iconName, { className })
            : h('span', className));
        layers.appendChild(create('nk-orb__icon nk-orb__icon--off'));
        layers.appendChild(create('nk-orb__icon nk-orb__icon--on'));
        button.appendChild(layers);
        const flip = () => button.setAttribute('data-active', button.getAttribute('data-active') === 'true' ? 'false' : 'true');
        button.addEventListener('click', flip);
        button.addEventListener('keydown', (event) => {
            if (event.key !== 'Enter' && event.key !== ' ') return;
            event.preventDefault();
            flip();
        });
        wrap.appendChild(button);
        return { wrap, button };
    }

    // 一张不请求任何文件的图：锁那颗圆钮的样式是从「哪张图不透明」里读状态的
    const BLANK_IMAGE = 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==';
    function buildLock() {
        const lock = h('div');
        lock.id = `${PREFIX}-lock-icon`;
        lock.setAttribute('role', 'button');
        lock.tabIndex = 0;
        lock.setAttribute('aria-label', '锁定');
        const locked = h('img');
        locked.src = `${BLANK_IMAGE}#/locked_icon`;
        locked.alt = '';
        locked.style.opacity = '1';
        const unlocked = h('img');
        unlocked.src = `${BLANK_IMAGE}#/unlocked_icon`;
        unlocked.alt = '';
        unlocked.style.opacity = '0';
        lock.appendChild(locked);
        lock.appendChild(unlocked);
        lock.addEventListener('click', () => {
            const on = locked.style.opacity === '1';
            locked.style.opacity = on ? '0' : '1';
            unlocked.style.opacity = on ? '1' : '0';
        });
        return lock;
    }

    function buildSide() {
        const host = document.getElementById('pg-side');
        const orbs = h('div', `nk-orbs-host ${PREFIX}-floating-buttons`);
        const list = [
            ['mic', 'mic', '语音', false],
            ['screen', 'screen', '屏幕分享', false],
            ['agent', 'bolt', '喵能力', false],
            ['settings', 'star', '设置', true],
            ['social', 'planet', '喵宇宙', false],
            ['goodbye', 'cat-sleep', '请她离开', false]
        ];
        list.forEach(([id, iconName, title, active]) => {
            orbs.appendChild(buildOrb(id, iconName, title, active).wrap);
        });
        orbs.appendChild(buildLock());
        host.appendChild(orbs);

        // 快捷面板：真的建法，配一个最小的假管理器（只会建那两行旧开关）
        const popup = h('div', `${PREFIX}-popup`);
        popup.id = `${PREFIX}-popup-settings`;
        orbs.appendChild(popup);   // 真页面里它挂在「设置」那颗圆钮旁边，位置由别的脚本算；这里固定在圆钮栏左边
        safe('快捷面板', popup, () => {
            const menu = window.NekoAvatarMenu;
            if (!menu || typeof menu.buildQuickPanel !== 'function') throw new Error('NekoAvatarMenu.buildQuickPanel 不在');
            menu.buildQuickPanel({ _createSettingsToggleItem: fakeToggleItem, closePopupById: () => {} }, PREFIX, popup);
            if (typeof popup._nkQuickSync === 'function') {
                theme.onChange(() => popup._nkQuickSync());
            }
        });
        // 磁贴在真页面里会打开设置窗口或别的页面；这里「角色」「外观」「设置」打开下面那个设置窗口，别的只说一句
        const sections = { [`${PREFIX}-menu-character`]: 'character', [`${PREFIX}-menu-appearance`]: 'appearance', [`${PREFIX}-menu-all-settings`]: 'chat' };
        const onTile = (event) => {
            const tile = event.target.closest('.nk-tile');
            if (!tile) return;
            if (event.type === 'keydown' && event.key !== 'Enter' && event.key !== ' ') return;
            event.stopPropagation();
            event.preventDefault();
            const section = sections[tile.id];
            if (section) {
                openStage(section);
                document.getElementById('pg-settings-stage').scrollIntoView({ behavior: 'smooth', block: 'center' });
            } else {
                toast('这一格在真页面里会打开别的页面，体验页里不跳转');
            }
        };
        popup.addEventListener('click', onTile, true);
        popup.addEventListener('keydown', onTile, true);

        const desk = document.getElementById('pg-side-desk');
        const picker = document.getElementById('pg-desk-pick');
        const paint = () => picker.querySelectorAll('button').forEach((button) => {
            button.setAttribute('aria-pressed', String((button.getAttribute('data-desk') || '') === (desk.getAttribute('data-desk') || '')));
        });
        picker.addEventListener('click', (event) => {
            const button = event.target.closest('button[data-desk]');
            if (!button) return;
            const value = button.getAttribute('data-desk');
            if (value) desk.setAttribute('data-desk', value);
            else desk.removeAttribute('data-desk');
            paint();
        });
        paint();
    }

    // ── 四、动效台 · 并排对比 ────────────────────────────────
    // 同一组东西摆两份：左边那一块容器上挂晴窗的属性，右边挂星辉的；主题变量在各自的容器上重新算，所以和顶栏选的是哪一套无关。
    // 一组按钮同时驱动两边。调节面板里调过的数值也送进来：晴窗调的进左边，星辉调的进右边。
    const COMPARE = [
        { skin: 'qingchuang', base: 'light', title: '晴窗', word: '漫', note: '光从窗外漫进来：铺过去、浮上来，慢、不闪' },
        { skin: 'xinghui', base: 'dark', title: '星辉', word: '点', note: '光从她身上点起来：一下就亮，余辉慢慢收，有星芒' }
    ];
    function buildCompare(host, card, bar, action) {
        const box = card('并排对比', '晴窗是「漫」，星辉是「点」', '同一组东西摆两份，左边晴窗、右边星辉。下面这一排按钮同时驱动两边，点一下就能看到两边动得哪里不一样；也可以直接点里面的东西。顶栏的「慢放」对它也生效。');
        box.classList.add('pg-fxcard--wide');
        const stage = h('div', 'pg-cmp');
        box.appendChild(stage);
        // 过渡、动画都先停掉再改状态：把东西悄悄拨回「关着」，好从头再播一遍
        const quietly = (node, change) => {
            node.classList.add('pg-notrans');
            change();
            void node.offsetWidth;
            node.classList.remove('pg-notrans');
        };

        const sides = COMPARE.map((entry) => {
            const side = h('div', 'pg-cmp__side nk');
            side.setAttribute('data-theme', entry.base);
            side.setAttribute('data-nk-palette', entry.skin);
            side.setAttribute('data-pg-side', entry.skin);
            const name = h('div', 'pg-cmp__name');
            name.appendChild(h('b', '', `${entry.title} · ${entry.word}`));
            name.appendChild(h('span', '', entry.note));
            side.appendChild(name);
            const body = h('div', 'pg-cmp__body');
            side.appendChild(body);

            // 一块晴空（夜空）：三个导航项、一颗圆钮
            const sky = h('div', 'nk-glass--sky pg-cmp__sky');
            const scrim = h('div', 'nk nk-set-scrim pg-mini-scrim');
            const nav = h('div', 'pg-mini-nav');
            const items = [['chat', '对话'], ['mic', '语音'], ['cat', '形象']].map(([iconName, label], index) => {
                const button = h('button', 'nk-set__navbtn');
                button.type = 'button';
                button.appendChild(icon(iconName));
                button.appendChild(h('span', '', label));
                if (index === 0) { button.setAttribute('aria-current', 'page'); button.classList.add('nk-starcorner'); }
                nav.appendChild(button);
                return button;
            });
            const pick = (target) => {
                items.forEach((button) => { button.removeAttribute('aria-current'); button.classList.remove('nk-starcorner'); });
                target.setAttribute('aria-current', 'page');
                target.classList.add('nk-starcorner');
                flash(target);
            };
            items.forEach((button) => button.addEventListener('click', () => pick(button)));
            scrim.appendChild(nav);
            sky.appendChild(scrim);
            const orbs = h('div', 'nk-orbs-host');
            const orb = buildOrb(`cmp-${entry.skin}`, 'star', '演示用的圆钮', false);
            orb.button.removeAttribute('id');
            orbs.appendChild(orb.wrap);
            sky.appendChild(orbs);
            body.appendChild(sky);

            // 一块冰晶（暗玻璃）上的一张卡：开关、档位、两个勾选格、主按钮
            const ice = h('div', 'nk-glass--ice pg-cmp__ice');
            const sheet = h('div', 'nk-card pg-cmp__card');
            const row = (label, node) => {
                const line = h('div', 'pg-cmp__row');
                line.appendChild(h('span', '', label));
                line.appendChild(node);
                sheet.appendChild(line);
            };
            const toggle = can('createSwitch') ? UI().createSwitch({ checked: false, ariaLabel: '演示用的开关' }) : null;
            if (toggle) row('看屏幕', toggle.element);
            const track = can('createTrack') ? UI().createTrack({
                options: [{ value: 'low', label: '少' }, { value: 'mid', label: '适中' }, { value: 'high', label: '多' }],
                value: 'low', ariaLabel: '演示用的档位'
            }) : null;
            if (track) row('搭话频率', track.element);
            const checks = h('div', 'nk-checks');
            const boxes = can('createCheck') ? [
                UI().createCheck({ title: '屏幕分享', checked: false }),
                UI().createCheck({ title: '音乐推荐', checked: true })
            ] : [];
            boxes.forEach((entryBox) => checks.appendChild(entryBox.element));
            sheet.appendChild(checks);
            const primary = can('createButton') ? UI().createButton({ variant: 'primary', label: '保存' }) : null;
            if (primary) {
                primary.addEventListener('click', () => flash(primary));
                const line = h('div', 'pg-cmp__row pg-cmp__row--end');
                line.appendChild(primary);
                sheet.appendChild(line);
            }
            ice.appendChild(sheet);
            body.appendChild(ice);

            // 一块能出现的小面板：外壳加 nk-shell-enter，里面的内容加 nk-surface-enter，标题那一行再加 nk-streak-enter
            const panel = h('div', 'nk-glass--sky pg-cmp__panel');
            const title = h('div', 'pg-cmp__ptitle');
            title.appendChild(h('i', 'nk-star nk-star--mark nk-star--idle'));
            title.appendChild(h('span', '', '一块面板'));
            const lines = [title, h('div', 'pg-cmp__pline', '外壳出现的那一下'), h('div', 'pg-cmp__pline', '内容随后跟上')];
            lines.forEach((line) => panel.appendChild(line));
            body.appendChild(panel);

            const run = {
                toggle: () => {
                    if (!toggle) return;
                    const input = toggle.input || toggle.element;
                    if (input.checked) quietly(input, () => toggle.setChecked(false));
                    input.click();
                },
                track: () => {
                    if (!track) return;
                    const stops = Array.from(track.element.querySelectorAll('button'));
                    const at = stops.findIndex((stop) => stop.getAttribute('aria-checked') === 'true');
                    const next = stops[(at + 1) % stops.length];
                    next.click();
                    // 档位认的是指针事件的话，点击不会换档：那就直接设值再点亮
                    if (next.getAttribute('aria-checked') !== 'true' && typeof track.setValue === 'function') {
                        track.setValue(['low', 'mid', 'high'][(at + 1) % stops.length]);
                        flash(track.element.querySelector('button[aria-checked="true"]'));
                    }
                },
                check: () => {
                    const first = boxes[0];
                    if (!first) return;
                    if (first.input.checked) quietly(first.element, () => { first.input.checked = false; });
                    first.input.click();
                },
                uncheck: () => {
                    const first = boxes[0];
                    if (!first) return;
                    if (!first.input.checked) quietly(first.element, () => { first.input.checked = true; });
                    first.input.click();
                },
                nav: () => {
                    const at = items.findIndex((button) => button.getAttribute('aria-current') === 'page');
                    pick(items[(at + 1) % items.length]);
                },
                orb: () => {
                    quietly(orb.button, () => orb.button.setAttribute('data-active', 'false'));
                    orb.button.setAttribute('data-active', 'true');
                },
                button: () => flash(primary),
                panel: () => {
                    quietly(panel, () => {
                        panel.classList.remove('nk-shell-enter');
                        lines.forEach((line) => line.classList.remove('nk-surface-enter', 'nk-streak-enter'));
                    });
                    panel.classList.add('nk-shell-enter');
                    lines.forEach((line) => line.classList.add('nk-surface-enter'));
                    title.classList.add('nk-streak-enter');
                }
            };
            stage.appendChild(side);
            return { entry, side, run, applied: new Set() };
        });

        // 调节面板里调过的数值：写在 <html> 上的那一份只管顶栏选中的那一套；这里按配色各送进各自的那一块
        const feed = () => sides.forEach((one) => {
            one.applied.forEach((name) => one.side.style.removeProperty(name));
            one.applied.clear();
            Object.keys(tuned[one.entry.skin] || {}).forEach((name) => {
                one.side.style.setProperty(name, tuned[one.entry.skin][name]);
                one.applied.add(name);
            });
        });
        afterTune.push(feed);
        afterTheme.push(feed);
        feed();

        const ACTS = [
            ['toggle', '拨开关'], ['track', '换一档'], ['check', '勾一个'], ['uncheck', '取消勾选'], ['nav', '切导航'],
            ['orb', '点亮圆钮'], ['button', '主按钮'], ['panel', '面板出现']
        ];
        const fire = (name) => sides.forEach((one) => { try { one.run[name](); } catch (error) { console.error('[体验页] 并排对比', name, error); } });
        const buttons = bar(box);
        ACTS.forEach(([name, label]) => action(buttons, label, () => fire(name)));
        action(buttons, '全部来一遍', () => ACTS.forEach(([name], index) => setTimeout(() => fire(name), index * 900)));
        window.__pgCompare = { fire, acts: ACTS.map(([name]) => name), sides: sides.map((one) => one.side) };
    }

    // ── 四、动效台 ──────────────────────────────────────────
    let breatheFast = false;
    function buildMotion(host) {
        const card = (title, code, text) => {
            const box = h('article', 'pg-fxcard');
            const head = h('h3', '', title);
            head.appendChild(h('code', '', code));
            box.appendChild(head);
            box.appendChild(h('p', 'pg-note', text));
            host.appendChild(box);
            return box;
        };
        const bar = (box) => { const node = h('div', 'pg-bar'); box.appendChild(node); return node; };
        const action = (parent, label, run) => {
            const button = h('button', 'pg-btn', label);
            button.type = 'button';
            button.addEventListener('click', run);
            parent.appendChild(button);
            return button;
        };
        const replayClass = (node, className) => {
            node.classList.remove(className);
            void node.offsetWidth;
            node.classList.add(className);
        };

        // 并排对比：同一组东西摆两份，左边晴窗、右边星辉，一组按钮同时驱动两边
        safe('动效台 · 并排对比', host, () => buildCompare(host, card, bar, action));

        // 刚刚被点亮
        safe('动效台 · 刚刚被点亮', host, () => {
            const box = card('刚刚被点亮', 'NekoUI.flash', '一个东西「刚刚被点亮」的那一刻。晴窗：渐变从左往右铺过去，最前面带一道柔光（nk-wash）；圆的东西从中心漫开（nk-bloom）。星辉：一下就亮，过曝一下，外面一圈金光散开再慢慢收（nk-flare）。用法：NekoUI.flash(元素)。');
            const demo = h('div', 'nk nk-glass--sky pg-fxdemo');
            const toggle = can('createSwitch') ? UI().createSwitch({ checked: true, ariaLabel: '演示用的开关' }) : null;
            if (toggle) demo.appendChild(toggle.element);

            const scrim = h('div', 'nk nk-set-scrim pg-mini-scrim');
            const nav = h('div', 'pg-mini-nav');
            const items = [['chat', '对话'], ['mic', '语音']].map(([iconName, label], index) => {
                const button = h('button', 'nk-set__navbtn');
                button.type = 'button';
                button.appendChild(icon(iconName));
                button.appendChild(h('span', '', label));
                if (index === 0) { button.setAttribute('aria-current', 'page'); button.classList.add('nk-starcorner'); }
                nav.appendChild(button);
                return button;
            });
            const pick = (target) => {
                items.forEach((button) => {
                    button.removeAttribute('aria-current');
                    button.classList.remove('nk-starcorner');
                });
                target.setAttribute('aria-current', 'page');
                target.classList.add('nk-starcorner');
                flash(target);
            };
            items.forEach((button) => button.addEventListener('click', () => pick(button)));
            scrim.appendChild(nav);
            demo.appendChild(scrim);

            const orbs = h('div', 'nk-orbs-host');
            const orb = buildOrb('fx-glint', 'star', '演示用的圆钮', true);
            orb.button.removeAttribute('id');
            orbs.appendChild(orb.wrap);
            demo.appendChild(orbs);

            const primary = can('createButton') ? UI().createButton({ variant: 'primary', label: '主按钮' }) : null;
            if (primary) { primary.addEventListener('click', () => flash(primary)); demo.appendChild(primary); }
            box.appendChild(demo);

            const buttons = bar(box);
            action(buttons, '再播一次（四个一起）', () => {
                if (toggle) { toggle.setChecked(true); flash(toggle.input || toggle.element); }
                pick(items.find((button) => button.getAttribute('aria-current') === 'page') || items[0]);
                orb.button.setAttribute('data-active', 'false');
                void orb.button.offsetWidth;
                orb.button.setAttribute('data-active', 'true');
                flash(primary);
            });
            buttons.appendChild(h('span', 'pg-note', '也可以直接点它们：拨开开关、换导航项、点亮圆钮。'));
        });

        // 踩爪印：勾选格专属
        safe('动效台 · 踩爪印', host, () => {
            const box = card('踩爪印', 'nk-paw-stamp', '勾选格专属：她踩了一个爪印。勾上的那一刻，猫爪从上面落下来（略大、略歪，落到位），底下的投影跟着从淡到实，格子被踩得微微一沉再回来；取消时猫爪抬起来，比踩下去快。晴窗是轻轻踩下去；星辉是啪地按上去，随后过曝、金光散开。只在用户点的时候播。');
            const demo = h('div', 'nk nk-glass--ice pg-fxdemo');
            const sheet = h('div', 'nk-card pg-pawcard');
            const checks = h('div', 'nk-checks');
            const boxes = can('createCheck') ? ['屏幕分享', '新闻网站', '喵宇宙', '音乐推荐'].map((title, index) => UI().createCheck({ title, checked: index !== 2 })) : [];
            boxes.forEach((one) => checks.appendChild(one.element));
            sheet.appendChild(checks);
            demo.appendChild(sheet);
            box.appendChild(demo);
            const buttons = bar(box);
            const each = (want) => boxes.forEach((one, index) => setTimeout(() => { if (one.input.checked !== want) one.input.click(); }, index * 220));
            action(buttons, '挨个踩一遍', () => {
                boxes.forEach((one) => {
                    if (!one.input.checked) return;
                    one.element.classList.add('pg-notrans');
                    one.input.checked = false;
                    void one.element.offsetWidth;
                    one.element.classList.remove('pg-notrans');
                });
                each(true);
            });
            action(buttons, '挨个抬起来', () => each(false));
            buttons.appendChild(h('span', 'pg-note', '也可以直接点格子。'));
        });

        // 面板出现
        safe('动效台 · 面板出现', host, () => {
            const box = card('面板出现', 'nk-rise', '晴窗：内容从下面慢慢浮上来加淡入；外壳上一道很宽很淡的斜光横穿整块玻璃（看上面的并排对比，或者把设置窗口关掉再打开）。星辉：不位移，描边先亮起来，内容随后从暗处显出来，一道流光划过标题。收起是往下沉一点淡出。');
            const demo = h('div', 'pg-desk pg-fxdemo');
            const panel = h('div', 'nk nk-glass--sky pg-risebox is-in');
            panel.appendChild(h('b', '', '一块面板'));
            panel.appendChild(h('span', '', '它出现和收起的样子'));
            demo.appendChild(panel);
            box.appendChild(demo);
            const buttons = bar(box);
            action(buttons, '出现', () => { panel.classList.remove('is-out'); replayClass(panel, 'is-in'); });
            action(buttons, '收起', () => { panel.classList.remove('is-in'); replayClass(panel, 'is-out'); });
            action(buttons, '设置窗口：关掉再打开', () => {
                const menu = window.NekoAvatarMenu;
                if (!menu) return;
                menu.closeSettings();
                setTimeout(() => openStage(), 700);
                document.getElementById('pg-settings-stage').scrollIntoView({ behavior: 'smooth', block: 'center' });
            });
        });

        // 呼吸
        safe('动效台 · 呼吸', host, () => {
            const box = card('呼吸', 'nk-breathe', '一屏只有一处在动。晴窗：玻璃上的折光图一明一暗，一个来回 8 秒。星辉：没有折光图，动的是她身边亮着的那颗圆钮的柔光；另外面板标题旁的那颗星隔十几秒自己闪一下。');
            const demo = h('div', 'pg-desk pg-fxdemo');
            const glass = h('div', 'nk nk-glass--sky nk-glass--breathe pg-breathebox');
            glass.appendChild(h('span', 'pg-day-only', '这块玻璃上的折光在呼吸'));
            glass.appendChild(h('span', 'pg-night-only', '星辉里玻璃不动，看右边那颗圆钮的柔光'));
            demo.appendChild(glass);
            const orbs = h('div', 'nk-orbs-host');
            const orb = buildOrb('fx-breathe', 'star', '亮着的圆钮', true);
            orb.button.removeAttribute('id');
            orbs.appendChild(orb.wrap);
            demo.appendChild(orbs);
            box.appendChild(demo);
            const buttons = bar(box);
            const label = h('label', 'pg-check');
            const input = h('input');
            input.type = 'checkbox';
            input.addEventListener('change', () => { breatheFast = input.checked; kickRates(); });
            label.appendChild(input);
            label.appendChild(document.createTextNode(' 快进 8 倍看清楚'));
            buttons.appendChild(label);
        });

        // 星闪
        safe('动效台 · 星闪', host, () => {
            const box = card('星', 'nk-twinkle / nk-starburst', '星在「被点亮」的那一刻动一下。晴窗：轻轻转四分之一圈（nk-twinkle）。星辉：迸一下星芒，放大、四个尖伸长再落回，旁边散开两三颗小星点（nk-starburst、nk-sparks）。星是星辉的主角。');
            const demo = h('div', 'nk nk-glass--ice pg-fxdemo');
            const track = can('createTrack') ? UI().createTrack({
                options: [{ value: 'low', label: '少' }, { value: 'mid', label: '适中' }, { value: 'high', label: '多' }],
                value: 'mid', ariaLabel: '演示用的档位'
            }) : null;
            if (track) demo.appendChild(track.element);
            const primary = can('createButton') ? UI().createButton({ variant: 'primary', label: '角上有星' }) : null;
            if (primary) { primary.addEventListener('click', () => flash(primary)); demo.appendChild(primary); }
            const star = h('i', 'nk-star pg-star-lg pg-twinkle');
            star.style.color = 'var(--nk-primary)';
            demo.appendChild(star);
            box.appendChild(demo);
            const buttons = bar(box);
            action(buttons, '再播一次', () => {
                if (track) flash(track.element.querySelector('button[aria-checked="true"]'));
                flash(primary);
                replayClass(star, 'is-on');
            });
            buttons.appendChild(h('span', 'pg-note', '也可以直接点档位换一档。'));
        });
    }

    // ── 顶栏：主题、慢放、减少动效 ───────────────────────────
    let slow = false;
    let rateLoopOn = false;
    function rateLoop() {
        document.getAnimations().forEach((animation) => {
            let rate = slow ? 0.25 : 1;
            if (breatheFast && animation.animationName === 'nk-breathe') rate *= 8;
            if (animation.playbackRate !== rate) animation.playbackRate = rate;
        });
        if (slow || breatheFast) requestAnimationFrame(rateLoop);
        else rateLoopOn = false;
    }
    function kickRates() {
        if (rateLoopOn) return;
        rateLoopOn = true;
        requestAnimationFrame(rateLoop);
    }

    function buildTop() {
        const picker = document.getElementById('pg-theme');
        // 顶栏这一排列的是登记表里的每一套，做好了还没放出的也在（标「未放出」）；设置窗口里只列放出的
        picker.replaceChildren();
        SKIN_LIST.forEach((entry) => {
            const tail = (entry.base === 'dark' ? '夜间' : '日间') + (entry.released ? '' : '，未放出');
            const button = h('button', '', `${entry.label}（${tail}）`);
            button.type = 'button';
            button.setAttribute('data-theme-pick', entry.id);
            picker.appendChild(button);
        });
        const paint = () => picker.querySelectorAll('button').forEach((button) => {
            button.setAttribute('aria-pressed', String(button.getAttribute('data-theme-pick') === theme.skin()));
        });
        picker.addEventListener('click', (event) => {
            const button = event.target.closest('button[data-theme-pick]');
            if (button) theme.setSkin(button.getAttribute('data-theme-pick'));
        });
        theme.onChange((nextBase, previousBase, next, previous) => {
            // 调过的变量是写在 <html> 的内联样式上的，会盖过每一套：把上一套调的摘掉，换上这一套调的
            Object.keys(tuned[previous] || {}).forEach((name) => root.style.removeProperty(name));
            Object.keys(tuned[next] || {}).forEach((name) => root.style.setProperty(name, tuned[next][name]));
            paint();
            afterTheme.forEach((fn) => fn());
        });
        paint();

        document.getElementById('pg-slow').addEventListener('change', (event) => {
            slow = event.target.checked;
            kickRates();
        });

        const chip = document.getElementById('pg-reduced');
        const query = window.matchMedia('(prefers-reduced-motion: reduce)');
        const tell = () => {
            chip.setAttribute('data-on', String(query.matches));
            chip.textContent = query.matches
                ? '系统开着「减少动效」：扫光、呼吸、星闪都不会播'
                : '系统没开「减少动效」';
        };
        if (typeof query.addEventListener === 'function') query.addEventListener('change', tell);
        tell();
    }
    const afterTheme = [];

    // ── 调节面板 ────────────────────────────────────────────
    const knobs = [];           // 每个调节项的 sync()：换主题、还原以后把滑块对回当前的值
    const syncKnobs = () => knobs.forEach((fn) => fn());
    afterTheme.push(syncKnobs, refreshReadouts);

    const parseMs = (text) => {
        const value = parseFloat(text);
        if (!Number.isFinite(value)) return 0;
        return /ms\s*$/.test(text) ? value : value * 1000;
    };

    function group(host, title, note) {
        const box = h('section', 'pg-group');
        box.appendChild(h('h3', '', title));
        if (note) box.appendChild(h('p', '', note));
        host.appendChild(box);
        return box;
    }

    // 一个滑块：names 是它会写的变量；read 给出当前的数；write 把数变成 { 变量: 值 }
    function rangeKnob(box, config) {
        const row = h('div', 'pg-knobrow');
        const label = h('label');
        label.appendChild(document.createTextNode(config.label));
        (config.shown || config.names).forEach((name) => label.appendChild(h('code', '', name)));
        const reset = h('button', 'pg-reset', '还原');
        reset.type = 'button';
        label.appendChild(reset);
        const output = h('output');
        const input = h('input');
        input.type = 'range';
        input.min = String(config.min);
        input.max = String(config.max);
        input.step = String(config.step);
        row.appendChild(label);
        row.appendChild(output);
        row.appendChild(input);
        box.appendChild(row);
        const sync = () => {
            const value = config.read();
            input.value = String(value);
            output.textContent = config.format(Number(input.value));
            row.setAttribute('data-tuned', String(config.names.some(isTuned)));
        };
        input.addEventListener('input', () => {
            const value = Number(input.value);
            const written = config.write(value);
            Object.keys(written).forEach((name) => setVar(name, written[name]));
            output.textContent = config.format(value);
            row.setAttribute('data-tuned', 'true');
        });
        reset.addEventListener('click', () => { config.names.forEach(clearVar); syncKnobs(); });
        knobs.push(sync);
        return row;
    }

    const msKnob = (box, label, name, min, max, step) => rangeKnob(box, {
        label, names: [name], min, max, step,
        read: () => parseMs(cssVar(name)),
        write: (value) => ({ [name]: `${value}ms` }),
        format: (value) => `${value}ms`
    });

    // 扫光是一道写在 --nk-glint 里的渐变：宽度和亮度从它的色标里读、再拼回去
    function readGlint() {
        const text = cssVar('--nk-glint');
        const stop = text.match(/transparent\s+([\d.]+)%/);
        const alpha = text.match(/\/\s*([\d.]+)\s*\)/);
        const color = text.match(/rgba?\(\s*([\d.]+)[\s,]+([\d.]+)[\s,]+([\d.]+)/);
        return {
            width: stop ? Math.round((50 - Number(stop[1])) * 2) : 24,
            alpha: alpha ? Number(alpha[1]) : 0.5,
            color: color ? [color[1], color[2], color[3]].join(' ') : '255 255 255'
        };
    }
    const glintValue = (width, alpha, color) => {
        const half = width / 2;
        return `linear-gradient(100deg, transparent ${50 - half}%, rgb(${color} / ${alpha}) 50%, transparent ${50 + half}%)`;
    };

    function colorKnob(box, config) {
        const row = h('div', 'pg-knobrow');
        const label = h('label');
        label.appendChild(document.createTextNode(config.label));
        label.appendChild(h('code', '', config.name));
        const reset = h('button', 'pg-reset', '还原');
        reset.type = 'button';
        label.appendChild(reset);
        const output = h('output');
        const line = h('div', 'pg-inline');
        line.style.gridColumn = '1 / -1';
        const input = h('input');
        input.type = 'color';
        line.appendChild(input);
        const apply = (hex) => {
            setVar(config.name, hex);
            if (config.also) config.also(hex);
            sync();
        };
        const conditional = [];
        (config.presets || []).forEach((preset) => {
            const button = h('button', 'pg-btn', preset.label);
            button.type = 'button';
            if (typeof preset.when === 'function') conditional.push([button, preset.when]);
            button.addEventListener('click', () => {
                const value = preset.value();
                if (value === null) { clear(); return; }
                apply(value);
            });
            line.appendChild(button);
        });
        row.appendChild(label);
        row.appendChild(output);
        row.appendChild(line);
        box.appendChild(row);
        const clear = () => {
            clearVar(config.name);
            (config.alsoNames || []).forEach(clearVar);
            sync();
        };
        function sync() {
            const rgb = toRgb(cssVar(config.name));
            const hex = rgb ? toHex(rgb) : '#000000';
            input.value = hex;
            output.textContent = hex;
            row.setAttribute('data-tuned', String(isTuned(config.name)));
            conditional.forEach(([button, when]) => { button.hidden = !when(); });
        }
        input.addEventListener('input', () => apply(input.value));
        reset.addEventListener('click', clear);
        knobs.push(sync);
        return row;
    }

    // 旧开关替身（快捷面板里那两行）滑钮上的肉垫还是一张写死颜色的图：调粉的时候把这张图也换掉
    const pawKnobImage = (hex) => `url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='%23${hex.slice(1)}'%3E%3Cellipse cx='12' cy='15.8' rx='5.2' ry='4.1'/%3E%3Ccircle cx='5.4' cy='10.2' r='2.1'/%3E%3Ccircle cx='9.5' cy='6.2' r='2.2'/%3E%3Ccircle cx='14.5' cy='6.2' r='2.2'/%3E%3Ccircle cx='18.6' cy='10.2' r='2.1'/%3E%3C/svg%3E")`;

    const EASES = [
        ['晴窗现在的：慢、软', [0.25, 0.6, 0.2, 1]],
        ['星辉现在的：干脆', [0.2, 0.8, 0.2, 1]],
        ['更软：起得慢、收得慢', [0.4, 0.1, 0.3, 1]],
        ['先快后慢，收得很长', [0.1, 0.9, 0.2, 1]],
        ['匀速', [0, 0, 1, 1]],
        ['带一点回弹（旧的）', [0.3, 1.45, 0.5, 1]]
    ];

    // 「点亮上的字」的三种做法（只对晴窗；星辉的深字在金底上本来就有 9 以上）
    const ON_LIT = [
        { id: 'art', label: '白（美术稿）', vars: {} },
        { id: 'deep', label: '白，渐变压深一档', vars: { '--nk-lit-a': '#1f9fd6', '--nk-lit-b': '#bf7fbd' } },
        { id: 'navy', label: '深海军蓝字', vars: { '--nk-on-lit': '#1e3450' } }
    ];
    const ON_LIT_NAMES = ['--nk-on-lit', '--nk-lit-a', '--nk-lit-b'];

    function buildTune(host) {
        const head = h('h2', '', '调节面板');
        const which = h('small');
        head.appendChild(which);
        host.appendChild(head);
        const tellWhich = () => { which.textContent = `正在调：${SKIN_TITLES[themeNow()]}（每一套各记各的）`; };
        afterTheme.push(tellWhich);
        tellWhich();
        host.appendChild(h('p', 'pg-note', '改的是页面上的变量，立刻生效，不存盘；刷新就回到样式库里的值。调顺眼了点最下面的「把现在的数值抄给我」。'));

        // 点亮上的字
        const onLit = group(host, '点亮上的字', '美术稿是白字。白字在蓝到粉的渐变上对比度只有 2 左右（文字的及格线是 4.5，大字和图标是 3）。三种做法切着看：');
        const seg = h('span', 'pg-seg');
        seg.setAttribute('role', 'group');
        const paintOnLit = () => {
            const day = themeNow() === DAY_SKIN;
            const current = ON_LIT.find((preset) => ON_LIT_NAMES.every((name) => {
                const want = preset.vars[name];
                return want ? (isTuned(name) && tuned[DAY_SKIN][name].toLowerCase() === want) : !isTuned(name);
            }));
            seg.querySelectorAll('button').forEach((button) => {
                button.disabled = !day;
                button.setAttribute('aria-pressed', String(day && !!current && current.id === button.getAttribute('data-preset')));
            });
            dayOnly.hidden = day;
        };
        ON_LIT.forEach((preset) => {
            const button = h('button', '', preset.label);
            button.type = 'button';
            button.setAttribute('data-preset', preset.id);
            button.addEventListener('click', () => {
                ON_LIT_NAMES.forEach((name) => { if (preset.vars[name]) setVar(name, preset.vars[name]); else clearVar(name); });
                syncKnobs();
            });
            seg.appendChild(button);
        });
        seg.style.flexWrap = 'wrap';
        onLit.appendChild(seg);
        const dayOnly = h('p', '', '这三个预设只对晴窗生效：夜间的两套（星辉、黑金）里点亮的东西上是深色的字，在金底上对比度本来就有 8 以上。');
        onLit.appendChild(dayOnly);

        // 对比度
        const table = h('div', 'pg-contrast');
        onLit.appendChild(table);
        const paintContrast = () => {
            table.replaceChildren();
            const cell = (tag, text, ok) => {
                const node = h(tag, '', text);
                if (ok !== undefined) node.setAttribute('data-ok', ok);
                table.appendChild(node);
            };
            const grade = (value, pass) => (value >= pass ? 'true' : value >= 3 ? 'mid' : 'false');
            cell('b', '');
            ['蓝头 / 上端', '正中', '粉头 / 下端'].forEach((text) => cell('em', text));
            const line = (name, front, a, b, pass) => {
                const fore = toRgb(cssVar(front));
                const start = toRgb(cssVar(a));
                const end = toRgb(cssVar(b));
                cell('b', name);
                if (!fore || !start || !end) { ['—', '—', '—'].forEach((text) => cell('span', text)); return; }
                [start, mix(start, end), end].forEach((back) => {
                    const value = contrast(fore, back);
                    cell('span', value.toFixed(2), grade(value, pass));
                });
            };
            line('点亮上的字', '--nk-on-lit', '--nk-lit-a', '--nk-lit-b', 4.5);
            line('勾选格里的肉垫', '--nk-on-lit-mark', '--nk-lit-a', '--nk-lit-b', 3);
            line('晴空上的字', '--nk-ink-sky', '--nk-sky-a', '--nk-sky-b', 4.5);
            const pink = toRgb(cssVar('--nk-pink'));
            const knob = toRgb(cssVar('--nk-knob-on'));
            cell('b', '滑钮上的粉肉垫（装饰，不要求）');
            cell('span', pink && knob ? contrast(pink, knob).toFixed(2) : '—');
            cell('span', '');
            cell('span', '');
        };
        afterTune.push(paintOnLit, paintContrast);
        afterTheme.push(paintOnLit, paintContrast);

        // 颜色
        const colors = group(host, '颜色');
        colorKnob(colors, {
            label: '肉垫的粉', name: '--nk-pink',
            also: (hex) => setVar('--nk-paw-knob', pawKnobImage(hex)),
            alsoNames: ['--nk-paw-knob'],
            presets: [
                { label: '美术的原色', value: () => '#efa5ca' },
                // 黑金里肉垫试过两种：粉（现在用的）和浅金。浅金留在这里一键切过去看
                { label: '浅金（黑金里的另一种）', value: () => '#ffe9b5', when: () => themeNow() === 'blackgold' },
                { label: '样式库现在的', value: () => null }
            ]
        });
        colorKnob(colors, { label: '点亮：起头', name: '--nk-lit-a' });
        colorKnob(colors, { label: '点亮：那一头', name: '--nk-lit-b' });
        const readGlow = () => {
            const text = cssVar('--nk-lit-glow');
            const blur = text.match(/0\s+0\s+([\d.]+)px/);
            const alpha = text.match(/\/\s*([\d.]+)\s*\)/);
            return { blur: blur ? Number(blur[1]) : 0, alpha: alpha ? Number(alpha[1]) : (blur && Number(blur[1]) > 0 ? 1 : 0) };
        };
        const glowValue = (blur, alpha) => {
            const rgb = toRgb(cssVar('--nk-lit-a')) || [255, 208, 116];
            return blur <= 0 || alpha <= 0 ? '0 0 0 0 transparent' : `0 0 ${blur}px rgb(${rgb.join(' ')} / ${alpha})`;
        };
        rangeKnob(colors, {
            label: '柔光有多大', names: ['--nk-lit-glow'], min: 0, max: 36, step: 1,
            read: () => readGlow().blur,
            write: (value) => ({ '--nk-lit-glow': glowValue(value, readGlow().alpha || 0.38) }),
            format: (value) => `${value}px`
        });
        rangeKnob(colors, {
            label: '柔光有多亮', names: ['--nk-lit-glow'], shown: [], min: 0, max: 1, step: 0.02,
            read: () => readGlow().alpha,
            write: (value) => ({ '--nk-lit-glow': glowValue(readGlow().blur || 14, value) }),
            format: (value) => value.toFixed(2)
        });
        rangeKnob(colors, {
            label: '折光图有多浓', names: ['--nk-refract-opacity'], min: 0, max: 1, step: 0.02,
            read: () => parseFloat(cssVar('--nk-refract-opacity')) || 0,
            write: (value) => ({ '--nk-refract-opacity': String(value) }),
            format: (value) => value.toFixed(2)
        });

        // 节奏
        const pace = group(host, '节奏', '晴窗是「漫」：慢、两头都缓；星辉是「点」：起得快、收得慢。三档时长是所有过渡共用的。');
        msKnob(pace, '最快一档', '--nk-t-fast', 40, 500, 10);
        msKnob(pace, '常用一档', '--nk-t-base', 60, 900, 10);
        msKnob(pace, '最慢一档', '--nk-t-slow', 120, 1600, 20);

        // 缓动
        const easeRow = h('div', 'pg-knobrow');
        const easeLabel = h('label');
        easeLabel.appendChild(document.createTextNode('缓动曲线'));
        easeLabel.appendChild(h('code', '', '--nk-ease'));
        const easeReset = h('button', 'pg-reset', '还原');
        easeReset.type = 'button';
        easeLabel.appendChild(easeReset);
        const easeOut = h('output');
        const easeLine = h('div', 'pg-inline');
        easeLine.style.gridColumn = '1 / -1';
        const easeSelect = h('select');
        EASES.forEach(([label], index) => {
            const option = h('option', '', label);
            option.value = String(index);
            easeSelect.appendChild(option);
        });
        const custom = h('option', '', '自己填四个数');
        custom.value = 'custom';
        easeSelect.appendChild(custom);
        easeLine.appendChild(easeSelect);
        const easeInputs = [0, 1, 2, 3].map((index) => {
            const input = h('input');
            input.type = 'number';
            input.step = '0.05';
            input.min = index % 2 === 0 ? '0' : '-1';
            input.max = index % 2 === 0 ? '1' : '2';
            easeLine.appendChild(input);
            return input;
        });
        easeRow.appendChild(easeLabel);
        easeRow.appendChild(easeOut);
        easeRow.appendChild(easeLine);
        pace.appendChild(easeRow);
        const readEase = () => {
            const found = cssVar('--nk-ease').match(/cubic-bezier\(([^)]+)\)/);
            return found ? found[1].split(',').map((part) => Number(part)) : [0.25, 0.6, 0.2, 1];
        };
        const writeEase = (numbers) => {
            const value = `cubic-bezier(${numbers.map((number) => Number(number.toFixed(3))).join(', ')})`;
            setVar('--nk-ease', value);
            setVar('--nk-ease-bounce', value);   // 旧名字，样式库里有些地方还在引用，跟着走
            syncEase();
        };
        function syncEase() {
            const numbers = readEase();
            easeInputs.forEach((input, index) => { input.value = String(numbers[index]); });
            const at = EASES.findIndex(([, preset]) => preset.every((number, index) => Math.abs(number - numbers[index]) < 0.001));
            easeSelect.value = at >= 0 ? String(at) : 'custom';
            easeOut.textContent = numbers.join(', ');
            easeRow.setAttribute('data-tuned', String(isTuned('--nk-ease')));
        }
        easeSelect.addEventListener('change', () => {
            if (easeSelect.value === 'custom') return;
            writeEase(EASES[Number(easeSelect.value)][1]);
        });
        easeInputs.forEach((input) => input.addEventListener('change', () => {
            const numbers = easeInputs.map((field) => Number(field.value));
            if (numbers.every(Number.isFinite)) writeEase(numbers);
        }));
        easeReset.addEventListener('click', () => { clearVar('--nk-ease'); clearVar('--nk-ease-bounce'); syncKnobs(); });
        knobs.push(syncEase);

        // 点亮的那一下
        const numberKnob = (box, label, name, min, max, step, unit, digits) => rangeKnob(box, {
            label, names: [name], min, max, step,
            read: () => parseFloat(cssVar(name)) || 0,
            write: (value) => ({ [name]: `${value}${unit}` }),
            format: (value) => `${digits ? value.toFixed(digits) : value}${unit}`
        });
        const lit = group(host, '点亮的那一下', '晴窗：渐变铺过去，最前面带一道柔光。星辉：一下就亮，过曝，一圈金光散开再收。两套用的是同一批变量，另一套里不用的那几个是 0。');
        msKnob(lit, '铺过去 / 亮起来要多久', '--nk-t-lit', 40, 1400, 10);
        msKnob(lit, '滑钮滑到位', '--nk-t-knob', 60, 1200, 10);
        msKnob(lit, '刚点亮那一下的时长（星辉是余辉）', '--nk-t-fx', 200, 2400, 20);
        numberKnob(lit, '晴窗：最前面那道柔光有多亮', '--nk-wash-front-a', 0, 1, 0.05, '', 2);
        numberKnob(lit, '晴窗：那道柔光有多宽', '--nk-wash-front-w', 8, 120, 2, 'px');
        numberKnob(lit, '星辉：过曝多少', '--nk-flare-gain', 0, 2.5, 0.05, '', 2);
        numberKnob(lit, '星辉：金光散到多远', '--nk-flare-ring', 0, 40, 1, 'px');
        numberKnob(lit, '星辉：金光有多浓', '--nk-flare-ring-a', 0, 1, 0.05, '', 2);

        // 勾选格的猫爪
        const paw = group(host, '勾选格的猫爪', '她踩了一个爪印。晴窗轻轻踩下去；星辉啪地按上去。投影只有晴窗的白猫爪有。');
        msKnob(paw, '踩下来要多久', '--nk-t-paw', 60, 1200, 10);
        numberKnob(paw, '从上面多高落下来', '--nk-paw-drop', 0, 20, 1, 'px');
        rangeKnob(paw, {
            label: '落下来时歪多少', names: ['--nk-paw-tilt'], min: -45, max: 45, step: 1,
            read: () => parseFloat(cssVar('--nk-paw-tilt')) || 0,
            write: (value) => ({ '--nk-paw-tilt': `${value}deg` }),
            format: (value) => `${value}°`
        });
        numberKnob(paw, '落下来时有多大', '--nk-paw-from', 1, 2.6, 0.05, '', 2);
        numberKnob(paw, '格子沉下去多少（缩到）', '--nk-paw-sink', 0.7, 1, 0.01, '', 2);
        msKnob(paw, '格子一沉一回要多久', '--nk-t-paw-press', 80, 1000, 10);
        msKnob(paw, '抬起来要多久', '--nk-t-paw-lift', 40, 800, 10);
        msKnob(paw, '格子点亮晚多久（星辉：等拍上去）', '--nk-paw-fx-delay', 0, 500, 10);
        rangeKnob(paw, {
            label: '猫爪投影的浓淡', names: ['--nk-on-lit-mark-shadow'], min: 0, max: 1, step: 0.05,
            read: () => {
                const text = cssVar('--nk-on-lit-mark-shadow');
                if (!text || text === 'transparent') return 0;
                const alpha = text.match(/\/\s*([\d.]+)\s*\)/);
                return alpha ? Number(alpha[1]) : 1;
            },
            write: (value) => ({ '--nk-on-lit-mark-shadow': `rgb(22 56 94 / ${value})` }),
            format: (value) => value.toFixed(2)
        });

        // 面板出现
        const rise = group(host, '面板出现', '晴窗：内容浮上来，一道斜光横穿玻璃。星辉：描边先亮，内容随后，一道流光划过标题。');
        msKnob(rise, '外壳那一下的时长', '--nk-t-shell', 200, 3000, 20);
        numberKnob(rise, '晴窗：那道斜光有多亮', '--nk-sheen-a', 0, 1, 0.05, '', 2);
        numberKnob(rise, '晴窗：那道斜光有多宽（占面板几成）', '--nk-sheen-w', 0.2, 0.9, 0.05, '', 2);
        msKnob(rise, '星辉：内容比描边晚多久', '--nk-rise-delay', 0, 600, 10);
        msKnob(rise, '星辉：标题上的流光划过去要多久', '--nk-t-title', 120, 1200, 10);
        rangeKnob(rise, {
            label: '从下面多远浮上来', names: ['--nk-rise-shift'], min: 0, max: 32, step: 1,
            read: () => parseFloat(cssVar('--nk-rise-shift')) || 0,
            write: (value) => ({ '--nk-rise-shift': `${value}px` }),
            format: (value) => `${value}px`
        });

        // 呼吸
        const breathe = group(host, '呼吸');
        rangeKnob(breathe, {
            label: '一个来回', names: ['--nk-t-breathe'], min: 2, max: 40, step: 1,
            read: () => Math.round(parseMs(cssVar('--nk-t-breathe')) / 500),
            write: (value) => ({ '--nk-t-breathe': `${value / 2}s` }),
            format: (value) => `${value} 秒`
        });
        rangeKnob(breathe, {
            label: '最暗时是最亮的', names: ['--nk-breathe-depth'], min: 20, max: 100, step: 2,
            read: () => Math.round((parseFloat(cssVar('--nk-breathe-depth')) || 0.3) * 100),
            write: (value) => ({ '--nk-breathe-depth': String(value / 100) }),
            format: (value) => `${value}%`
        });

        // 星闪
        const twinkle = group(host, '星', '晴窗的星只转四分之一圈；下面几项是星辉的星迸星芒时用的。');
        msKnob(twinkle, '星那一下的时长', '--nk-t-glow', 300, 2400, 50);
        numberKnob(twinkle, '星辉：小星点散到多远', '--nk-spark-reach', 0, 36, 1, 'px');
        rangeKnob(twinkle, {
            label: '星辉：标题旁的星隔多久闪一下', names: ['--nk-t-star-idle'], min: 4, max: 40, step: 1,
            read: () => Math.round(parseMs(cssVar('--nk-t-star-idle')) / 1000),
            write: (value) => ({ '--nk-t-star-idle': `${value}s` }),
            format: (value) => `${value} 秒`
        });
        rangeKnob(twinkle, {
            label: '放大到', names: ['--nk-twinkle-scale'], min: 1, max: 2.8, step: 0.05,
            read: () => parseFloat(cssVar('--nk-twinkle-scale')) || 1,
            write: (value) => ({ '--nk-twinkle-scale': String(value) }),
            format: (value) => `${value.toFixed(2)} 倍`
        });
        rangeKnob(twinkle, {
            label: '那一圈光', names: ['--nk-twinkle-glow'], min: 0, max: 18, step: 1,
            read: () => parseFloat(cssVar('--nk-twinkle-glow')) || 0,
            write: (value) => ({ '--nk-twinkle-glow': `${value}px` }),
            format: (value) => `${value}px`
        });

        // 悬停和按下
        const touch = group(host, '悬停和按下');
        rangeKnob(touch, {
            label: '悬停变亮', names: ['--nk-hover'], min: 1, max: 1.3, step: 0.01,
            read: () => { const found = cssVar('--nk-hover').match(/brightness\(([\d.]+)\)/); return found ? Number(found[1]) : 1; },
            write: (value) => ({ '--nk-hover': `brightness(${value})` }),
            format: (value) => value.toFixed(2)
        });
        rangeKnob(touch, {
            label: '按下缩到', names: ['--nk-press'], min: 0.88, max: 1, step: 0.01,
            read: () => parseFloat(cssVar('--nk-press')) || 1,
            write: (value) => ({ '--nk-press': String(value) }),
            format: (value) => value.toFixed(2)
        });

        // 抄数值
        const copy = group(host, '把现在的数值抄给我', '只列调过的变量，晴窗、星辉、黑金分开。整段贴给我们就行。');
        const buttons = h('div', 'pg-inline');
        const make = h('button', 'pg-btn', '把现在的数值抄给我');
        make.type = 'button';
        const wipe = h('button', 'pg-btn', '全部还原（每一套）');
        wipe.type = 'button';
        buttons.appendChild(make);
        buttons.appendChild(wipe);
        copy.appendChild(buttons);
        const out = h('textarea', 'pg-out');
        out.readOnly = true;
        out.setAttribute('aria-label', '调过的数值');
        copy.appendChild(out);
        make.addEventListener('click', () => {
            out.value = tunedText();
            out.focus();
            out.select();
            let copied = false;
            try { copied = document.execCommand('copy'); } catch (_) { copied = false; }
            toast(copied ? '已经复制到剪贴板' : '已经选中，按 Ctrl+C 复制');
        });
        wipe.addEventListener('click', () => {
            SKINS.forEach((name) => {
                Object.keys(tuned[name]).forEach((key) => { if (name === themeNow()) root.style.removeProperty(key); });
                tuned[name] = {};
            });
            afterTune.forEach((fn) => fn());
            syncKnobs();
            out.value = '';
        });

        syncKnobs();
        paintOnLit();
        paintContrast();
    }

    // 有些变量是从别的调节项连带写出来的，或者只是给人看的拆法：抄的时候加一句说明
    function tunedText() {
        const lines = [];
        SKINS.map((name) => [name, SKIN_TITLES[name]]).forEach(([name, title]) => {
            lines.push(`【${title}】`);
            const keys = Object.keys(tuned[name]).filter((key) => key !== '--nk-paw-knob' && key !== '--nk-ease-bounce');
            if (!keys.length) { lines.push('（没调）'); lines.push(''); return; }
            keys.sort().forEach((key) => {
                let note = '';
                if (key === '--nk-glint') {
                    const stop = tuned[name][key].match(/transparent\s+([\d.]+)%/);
                    const alpha = tuned[name][key].match(/\/\s*([\d.]+)\s*\)/);
                    if (stop && alpha) note = `   /* 扫光：宽 ${Math.round((50 - Number(stop[1])) * 2)}%，亮度 ${alpha[1]} */`;
                }
                if (key === '--nk-t-breathe') note = `   /* 呼吸一个来回 ${parseMs(tuned[name][key]) / 500} 秒（变量记的是半个来回） */`;
                if (key === '--nk-breathe-depth') note = '   /* 呼吸最暗时，折光图是最浓时的这么多 */';
                lines.push(`${key}: ${tuned[name][key]};${note}`);
            });
            lines.push('');
        });
        return lines.join('\n').trim() + '\n';
    }

    // ── 开工 ────────────────────────────────────────────────
    function start() {
        safe('顶栏', null, buildTop);
        safe('来源', null, () => { useSource(fakeShell() ? 'shell' : 'memory'); wireTheme(); });
        safe('四样东西', document.getElementById('pg-things'), () => buildThings(document.getElementById('pg-things')));
        safe('控件', document.getElementById('pg-controls'), () => buildControls(document.getElementById('pg-controls')));
        safe('她身边', document.getElementById('pg-side'), buildSide);
        safe('设置窗口', document.getElementById('pg-settings-stage'), buildSettingsStage);
        safe('动效台', document.getElementById('pg-fx'), () => buildMotion(document.getElementById('pg-fx')));
        safe('调节面板', document.getElementById('pg-tune'), () => buildTune(document.getElementById('pg-tune')));
        refreshReadouts();
    }
    start();

    // 给检查脚本用的口子
    window.__pg = { tuned, setVar, clearVar, tunedText, openStage, useSource: (kind) => { useSource(kind); openStage(); } };
})();
