/**
 * AI 服务页（/api_key）的首屏、每一屏的标题行、她和气泡。
 *
 * 这份脚本只做三件事：
 *   1. 用样式库的零件（NekoUI.createStatePill / createPlanCard / createScreenHead / createQuietLink / createGuide）
 *      搭首屏和每一屏的标题行；
 *   2. 一步一屏：换 #ai-main 上的 data-view，模板里每一块用 data-ai-view 写自己属于哪一屏；
 *   3. 把「现在是好的吗」说出来：读页面上已有的两个下拉、两把 Key 和它们旁边的灯。
 *
 * 它不保存、不改配置、不碰 api_key_settings.js 里的任何状态。「测一下」就是替用户点 Key 输入框旁边那两颗「测试」。
 * 状态胶囊只说知道的事：
 *   - 说的是「已经保存的那一份」（读配置成功、或者一次保存结束时记下来的），表单里改了还没保存的不算；
 *   - 圆记号只有两种情况点亮：免费线路（不用 Key，本来就能用），或者这次打开页面后测过、通了；
 *   - 没测过就写没测过，测不了（存着的 Key 页面读不出来）就让她说测不了。
 */
(function () {
    'use strict';

    const main = document.getElementById('ai-main');
    if (!main) return;
    const UI = window.NekoUI;
    if (!UI || typeof UI.createStatePill !== 'function' || typeof UI.createGuide !== 'function') {
        // 样式库没到：不分屏，所有块一页到底，表单照常能用
        main.removeAttribute('data-view');
        return;
    }

    const VIEWS = ['home', 'key', 'plans', 'advanced'];
    const COMPACT_QUERY = '(max-width: 940px), (max-height: 660px)';   // 和样式表最后一档是同一个条件
    const $ = (id) => document.getElementById(id);
    const stage = main.closest('.container-content');
    const mainContent = $('main-content');
    const overlay = $('loading-overlay');
    const coreSelect = $('coreApiSelect');
    const assistSelect = $('assistApiSelect');
    const coreKeyInput = $('apiKeyInput');
    const assistKeyInput = $('assistApiKeyInput');

    function tr(key, fallback) {
        if (key && typeof window.t === 'function') {
            try {
                const text = window.t(key);
                if (text && text !== key) return text;
            } catch (_) {}
        }
        return fallback;
    }

    // 文案：键和中文兜底。八种语言在 static/locales/*.json 的 api.ai 下面。
    const TEXT = {
        freeLine: ['api.ai.freeLine', '免费线路'],
        stFree: ['api.ai.status.free', '不用填 Key，直接能聊'],
        stSaved: ['api.ai.status.saved', 'Key 已保存，还没测过'],
        stMissing: ['api.ai.status.missing', '还差一把 Key'],
        stCustom: ['api.ai.status.custom', '有功能单独指定了模型'],
        stSub: ['api.ai.status.subscription', '有功能走的是订阅'],
        stTesting: ['api.ai.status.testing', '正在测试'],
        stOk: ['api.ai.status.ok', '刚测过，连得上'],
        stFailed: ['api.ai.status.failed', '刚测过，没连上'],
        stDirty: ['api.ai.status.dirty', '有改动还没保存'],
        stError: ['api.ai.status.error', '关掉这一页再打开试试'],
        titleError: ['api.ai.status.errorTitle', '配置没读出来'],
        actTest: ['api.ai.action.test', '测一下'],
        actFill: ['api.ai.action.fillKey', '去填 Key'],
        actLook: ['api.ai.action.look', '去看看'],
        planFree: ['api.ai.plan.free', '免费体验'],
        planFreeHint: ['api.ai.plan.freeHint', '不用 Key，直接能聊'],
        planOwn: ['api.ai.plan.own', '用自己的 Key'],
        planOwnHint: ['api.ai.plan.ownHint', '更快更稳'],
        planSub: ['api.ai.plan.sub', '订阅套餐'],
        planSubHint: ['api.ai.plan.subHint', '已有会员'],
        planInUse: ['api.ai.plan.inUse', '正在使用'],
        planSubOn: ['api.ai.plan.subOn', '已经开启'],
        more: ['api.ai.more', '进阶'],
        rarely: ['api.ai.rarely', '一般不用改'],
        back: ['api.ai.back', '返回'],
        viewKey: ['api.ai.view.key', '服务商和 Key'],
        poke: ['api.ai.poke', '戳戳她'],
        sayFree: ['api.ai.say.free', '什么都不用填，现在就能聊天哦'],
        saySaved: ['api.ai.say.saved', 'Key 存好了，想确认就点测一下'],
        sayMissing: ['api.ai.say.missing', '还差一把 Key，不想填就点免费体验'],
        sayCustom: ['api.ai.say.custom', '有些功能单独指定过模型，去进阶里看看'],
        saySub: ['api.ai.say.subscription', '有些功能走的是订阅，去订阅套餐里看看'],
        sayTesting: ['api.ai.say.testing', '正在帮你试线路，稍等一下'],
        sayOk: ['api.ai.say.ok', '刚试过，线路是通的'],
        sayFailed: ['api.ai.say.failed', '刚才没连上，去看看 Key 对不对'],
        sayMasked: ['api.ai.say.masked', '存好的 Key 我读不出来，重填一次才能测'],
        sayDirty: ['api.ai.say.dirty', '有改动还没保存哦'],
        sayError: ['api.ai.say.error', '配置没读出来，关掉再打开试试'],
        sayKey: ['api.ai.say.key', '选一家服务商，把 Key 粘进来，再点保存'],
        sayKeyMissing: ['api.ai.say.keyMissing', '还没有 Key？我教你怎么拿'],
        sayHostEmpty: ['api.ai.say.hostEmpty', 'Host 还没填，我带你找'],
        sayHostOpen: ['api.ai.say.hostOpen', '照这两步找到 Host，粘进来再点保存'],
        howKey: ['api.ai.how.key', '怎么拿到 Key'],
        howHost: ['api.ai.how.host', '怎么找到 Host'],
        sayKeyFree: ['api.ai.say.keyFree', '两处都选免费版再点保存，就不用 Key 了'],
        sayKeyFreeNow: ['api.ai.say.keyFreeNow', '现在走的就是免费线路，不用改'],
        sayPlans: ['api.ai.say.plans', '已经有会员的话，在这里登录或填上'],
        sayAdvanced: ['api.ai.say.advanced', '这里不改也完全没问题'],
        saySaving: ['api.ai.say.saving', '正在保存，马上就好'],
        sayPoke: ['api.ai.say.poke', '想换线路，点下面的卡片就行'],
    };
    const text = (name) => tr(TEXT[name][0], TEXT[name][1]);
    const key = (name) => TEXT[name][0];

    // ── 读页面上已有的东西 ──────────────────────────────────────
    function optionLabel(select, value) {
        const option = select ? Array.from(select.options).find((item) => item.value === value) : null;
        return option ? String(option.textContent || '').trim() : '';
    }
    // 名字后面括号里的补充（「（推荐）」「(subscription)」）在首屏不要
    const shortName = (label) => String(label || '').replace(/\s*[（(][^（()）]*[)）]\s*$/, '').trim() || String(label || '');
    // 语音那个下拉里写的是模型名（「Qwen-Omni（阿里百炼）」）；同一家在通用下拉里有短名字就用那个
    function providerName(type, provider) {
        return shortName(optionLabel(assistSelect, provider) || optionLabel(type === 'core' ? coreSelect : assistSelect, provider));
    }

    // 这一边的 Key 填在哪个框里。通用服务商开着 MiMo Token Plan 时用的是它自己那一个，普通的 Key 框是锁着的
    function keyField(type) {
        if (type === 'core') return coreKeyInput;
        const tokenPlanInput = $('mimoTokenPlanKeyInput');
        const tokenPlanOn = assistKeyInput && assistKeyInput.disabled && tokenPlanInput && !tokenPlanInput.disabled;
        return tokenPlanOn ? tokenPlanInput : assistKeyInput;
    }

    function resolveKey(type) {
        // ConnectivityManager 是 api_key_settings.js 顶层的常量：哪一项实际用哪把 Key（输入框里的，还是管理簿里的）它最清楚
        try {
            if (typeof ConnectivityManager !== 'undefined' && ConnectivityManager && typeof ConnectivityManager.resolveEffectiveKey === 'function') {
                const resolved = ConnectivityManager.resolveEffectiveKey({ type });
                return { has: Boolean(resolved.key) || Boolean(resolved.secretMasked), masked: Boolean(resolved.secretMasked) };
            }
        } catch (_) {}
        const input = keyField(type);
        return { has: Boolean(input && String(input.value || '').trim()), masked: false };
    }

    function readSide(type) {
        const select = type === 'core' ? coreSelect : assistSelect;
        const provider = select ? String(select.value || '') : '';
        const free = provider === 'free';
        const resolved = free ? { has: true, masked: false } : resolveKey(type);
        return { type, provider, free, name: free ? '' : providerName(type, provider) || provider, hasKey: resolved.has, masked: resolved.masked };
    }

    function keyRow(type) {
        const input = type === 'core' ? coreKeyInput : assistKeyInput;
        return input ? input.closest('.connectivity-input-row') : null;
    }
    function lightStatus(type) {
        const row = keyRow(type);
        const light = row ? row.querySelector('.connectivity-light') : null;
        return light ? (light.dataset.status || '') : '';
    }
    function testButton(type) {
        const row = keyRow(type);
        return row ? row.querySelector('.connectivity-mini-test-btn') : null;
    }
    const subscriptionOn = () => {
        const summary = $('subscription-summary');
        return Boolean(summary && !summary.hidden && String(summary.textContent || '').trim());
    };

    // ── 状态 ──────────────────────────────────────────────────
    let view = 'home';
    let ready = false;          // 配置读出来过没有
    let saved = null;           // 已经保存的那一份：{ core, assist, custom }
    let savedChoices = new Map();   // 记那一份的时候，每个下拉选的是什么
    let dirty = false;          // 表单里有改动还没保存
    let lastEditView = 'key';   // 上一次改东西是在哪一屏
    let lastUserAct = 0;
    let keyEntry = '';          // 从哪张卡进的「服务商和 Key」那一屏：'free' | 'own' | ''
    let maskedNotice = false;   // 刚点过「测一下」，但存着的 Key 页面读不出来
    let poked = false;

    const isBusy = () => Boolean(mainContent && mainContent.classList.contains('api-save-busy'));
    const overlayGone = () => !overlay || overlay.style.display === 'none';

    function snapshot() {
        const customSwitch = $('enableCustomApi');
        saved = { core: readSide('core'), assist: readSide('assist'), custom: Boolean(customSwitch && customSwitch.checked) };
        savedChoices = new Map(Array.from(main.querySelectorAll('select'), (select) => [select, select.value]));
        dirty = false;
        maskedNotice = false;
    }

    // ── 首屏的零件 ─────────────────────────────────────────────
    const pill = UI.createStatePill({ kind: 'idle', title: '' });
    pill.element.hidden = true;
    $('ai-home-state').appendChild(pill.element);

    const cards = {
        free: UI.createPlanCard({ id: 'ai-plan-free', icon: 'gift', title: TEXT.planFree[1], titleKey: key('planFree'), hint: TEXT.planFreeHint[1], hintKey: key('planFreeHint'), onClick: () => openKey('free') }),
        own: UI.createPlanCard({ id: 'ai-plan-own', icon: 'key', title: TEXT.planOwn[1], titleKey: key('planOwn'), hint: TEXT.planOwnHint[1], hintKey: key('planOwnHint'), onClick: () => openKey('own') }),
        sub: UI.createPlanCard({ id: 'ai-plan-sub', icon: 'ticket', title: TEXT.planSub[1], titleKey: key('planSub'), hint: TEXT.planSubHint[1], hintKey: key('planSubHint'), onClick: () => show('plans') }),
    };
    $('ai-home-plans').append(cards.free.element, cards.own.element, cards.sub.element);
    $('ai-home-more').appendChild(UI.createQuietLink({ id: 'ai-open-advanced', label: TEXT.more[1], labelKey: key('more'), onClick: () => show('advanced') }));

    const rarely = UI.createChip({ label: TEXT.rarely[1], labelKey: key('rarely') });
    const head = UI.createScreenHead({ title: '', backLabel: TEXT.back[1], backLabelKey: key('back'), extra: rarely, onBack: () => show('home') });
    head.back.id = 'ai-back';
    const headBox = $('ai-screenhead');   // 在滚动区外面：内容怎么滚，返回和标题都在
    headBox.appendChild(head.element);

    const guide = UI.createGuide({
        compactQuery: COMPACT_QUERY,
        pokeLabel: TEXT.poke[1],
        pokeLabelKey: key('poke'),
        onPoke: () => { poked = !poked; speak(); },
    });
    $('ai-guide').appendChild(guide.element);

    // 「怎么找到 Host」：点一下在输入框下面展开两步，再点收起。脚本没起来时那两步一直开着（模板里不藏）
    const hostHow = $('ai-host-how');
    const hostSteps = $('ai-host-steps');
    const hostRow = $('bailianWorkspaceRow');
    const hostInput = $('bailianWorkspaceIdInput');
    function setHostSteps(open) {
        if (!hostHow || !hostSteps) return;
        hostSteps.hidden = !open;
        hostHow.setAttribute('aria-expanded', open ? 'true' : 'false');
        // 展开的两步可能落在窗口下沿外面：带到看得见的地方
        if (open && hostRow && typeof hostRow.scrollIntoView === 'function') hostRow.scrollIntoView({ block: 'nearest' });
        if (view === 'key') speak();
    }
    // Host 那一格出现了（决策模型走阿里时才有）而且还空着
    function hostIsEmpty() {
        return Boolean(hostRow && hostInput && hostRow.style.display !== 'none' && !hostInput.value.trim());
    }
    if (hostHow && hostSteps) {
        setHostSteps(false);
        hostHow.addEventListener('click', () => setHostSteps(hostSteps.hidden));
    }

    // 订阅那一屏的勾选框是订阅脚本生成的原生 checkbox，它每次重画都是新的节点。这里只管样子：
    // 「使用这个订阅」加上样式库开关的类名；每个功能的勾选框后面补一个样式库的猫爪格（它认前面那个 checkbox 的 :checked）。
    const subscriptionCards = $('subscription-cards');
    function dressSubscriptions() {
        if (!subscriptionCards) return;
        subscriptionCards.querySelectorAll('.subscription-switch > input[type="checkbox"]:not(.nk-switch)').forEach((box) => box.classList.add('nk-switch'));
        subscriptionCards.querySelectorAll('.subscription-tier-label > input[type="checkbox"]').forEach((box) => {
            const next = box.nextElementSibling;
            if (next && next.classList.contains('nk-pawmark')) return;
            const mark = document.createElement('i');
            mark.className = 'nk-pawmark';
            mark.setAttribute('aria-hidden', 'true');
            box.after(mark);
        });
    }
    if (subscriptionCards) {
        dressSubscriptions();
        if (typeof MutationObserver === 'function') new MutationObserver(dressSubscriptions).observe(subscriptionCards, { childList: true, subtree: true });
    }

    // 模板里标了 data-ai-icon 的小格子放上图标
    document.querySelectorAll('[data-ai-icon]').forEach((slot) => {
        if (!slot.firstChild) slot.appendChild(UI.icon(slot.getAttribute('data-ai-icon')));
    });

    // ── 算出首屏该说什么 ────────────────────────────────────────
    function homeState() {
        if (!ready) return null;
        if (!saved || !saved.core.provider || !saved.assist.provider) {
            return { kind: 'error', icon: 'key', title: text('titleError'), titleKey: key('titleError'), statusKind: 'error', status: 'stError', say: 'sayError', plan: '' };
        }
        const sides = [saved.core, saved.assist];
        const bothFree = sides.every((side) => side.free);
        const names = [];
        sides.forEach((side) => {
            // 名字现取：切了语言，下拉里的名字会跟着换；正在重建、取不到时用记下来的那个
            const name = side.free ? text('freeLine') : providerName(side.type, side.provider) || side.name;
            if (!names.includes(name)) names.push(name);
        });
        const base = {
            icon: bothFree ? 'check' : 'key',
            title: names.join(' · '),
            titleKey: bothFree ? key('freeLine') : '',
            stack: names.length > 1,
            plan: bothFree ? 'free' : 'own',
        };
        if (dirty) {
            // 这时保存栏就在下面，点亮的主按钮只留「保存设置」那一颗
            return Object.assign(base, { kind: 'idle', statusKind: 'warn', status: 'stDirty', say: 'sayDirty', action: ['actLook', 'secondary', () => show(lastEditView)] });
        }
        const missing = sides.find((side) => !side.free && !side.hasKey);
        if (saved.custom && (missing || bothFree)) {
            // 开着「按功能单独指定模型」时，主 Key 空着也可能是配齐的（每个功能各用各的），两边都是免费线路也不等于
            // 什么都不用填就能聊（聊天可能指到了别处）：这里判断不了，只说知道的
            return Object.assign(base, { kind: 'idle', icon: 'key', statusKind: '', status: 'stCustom', say: 'sayCustom', action: ['actLook', 'secondary', () => show('advanced')] });
        }
        // 订阅接管了一部分功能时也一样：通用这边没填 Key、或者两边都是免费线路，能不能聊要看订阅，这一屏不知道它好不好。
        // 语音不走订阅，语音的 Key 空着仍然是缺 Key
        if (subscriptionOn() && (bothFree || (missing && missing.type === 'assist'))) {
            return Object.assign(base, { kind: 'idle', icon: 'ticket', statusKind: '', status: 'stSub', say: 'saySub', action: ['actLook', 'secondary', () => show('plans')] });
        }
        if (missing) {
            return Object.assign(base, {
                kind: 'wait', statusKind: 'warn', status: 'stMissing', say: 'sayMissing', missing: true,
                action: ['actFill', 'primary', () => openKey('own', keyField(missing.type))],
            });
        }
        const lights = [lightStatus('core'), lightStatus('assist')];
        if (lights.includes('testing')) {
            return Object.assign(base, { kind: bothFree ? 'ok' : 'idle', statusKind: '', status: 'stTesting', say: 'sayTesting', action: ['actTest', 'secondary', null] });
        }
        if (lights.includes('failed')) {
            return Object.assign(base, { kind: 'error', statusKind: 'error', status: 'stFailed', say: 'sayFailed', action: ['actLook', 'secondary', () => openKey('own')] });
        }
        if (lights.every((status) => status === 'connected')) {
            // 测的只是大字里写的那两家。有功能单独指定了模型、或者走的是订阅时，那几处没测过：圆记号不点亮，她也不说都通了
            const untested = saved.custom ? 'sayCustom' : (subscriptionOn() ? 'saySub' : '');
            const whole = untested ? { kind: 'idle', say: untested } : { kind: 'ok', icon: 'check', say: 'sayOk' };
            return Object.assign(base, { statusKind: 'ok', status: 'stOk', action: ['actTest', 'secondary', runTest] }, whole);
        }
        if (bothFree) {
            return Object.assign(base, { kind: 'ok', statusKind: '', status: 'stFree', say: 'sayFree', action: ['actTest', 'secondary', runTest] });
        }
        return Object.assign(base, { kind: 'idle', statusKind: '', status: 'stSaved', say: maskedNotice ? 'sayMasked' : 'saySaved', action: ['actTest', 'secondary', runTest] });
    }

    let lastAction = '';
    function render() {
        document.body.setAttribute('data-ai-view', view);
        document.body.setAttribute('data-ai-dirty', dirty ? 'true' : 'false');
        const state = homeState();
        if (!state) return;
        pill.element.hidden = false;
        pill.update({
            kind: state.kind, icon: state.icon, title: state.title, titleKey: state.titleKey,
            statusKind: state.statusKind, statusText: text(state.status), statusTextKey: key(state.status),
        });
        wantStack = Boolean(state.stack);
        // 右端的动作只在它变了的时候重建，免得键盘焦点正在上面时被换掉
        const action = state.action || null;
        const actionId = action ? `${action[0]}|${action[1]}|${action[2] ? 'on' : 'off'}` : '';
        if (actionId !== lastAction) {
            lastAction = actionId;
            pill.update({ action: action ? { label: text(action[0]), labelKey: key(action[0]), variant: action[1], onClick: (event) => currentAction(event) } : null });
            if (pill.action) {
                pill.action.id = 'ai-state-action';
                pill.action.disabled = !action[2];
            }
        }
        currentAction = action && action[2] ? action[2] : () => {};
        cards.free.setCurrent(state.plan === 'free');
        cards.own.setCurrent(state.plan === 'own');
        cards.free.setHint(state.plan === 'free' ? text('planInUse') : text('planFreeHint'), state.plan === 'free' ? key('planInUse') : key('planFreeHint'));
        const ownHint = state.plan !== 'own' ? 'planOwnHint' : (state.missing ? 'stMissing' : 'planInUse');
        cards.own.setHint(text(ownHint), key(ownHint));
        const subHint = subscriptionOn() ? 'planSubOn' : 'planSubHint';
        cards.sub.setHint(text(subHint), key(subHint));
        fitPill();
        speak();
    }
    let currentAction = () => {};
    let wantStack = false;
    // 状态胶囊一行放不下时（两家的名字、字母语言的长句、窄窗口），折成「大字一行、短句另起一行」，不截字
    function fitPill() {
        const element = pill.element;
        if (element.hidden || view !== 'home') return;
        pill.update({ stack: wantStack });
        if (wantStack) return;
        const clipped = (node) => Boolean(node) && node.scrollWidth > node.clientWidth + 1;
        if (clipped(element.querySelector('.nk-statepill__title')) || clipped(element.querySelector('.nk-statepill__status > span:last-child'))) {
            pill.update({ stack: true });
        }
    }
    // 量和改放到下一帧：在尺寸回调里直接改版面，浏览器会报「ResizeObserver loop」
    if (typeof ResizeObserver === 'function') new ResizeObserver(() => requestAnimationFrame(fitPill)).observe(main);

    // 她说的那一句：跟着现在在哪一屏、现在是什么状态
    function speak() {
        let line = '';
        if (isBusy()) line = 'saySaving';
        else if (view === 'key') {
            const free = Boolean(saved && saved.core.free && saved.assist.free);
            // 存下来的那一份还缺 Key：把「怎么拿到 Key」那个入口指给她看
            const missing = Boolean(saved && !saved.custom && [saved.core, saved.assist].some((side) => !side.free && !side.hasKey));
            if (keyEntry === 'free') line = free && !dirty ? 'sayKeyFreeNow' : 'sayKeyFree';
            else if (missing) line = 'sayKeyMissing';
            else if (hostIsEmpty()) line = hostSteps && !hostSteps.hidden ? 'sayHostOpen' : 'sayHostEmpty';
            else line = 'sayKey';
        } else if (view === 'plans') line = 'sayPlans';
        else if (view === 'advanced') line = 'sayAdvanced';
        else {
            const state = homeState();
            if (!state) return;
            line = poked && state.say !== 'sayMasked' ? 'sayPoke' : state.say;
        }
        // 缺 Key 时她带路：气泡里一颗按钮，点了打开「快速开始」（和 Key 那一格标签旁边的入口是同一个）
        const quickStart = $('api-quick-start-button');
        let lead = null;
        if (line === 'sayKeyMissing' && quickStart) lead = { label: text('howKey'), labelKey: key('howKey'), onClick: () => quickStart.click() };
        else if (line === 'sayHostEmpty') lead = { label: text('howHost'), labelKey: key('howHost'), onClick: () => setHostSteps(true) };
        guide.say(text(line), key(line), lead);
    }

    // ── 「测一下」──────────────────────────────────────────────
    function runTest() {
        if (!saved || dirty) return;
        let ran = 0;
        let masked = 0;
        [saved.core, saved.assist].forEach((side) => {
            if (!side.free && side.masked) { masked += 1; return; }
            const button = testButton(side.type);
            if (button && !button.disabled) { button.click(); ran += 1; }
        });
        // 存着的 Key 页面读不出来、测不了：不装作测过，让她说明白
        maskedNotice = masked > 0;
        poked = false;
        if (!ran) render();
    }

    // ── 换屏 ──────────────────────────────────────────────────
    function applyView(next) {
        view = next;
        main.setAttribute('data-view', next);
        rarely.hidden = next !== 'advanced';
        if (next === 'key') head.setTitle(text('viewKey'), key('viewKey'));
        else if (next === 'plans') head.setTitle(text('planSub'), key('planSub'));
        else if (next === 'advanced') head.setTitle(text('more'), key('more'));
        if (next !== 'home') poked = false;
        if (next !== 'key') keyEntry = '';
        if (next === 'plans') {
            // 这一屏只有订阅这一块：进来就展开（和用户自己点一下标题是同一件事）
            const toggle = $('subscriptions-toggle-btn');
            if (toggle && toggle.getAttribute('aria-expanded') === 'false') toggle.click();
        }
        if (stage) stage.scrollTop = 0;
        render();
        updateClip();
    }
    function focusOn(target) {
        if (target && typeof target.focus === 'function') {
            try { target.focus({ preventScroll: true }); } catch (_) {}
        }
    }
    // 从首屏进来的那颗入口：回首屏时把键盘焦点还给它。不是从首屏进来的，或者它已经不在了，就给这一屏自己的入口
    const HOME_ENTRY = { key: 'ai-plan-own', plans: 'ai-plan-sub', advanced: 'ai-open-advanced' };
    let homeOpener = '';
    function homeEntry(from) {
        const opener = homeOpener ? $(homeOpener) : null;
        return opener && !opener.disabled ? opener : $(HOME_ENTRY[from]);
    }

    // 滚动区上下沿：哪一侧有内容被卷走，就在 data-ai-clip 里记上 up / down，样式表只在那一侧淡出一小段
    function updateClip() {
        if (!stage) return;
        const up = stage.scrollTop > 1;
        const down = stage.scrollHeight - stage.clientHeight - stage.scrollTop > 1;
        const value = (up ? 'up' : '') + (up && down ? ' ' : '') + (down ? 'down' : '');
        if (stage.getAttribute('data-ai-clip') !== value) stage.setAttribute('data-ai-clip', value);
    }
    if (stage) {
        stage.addEventListener('scroll', updateClip, { passive: true });
        if (typeof ResizeObserver === 'function') {
            const sizes = new ResizeObserver(() => updateClip());
            sizes.observe(stage);
            sizes.observe(main);
        }
        window.addEventListener('resize', updateClip);
        // 换屏的进场动效播完再量一次：动效期间量到的不算数
        main.addEventListener('animationend', (event) => { if (event.target === main) updateClip(); });
        main.addEventListener('animationcancel', (event) => { if (event.target === main) updateClip(); });
    }

    let swapSeq = 0;
    // 整屏换整屏：旧的先淡出，中间留空，新的再进来，不叠在一起
    function show(next, options) {
        if (!VIEWS.includes(next)) return;
        const opts = options || {};
        if (next === view) {
            focusOn(opts.focus);
            render();
            return;
        }
        const from = view;
        if (from === 'home') {
            const active = document.activeElement;
            homeOpener = active && active.closest && active.closest('.ai-home') ? active.id : '';
        }
        const seq = ++swapSeq;
        const leave = opts.instant ? null : UI.beginSwapLeave(main);
        if (leave) UI.beginSwapLeave(headBox);
        const finish = () => {
            if (seq !== swapSeq) return;
            applyView(next);
            UI.revealSwap([main, headBox]);
            // 淡出期间这一块是不可操作的（inert），放开以后才聚焦得上
            focusOn(opts.focus || (next === 'home' ? homeEntry(from) : head.back));
            // 要去填的那个框可能在窗口下沿外面
            if (opts.focus && typeof opts.focus.scrollIntoView === 'function') opts.focus.scrollIntoView({ block: 'nearest' });
        };
        if (leave && leave.done && typeof leave.done.then === 'function') leave.done.then(finish, finish);
        else {
            UI.clearSwapLeave(main);
            UI.clearSwapLeave(headBox);
            finish();
        }
    }

    function openKey(entry, focusTarget) {
        keyEntry = entry;
        const fallback = $('coreApiSelect-dropdown-trigger');
        show('key', { focus: focusTarget && !focusTarget.disabled ? focusTarget : fallback });
        if (view === 'key') speak();
    }

    // 「前往管理簿」、地址上的 ?focus=key_book、别的窗口发来的消息，走的都是 api_key_settings.js 的这个函数。
    // 它要滚到、要聚焦的那个框在哪一屏，就先换到哪一屏：管理簿在「进阶」；
    // MiMo Token Plan 的 Key 不在管理簿里，在通用服务商那一块（「服务商和 Key」那一屏）。
    function screenOf(element) {
        const block = element ? element.closest('#ai-main > [data-ai-view]') : null;
        const views = block ? String(block.getAttribute('data-ai-view') || '').split(/\s+/) : [];
        return views.find((name) => VIEWS.includes(name) && name !== 'home') || '';
    }
    function screenOfKeyBookTarget(options) {
        const providerKey = options && typeof options.providerKey === 'string' ? options.providerKey : '';
        let target = null;
        try {
            if (providerKey && typeof MIMO_TOKEN_PLAN_PROVIDER_KEY !== 'undefined' && providerKey === MIMO_TOKEN_PLAN_PROVIDER_KEY) {
                target = $('mimoTokenPlanKeyInput');
            }
        } catch (_) {}
        return screenOf(target) || 'advanced';
    }
    const expandKeyBook = window.expandAndScrollToKeyBook;
    if (typeof expandKeyBook === 'function') {
        window.expandAndScrollToKeyBook = function (options) {
            show(screenOfKeyBookTarget(options), { instant: true });
            return expandKeyBook.apply(this, arguments);
        };
    }

    // 保存被某一格拦下时，api_key_settings.js 先叫这一下，再去滚动和聚焦：那一格在别的屏就换过去
    function reveal(element) {
        const target = screenOf(element);
        if (target && target !== view) show(target, { instant: true });
    }

    // ── 盯着页面上的变化 ────────────────────────────────────────
    function becomeReady() {
        if (ready || !overlayGone()) return;
        ready = true;
        snapshot();
        render();
    }
    if (overlay && typeof MutationObserver === 'function') {
        new MutationObserver(becomeReady).observe(overlay, { attributes: true, attributeFilter: ['style'] });
    }
    becomeReady();

    // 一次保存结束（成功或失败，api_key_settings.js 都会把表单重新读成已保存的样子）：重新记一份
    let wasBusy = isBusy();
    if (mainContent && typeof MutationObserver === 'function') {
        new MutationObserver(() => {
            const busy = isBusy();
            if (busy === wasBusy) return;
            wasBusy = busy;
            if (!busy && ready) snapshot();
            render();
        }).observe(mainContent, { attributes: true, attributeFilter: ['class'] });
    }

    // 灯变了（测试中、通了、没通）、订阅摘要变了：重新说一遍
    if (typeof MutationObserver === 'function') {
        const watch = new MutationObserver(() => { if (ready) render(); });
        const observeLights = () => {
            ['core', 'assist'].forEach((type) => {
                const row = keyRow(type);
                if (row && !row.dataset.aiWatched) {
                    row.dataset.aiWatched = 'true';
                    watch.observe(row, { subtree: true, attributes: true, attributeFilter: ['data-status'] });
                }
            });
        };
        observeLights();
        // 灯是 api_key_settings.js 读完配置以后才插进来的
        new MutationObserver(observeLights).observe(main, { childList: true, subtree: true });
        const summary = $('subscription-summary');
        // 切了语言，两个服务商下拉会整个重建（异步的，比 localechange 晚）：名字跟着换
        [coreSelect, assistSelect].forEach((select) => { if (select) watch.observe(select, { childList: true }); });
        if (summary) watch.observe(summary, { attributes: true, attributeFilter: ['hidden'], childList: true, characterData: true, subtree: true });
    }

    // 用户在表单里改了东西：记成「有改动还没保存」。订阅那一块是点了就生效的，不算。
    document.addEventListener('pointerdown', (event) => { if (event.isTrusted) lastUserAct = Date.now(); }, true);
    document.addEventListener('keydown', (event) => { if (event.isTrusted) lastUserAct = Date.now(); }, true);
    // 自绘下拉在 click 里改值：按住很久才松手的，从按下那一刻算就过时了
    document.addEventListener('click', (event) => { if (event.isTrusted) lastUserAct = Date.now(); }, true);
    function markEdited() {
        if (!ready || isBusy() || dirty) return;
        dirty = true;
        lastEditView = view === 'home' ? lastEditView : view;
        render();
    }
    // 表单现在的样子。Key 取 api_key_settings.js 认的那个值：存着的 Key 只换了掩码的写法，不算变
    const formValues = () => JSON.stringify(Array.from(main.querySelectorAll('input, select, textarea'), (field) => {
        if (field.type === 'checkbox') return field.checked;
        return field.dataset.maskedSecret && typeof getRealKey === 'function' ? getRealKey(field) : field.value;
    }));
    function onEdit(event) {
        if (!ready || isBusy()) return;
        const target = event.target;
        if (!target || !target.closest || target.closest('#subscriptions-settings')) return;
        // 她的话跟上：Host 填上或清空，当场就变；换了服务商以后 Host 那一格出不出现，要等这一轮事件派发完
        // （这里是捕获阶段，页面自己的处理还没跑）再看一次
        if (view === 'key') {
            speak();
            setTimeout(() => { if (view === 'key') speak(); }, 0);
        }
        if (dirty) return;
        // 脚本自己派发的 change（自绘下拉选中一项）也算，只要它紧跟着用户的一次操作
        if (!event.isTrusted && Date.now() - lastUserAct > 1500) return;
        // 在下拉里又选了一遍现在这一项：它自己没变，但页面可能顺手改了别的格（比如清空 Key），派发完比一比再说
        if (event.type === 'change' && savedChoices.get(target) === target.value) {
            const before = formValues();
            setTimeout(() => { if (formValues() !== before) markEdited(); }, 0);
            return;
        }
        markEdited();
    }
    main.addEventListener('input', onEdit, true);
    main.addEventListener('change', onEdit, true);
    // 有三处是脚本直接改值、不派发 input / change 的：清空单独指定的模型、换 GPT-SoVITS 音色、不再用旧的看图模型。
    // 都只由用户点出来，点完就是有改动（音色点的还是原来那个不算）
    const gsvVoice = $('gptsovitsVoiceId');
    ['confirmClearCustomApi', 'selectGsvVoice', 'stopLegacyVision'].forEach((name) => {
        const original = window[name];
        if (typeof original !== 'function') return;
        window[name] = function (...args) {
            const voice = gsvVoice ? gsvVoice.value : '';
            const result = original.apply(this, args);
            if (name !== 'selectGsvVoice' || !gsvVoice || gsvVoice.value !== voice) markEdited();
            return result;
        };
    });

    window.addEventListener('localechange', () => {
        if (view === 'key') head.setTitle(text('viewKey'), key('viewKey'));
        else if (view === 'plans') head.setTitle(text('planSub'), key('planSub'));
        else if (view === 'advanced') head.setTitle(text('more'), key('more'));
        render();
    });

    // 换屏的口子：api_key_settings.js 拦下保存时用 reveal；别的给测试和以后的页面
    window.nekoAiServiceHome = { show, reveal, getView: () => view, getState: () => homeState() };

    document.body.setAttribute('data-ai-view', view);
    document.body.setAttribute('data-ai-dirty', 'false');
    speak();
})();
