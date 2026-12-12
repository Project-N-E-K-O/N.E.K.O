/**
 * 快捷面板里「喵能力」那一行：名字点了进控制台，右边一句现状，行尾是星形总开关；
 * 还有关之前的确认卡，和「隐藏喵能力入口」这个偏好。
 *
 * 状态从哪来：
 * - 开没开、使魔的模型配没配好：window.nekoAgentPower（static/js/agent_ui_v2.js）。页面里的喵能力小面板用的是同一份，
 *   喵能力控制台标题栏上那颗星改的也是同一个后端状态，改了会推送过来。
 * - 几只在忙、几件等回话：/api/agent/familiars/counts，数法和控制台一样（main_routers/familiar_counts.py）。
 * 只在面板开着、这一行也露着的时候问，每 POLL_MS 一次（和控制台那颗星一样的间隔）；没问到就不写字，不拿旧的数充数。
 *
 * 开关：关着时一按就开。开着时，有事在办（在忙、等回话）先出确认卡，从卡里才关得掉；没有就直接关。
 * 样式在 static/css/neko-avatar-menu.css 的「喵能力那一行」，星本身是样式库的 NekoUI.createStarSwitch。
 */
(function () {
    'use strict';

    const menu = window.NekoAvatarMenu;
    if (!menu || !menu.kit || window.nekoPowerEntry) return;
    const { tr, el, textNode, icon, onActivate } = menu.kit;

    const K = 'avatarMenu.quick.power.';
    const POLL_MS = 5000;
    const COUNTS_TIMEOUT_MS = 4000;

    // ── 「隐藏喵能力入口」 ──────────────────────────────────
    // 只收起面板里这一行，不动总开关：开着的照常跑。和「隐藏喵宇宙入口」（avatar-ui-buttons/methods-buttons.js）
    // 同一种存法：本模块独占一个 localStorage 键，不进 project_neko_settings，别的窗口带着旧值保存时不会把它盖回去。
    // 设置窗口经读写层的 powerEntryHidden 改它；桌面端的独立设置窗由壳转到她的页面里来改。
    const STORAGE_KEY = 'neko.powerEntry.hidden';
    const CHANGE_EVENT = 'neko-power-entry-visibility-changed';
    let hidden = false;
    try {
        hidden = !!window.localStorage && window.localStorage.getItem(STORAGE_KEY) === 'true';
    } catch (_) {}

    function updateHidden(next, persist) {
        const changed = hidden !== next;
        hidden = next;
        if (persist) {
            try { window.localStorage.setItem(STORAGE_KEY, next ? 'true' : 'false'); } catch (_) {}
        }
        document.querySelectorAll('[data-power-entry="true"]').forEach((row) => { row.hidden = hidden; });
        if (!changed) return;
        if (hidden) {
            cancelPress();
            closeAsk(false, true);
        } else if (active) {
            paint(false);   // 藏着的时候量不了宽窄
            void tick();
        }
        try { window.dispatchEvent(new CustomEvent(CHANGE_EVENT, { detail: { hidden: next } })); } catch (_) {}
    }
    // storage 事件只在别的窗口写入时触发
    window.addEventListener('storage', (event) => {
        if (event.key === STORAGE_KEY) updateHidden(event.newValue === 'true', false);
    });
    window.nekoPowerEntry = {
        STORAGE_KEY,
        CHANGE_EVENT,
        isHidden: () => hidden,
        setHidden: (next) => { updateHidden(next === true, true); return hidden; }
    };

    // ── 现状 ────────────────────────────────────────────────

    const UNKNOWN = { known: false, enabled: false, ready: true, busy: false };
    const readPower = () => (window.nekoAgentPower ? window.nekoAgentPower.read() : UNKNOWN);

    // 使魔的数：{ busy, waiting, first }。null 是还没问到
    let counts = null;
    let countsAsked = 0;
    const working = (value) => !!value && value.busy + value.waiting > 0;

    // 最后问的那一次（还在路上，或者答完了）。按下去要关的时候以它为准
    let newestCounts = Promise.resolve(null);
    function loadCounts() {
        newestCounts = askCounts();
        return newestCounts;
    }
    async function askCounts() {
        const mine = ++countsAsked;
        let next = null;
        const controller = typeof AbortController === 'function' ? new AbortController() : null;
        const timer = controller ? setTimeout(() => controller.abort(), COUNTS_TIMEOUT_MS) : 0;
        try {
            const response = await fetch('/api/agent/familiars/counts', { cache: 'no-store', signal: controller ? controller.signal : undefined });
            const answer = response.ok ? await response.json() : null;
            if (answer && answer.success === true && Number.isFinite(answer.busy) && Number.isFinite(answer.waiting)) {
                next = { busy: answer.busy, waiting: answer.waiting, first: answer.first_waiting || null };
            }
        } catch (_) { /* 没问到：下面当作不知道 */ }
        clearTimeout(timer);
        if (mine === countsAsked) {
            counts = next;
            paint(true);
        }
        return next;
    }

    // 现在是哪一种：
    //   unread 不知道开没开 / off 关着 / notReady 开着但使魔的模型没配好 / waiting 有事等你回话 / busy 在忙 / idle 空闲
    //   unsaid 开着，但几只在忙还没问到：不写字
    function kindOf(power) {
        if (!power.known) return 'unread';
        if (!power.enabled) return 'off';
        if (!power.ready) return 'notReady';
        if (!counts) return 'unsaid';
        if (counts.waiting > 0) return 'waiting';
        return counts.busy > 0 ? 'busy' : 'idle';
    }
    const TOGGLE_STATE = { unread: 'unread', off: 'off', notReady: 'warn' };
    const TONE = { waiting: 'waiting', notReady: 'warn' };

    // 写在行里的那一句（地方小，用短的）；关着、不知道的时候不写，星自己已经说明了
    function words(kind) {
        if (kind === 'idle') return tr(`${K}status.idle`, '空闲');
        if (kind === 'busy') return tr(`${K}status.busy`, '{{count}} 只在忙', { count: counts.busy });
        if (kind === 'waiting') return tr(`${K}status.waiting`, '{{count}} 件等你回话', { count: counts.waiting });
        if (kind === 'notReady') return tr(`${K}status.notReady`, '没准备好');
        return '';
    }
    // 一行里放不下时退一步的写法：等回话留红点和数字，在忙不写几只。别的几句八种语言都放得下，没有更短的
    function tightWords(kind) {
        if (kind === 'waiting') return String(counts.waiting);
        if (kind === 'busy') return tr(`${K}status.busyTight`, '在忙');
        return '';
    }
    // 完整的一句，给悬停提示和确认卡
    function fullWords(kind) {
        return kind === 'waiting'
            ? tr(`${K}status.waitingFull`, '{{count}} 件等你回话', { count: counts.waiting })
            : words(kind);
    }
    function hintOf(kind) {
        if (kind === 'unread') return tr(`${K}hint.unread`, '喵能力服务没连上，现在看不到开没开');
        if (kind === 'off') return tr(`${K}hint.off`, '喵能力关着，点星星叫醒大家：插件和使魔都停着，聊天照常');
        if (kind === 'notReady') return tr(`${K}hint.notReady`, '还没准备好：使魔用的模型没配好，去「AI 服务」里配一下');
        return tr(`${K}hint.on`, '开着：她可以用插件、派使魔替你办事。');
    }

    // ── 这一行 ──────────────────────────────────────────────

    function buildPowerRow({ prefix, popup, open }) {
        const row = el('div', 'nk-quick__power');
        row.setAttribute('data-power-entry', 'true');
        row.hidden = hidden;

        // 左边一整块是去控制台的按钮：图标、名字加小箭头、现状
        const go = el('button', 'nk-quick__power-go');
        go.type = 'button';
        go.id = `${prefix}-menu-power`;
        go.setAttribute('data-neko-avatar-popup-action', 'settings-menu');
        go.title = tr(`${K}open`, '打开喵能力控制台');
        go.setAttribute('data-i18n-title', `${K}open`);
        go.appendChild(icon('bolt'));
        const head = el('span', 'nk-quick__power-head');
        head.appendChild(textNode('span', 'nk-quick__power-name', 'buttons.agentTools', '喵能力'));
        head.appendChild(icon('chev-right', 'nk-quick__power-chev'));
        go.appendChild(head);
        const status = el('span', 'nk-quick__power-status');
        const text = el('span');
        status.appendChild(text);
        go.appendChild(status);
        onActivate(go, open);
        row.appendChild(go);

        const view = { row, popup, go, status, text, kind: '', words: '', toggle: null, checking: false };
        view.toggle = window.NekoUI.createStarSwitch({
            id: `${prefix}-power-switch`,
            ariaLabelKey: `${K}switch`, ariaLabel: '喵能力总开关',
            onPress: () => { void press(view); }
        });
        view.toggle.element.setAttribute('data-neko-avatar-popup-action', 'settings-toggle');
        view.toggle.element.addEventListener('click', (event) => event.stopPropagation());
        row.appendChild(view.toggle.element);
        popup._nkPowerView = view;
        // 宽度变了重新量：手机上面板打开以后才按空地收窄（avatar-popup-common.js 的 positionPopup）
        if (typeof ResizeObserver === 'function') new ResizeObserver(() => fit(view)).observe(go);
        return row;
    }

    // 状态和名字排在同一行，字母语言和日文的名字长，手机上面板还会收窄，有的句子放不下：
    // 放不下就换成短的，短的也放不下就不写，完整一句都留在悬停提示里。
    // 等回话例外，红点和数字始终留着，放不下时收起的是名字后面的小箭头；没准备好不写字时，空心的警告色星自己也说明了
    function fit(view) {
        const { go, status, text } = view;
        const kind = view.kind;
        status.removeAttribute('title');
        go.removeAttribute('aria-label');
        delete go.dataset.tight;
        // 从完整的写法量起：上一次缩短过的，字体加载完、换了宽度以后可能又放得下了
        text.textContent = view.words;
        if (!view.words || !go.clientWidth) return;
        // 按钮左右各有一截留边（给焦点框的），字挤进留边里 scrollWidth 看不出来：直接量字的右沿过没过按钮放内容那一块的右沿
        const over = () => {
            const box = go.getBoundingClientRect();
            const scale = go.offsetWidth ? box.width / go.offsetWidth : 1;
            const pad = parseFloat(getComputedStyle(go).paddingRight) || 0;
            return status.getBoundingClientRect().right > box.right - pad * scale + 0.5;
        };
        const full = fullWords(kind);
        if (over()) {
            text.textContent = tightWords(kind);
            if (over()) {
                if (kind === 'waiting') go.dataset.tight = '1';   // 名字后面的小箭头让位（neko-avatar-menu.css）
                else text.textContent = '';
            }
        }
        if (text.textContent !== full) {
            status.title = full;
            go.setAttribute('aria-label', `${tr('buttons.agentTools', '喵能力')} ${full}`);
        }
    }

    // animate：面板开着时状态变了，那一句按样式库「换内容」的办法换；刚打开、换语言时直接到位
    function paint(animate) {
        const view = active;
        if (!view) return;
        const power = readPower();
        const kind = kindOf(power);
        const toggle = view.toggle;
        toggle.setState(TOGGLE_STATE[kind] || 'on');
        toggle.setBusy(power.busy || view.checking);
        toggle.setHint(hintOf(kind));
        if (power.enabled && (working(counts) || !counts)) toggle.element.setAttribute('aria-haspopup', 'dialog');
        else toggle.element.removeAttribute('aria-haspopup');

        const next = words(kind);
        const key = `${kind}|${next}`;
        if (view.painted !== key || !animate) {
            const apply = () => {
                view.kind = kind;
                view.words = next;
                if (TONE[kind]) view.status.dataset.tone = TONE[kind];
                else delete view.status.dataset.tone;
                fit(view);
            };
            view.painted = key;
            if (animate) window.NekoUI.smoothSwap(view.status, apply, { animateHeight: false, content: view.text });
            else apply();
        }
        if (asking) {
            if (kind === 'off' || kind === 'unread') closeAsk(true);   // 在别处关掉了：没什么可问的了
            else sayNow(asking.now);
        }
    }

    // ── 开着的那块面板 ──────────────────────────────────────
    // 四种形象各有一块面板，同时只会开一块。只有开着的这一块跟着状态画、去问数

    let active = null;
    let timer = 0;
    let unsubscribe = null;

    const showing = (view) => view.row.isConnected && view.popup.style.display === 'flex';

    async function tick() {
        clearTimeout(timer);
        const view = active;
        if (!view) return;
        if (!showing(view)) { deactivate(view); return; }
        if (!hidden && !document.hidden) {
            const before = readPower();
            const power = window.nekoAgentPower;
            await Promise.all([
                power ? power.refresh() : null,
                before.enabled ? loadCounts() : null
            ]);
        }
        if (active !== view) return;
        clearTimeout(timer);
        timer = setTimeout(() => { void tick(); }, POLL_MS);
    }

    let wasEnabled = false;
    function onPower(now) {
        // 刚开：数要马上问，不等下一轮；刚关：旧的数作废，还在路上的答复也不要了
        if (now.enabled && !wasEnabled && !hidden) void loadCounts();
        if (!now.enabled) { counts = null; countsAsked += 1; cancelPress(); }
        wasEnabled = now.enabled;
        paint(true);
    }

    function activate(view) {
        deactivate(active);
        active = view;
        counts = null;
        wasEnabled = readPower().enabled;
        if (window.nekoAgentPower) unsubscribe = window.nekoAgentPower.subscribe(onPower);
        paint(false);
        void tick();
    }

    function deactivate(view) {
        if (!view || active !== view) return;
        cancelPress();
        closeAsk(false, true);
        active = null;
        countsAsked += 1;
        clearTimeout(timer);
        if (unsubscribe) { unsubscribe(); unsubscribe = null; }
    }

    function viewOf(event) {
        const detail = event && event.detail;
        if (!detail || detail.buttonId !== 'settings' || !detail.popupId) return null;
        const popup = document.getElementById(detail.popupId);
        const view = popup && popup._nkPowerView;
        // 教程进行中面板里换成了旧菜单：这一行不在页面上
        return view && view.row.isConnected ? view : null;
    }
    window.addEventListener('neko-avatar-popup-opening', (event) => {
        const view = viewOf(event);
        if (view) activate(view);
    });
    window.addEventListener('neko-avatar-popup-closing', (event) => deactivate(viewOf(event)));
    window.addEventListener('localechange', () => {
        closeAsk(false, true);
        paint(false);
    });
    document.addEventListener('visibilitychange', () => { if (!document.hidden && active) void tick(); });
    // 字体晚到：字的宽窄变了，重新量
    if (document.fonts && document.fonts.addEventListener) document.fonts.addEventListener('loadingdone', () => { if (active) fit(active); });

    // ── 按总开关 ────────────────────────────────────────────

    // 按下去以后、答复回来以前：面板收了、入口被隐藏了、在别处关掉了，这一下就作罢，
    // 之后又打开、又显示出来也不接着算
    let pressing = 0;
    function cancelPress() {
        pressing += 1;
        if (active) active.checking = false;
    }

    async function press(view) {
        if (asking) { closeAsk(true); return; }
        const power = window.nekoAgentPower;
        const now = readPower();
        if (!power || !now.known || now.busy || view.checking) return;
        if (!now.enabled) { void flip(view, true); return; }
        let work = counts;
        if (!working(work)) {
            // 面板上写着空闲，那是几秒前问的：关掉会停下在办的事，按下去这一刻再问一遍
            const mine = ++pressing;
            view.checking = true;
            paint(true);
            let asked = loadCounts();
            work = await asked;
            // 等的时候轮询又问了一次：先答的未必是新的，以最后问的那次为准，它还没答就等它
            while (asked !== newestCounts) {
                asked = newestCounts;
                work = await asked;
            }
            if (mine !== pressing) return;
            view.checking = false;
            paint(true);
        }
        // 没问到有没有事在办，也先问一句（使魔模型没配好时也一样：配置中途掉了，之前派出去的可能还在办）
        if (!work || working(work)) openAsk(view);
        else void flip(view, false);
    }

    async function flip(view, enabled) {
        const going = window.nekoAgentPower.set(enabled);   // 星当场就走过去，答复回来再按后端说的画
        if (enabled && active === view && view.toggle.state === 'on') view.toggle.flash();
        const outcome = await going;
        if (outcome.ok || outcome.stale) return;
        // 原因（没回应、没接受）后端给的是代码，说给人听没有用：记在控制台里
        console.warn('[QuickPanel] switching NekoPower did not take:', outcome.error && outcome.error.message);
        // 连现在开没开都问不到，就不能说没换成：说看不到
        const said = readPower().known ? tr(`${K}failed`, '没有换成，等一会儿再试') : hintOf('unread');
        if (typeof window.showStatusToast === 'function') window.showStatusToast(said, 4000);
    }

    // ── 关之前的确认卡 ──────────────────────────────────────
    // 内容和控制台的 PowerCard.vue 是同一套：谁在办什么、「让大家睡觉」、关掉以后会怎样。
    // 卡挂在面板的外壳上（外壳不裁切，里面那一层会滚动，挂在里面会被裁掉），宽度在面板以内，尖角对着星

    let asking = null;

    // 谁在等、几只在忙。没问到就不写
    function nowWords() {
        if (!working(counts)) return '';
        if (!counts.waiting) return words('busy');
        const first = counts.first || {};
        const preset = String(first.preset || '');
        // 有自己名字的叫名字；没有的按它是哪一种来叫，用户自己写的模板用模板上写的称呼
        const name = String(first.name || '').trim()
            || (/^[a-z_]+$/.test(preset) ? tr(`agent.taskHud.roles.${preset}`, '') : '')
            || String(first.label || '').trim();
        if (!name) return fullWords('waiting');
        return counts.waiting === 1
            ? tr(`${K}ask.waitingOne`, '{{name}}在等你一句话', { name })
            : tr(`${K}ask.waitingMany`, '{{name}}和另外 {{count}} 只在等你回话', { name, count: counts.waiting - 1 });
    }

    // 使魔的名字可能很长，卡上最多两行：完整的一句留在悬停提示里
    function sayNow(node) {
        const said = nowWords();
        if (node.textContent !== said) node.textContent = said;
        node.title = said;
    }

    function openAsk(view) {
        const { popup } = view;
        const card = el('section', 'nk nk-powerask nk-surface-enter');
        card.setAttribute('role', 'dialog');
        card.tabIndex = -1;
        // 桌面端整屏透明、点击穿透：壳按这个属性认哪里能点。卡翻到面板上沿以外时靠它
        card.setAttribute('data-neko-avatar-popup-action', 'power-ask');
        const top = el('div', 'nk-powerask__top');
        const cat = el('span', 'nk-powerask__cat');
        cat.setAttribute('aria-hidden', 'true');
        cat.appendChild(el('i'));   // 猫老大的图在样式里
        top.appendChild(cat);
        const said = el('div', 'nk-powerask__said');
        const title = el('h2', 'nk-powerask__title', tr(`${K}ask.title`, '要让大家睡觉吗？'));
        title.id = `${view.go.id}-ask-title`;
        const now = el('p', 'nk-powerask__now');
        sayNow(now);
        said.appendChild(title);
        said.appendChild(now);
        top.appendChild(said);
        card.appendChild(top);
        const sleep = window.NekoUI.createButton({ variant: 'secondary', label: tr(`${K}ask.sleep`, '让大家睡觉') });
        sleep.classList.add('nk-powerask__go');
        card.appendChild(sleep);
        const then = el('p', 'nk-powerask__then', tr(`${K}ask.then`, '睡下以后，在办的事会停下，插件也会停；聊天照常。'));
        then.id = `${view.go.id}-ask-then`;
        card.appendChild(then);
        card.setAttribute('aria-labelledby', title.id);
        card.setAttribute('aria-describedby', then.id);

        popup.appendChild(card);
        placeAsk(view, card);

        onActivate(sleep, () => {
            closeAsk(true);
            void flip(view, false);
        });
        card.addEventListener('keydown', (event) => {
            if (event.key !== 'Escape') return;
            event.stopPropagation();
            closeAsk(true);
        });
        card.addEventListener('click', (event) => event.stopPropagation());
        asking = { card, view, now };
        view.toggle.element.setAttribute('aria-expanded', 'true');
        try { card.focus({ preventScroll: true }); } catch (_) {}
    }

    // 横着居中在面板里；竖着紧跟在星下面，下面放不下就翻到上面，尖角朝下。两边都放不下时挑地方大的一边，收在窗口以内
    function placeAsk(view, card) {
        const GAP = 6;
        const EDGE = 8;
        const { popup } = view;
        const shell = popup.getBoundingClientRect();
        const scale = popup.offsetWidth ? shell.width / popup.offsetWidth : 1;
        const star = view.toggle.element.getBoundingClientRect();
        // 换算成面板自己的坐标：从内边框的左上角量起
        const toX = (x) => (x - shell.left) / scale - popup.clientLeft;
        const toY = (y) => (y - shell.top) / scale - popup.clientTop;
        const height = card.offsetHeight;
        const left = Math.round((popup.clientWidth - card.offsetWidth) / 2);
        const floor = toY(window.innerHeight - EDGE);
        const ceiling = toY(EDGE);
        const below = toY(star.bottom) + GAP;
        const above = toY(star.top) - GAP - height;
        const up = below + height > floor && (above >= ceiling || toY(star.top) - ceiling > floor - toY(star.bottom));
        card.classList.toggle('nk-powerask--up', up);
        card.style.left = `${left}px`;
        card.style.top = `${Math.round(Math.max(ceiling, up ? above : Math.min(below, Math.max(ceiling, floor - height))))}px`;
        card.style.setProperty('--tip', `${Math.round(toX(star.left + star.width / 2) - left - 5)}px`);
    }

    // back：键盘的位置回到星上，不跟着卡一起丢掉
    function closeAsk(back, instant) {
        if (!asking) return;
        const { card, view } = asking;
        asking = null;
        const star = view.toggle.element;
        star.removeAttribute('aria-expanded');
        const at = document.activeElement;
        if (back && (card.contains(at) || !at || at === document.body) && star.isConnected) {
            try { star.focus({ preventScroll: true }); } catch (_) {}
        }
        if (instant || !card.isConnected) card.remove();
        else window.NekoUI.playLeave(card, () => card.remove());
    }
    document.addEventListener('pointerdown', (event) => {
        if (!asking) return;
        if (asking.card.contains(event.target) || asking.view.toggle.element.contains(event.target)) return;
        closeAsk(false);
    }, true);

    menu.buildPowerRow = buildPowerRow;
})();
