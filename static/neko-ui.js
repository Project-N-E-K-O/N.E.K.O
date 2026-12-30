/**
 * NekoUI：通用界面组件的工厂。样式在 static/css/neko-ui.css。
 *
 * 为什么要有它：以前每个页面、每个面板的开关、滑条、按钮都是各自用内联样式手搭的，
 * 同一个面板里就能看到三种开关。以后要用这几样控件，一律从这里建，不再手写样式：
 *
 *   NekoUI.createSwitch({ checked, onChange })            开关（胶囊）：只给少量的功能总开关
 *   NekoUI.createStarSwitch({ ariaLabel, onPress })       星形总开关：只给喵能力那一个总开关
 *   NekoUI.createCheck({ title, hint, checked, onChange }) 勾选格（盖爪印）：数量多的小开关
 *   NekoUI.createSlider({ min, max, value, onChange })    滑块
 *   NekoUI.enhanceSlider(input)                           把一条现成的滑条变成通用滑块
 *   NekoUI.createVolume({ source })                       音量：静音按钮 + 滑块 + 数值，三样是同一个状态
 *   NekoUI.createButton({ label, variant, onClick })      按钮
 *   NekoUI.createTrack({ options, value, onChange })      档位：几档里选一档（少 / 适中 / 多）
 *   NekoUI.createSelect({ options, value, onChange })     下拉单选：选项多、名字长短不定的（设备、语言）
 *   NekoUI.createField({ value, type, onCommit })         输入框：要用户敲一个值的地方（域名、端口）
 *   NekoUI.createDisclosure({ title, hint })              折叠组：很少动的一组设置先收着，点标题展开
 *   NekoUI.createKeyRecorder({ value, parse, onRecord })  键位框：点一下，再按键，录一个快捷键
 *   NekoUI.createMeter()                                  音量条：只给人看的一条（试麦）
 *   NekoUI.createEars()                                   面板顶边上的一对猫耳
 *   NekoUI.createStatePill({ kind, title, statusText })   状态胶囊：一屏只回答「现在是好的吗」（圆记号、一句大的状态、小状态点、右端一个动作）
 *   NekoUI.createPlanCard({ icon, title, hint, current }) 大方案卡：几条路里选一条，并排放进 .nk-plancards
 *   NekoUI.createScreenHead({ title, onBack, extra })     屏标题那一行：返回圆钮、这一屏的名字、名字后面一个小标签
 *   NekoUI.createQuietLink({ label, onClick, opensWindow })  安静的文字入口：一般不用进去的地方（「进阶」）；去另一个窗口的给 opensWindow
 *   NekoUI.createGuide({ say, onPoke })                   她和气泡：页面角落里的她，加一句她说的话；图从哪来在 NekoUI.guideImage 一处定
 *   NekoUI.createChip({ label })                          小胶囊标签（「一般不用改」），只用来看
 *   NekoUI.attachMarquee(text, row)                       一行放不下的文字：省略号，鼠标移上去滚动着看全
 *   NekoUI.scrollFade(box, scrolled, overflow)            自己写滚动的字套同一个两端渐隐：scrolled() 返回滚出去多少，返回收掉它的函数
 *   NekoUI.attachScrollHint(scroller)                     没滚到底时，底部出渐隐和小三角
 *   NekoUI.floatMenu(menu, anchor, { maxHeight, gap, width, onLost })  把页面自己的下拉贴着按钮画到最上层，返回收起
 *   NekoUI.updateScrollbars()                             浮动滚动条马上重量一次（范围用 data-nk-scrollbar="float" 标，平时不用调）
 *   NekoUI.playLeave(element, done, options)              收起动效播完再做 done，返回可取消句柄 { cancel, done }
 *   NekoUI.leaveGhost(element)                            元素马上要被旧代码摘掉：原地留一个替身淡出
 *   NekoUI.beginSwapLeave(target)                         异步刷新/切换前淡出旧内容并锁住交互，返回 { done, cancel }
 *   NekoUI.clearSwapLeave(target)                         主动清理节点或节点列表上挂起的退场态（nk-swap-leaving / inert）
 *   NekoUI.smoothSwap(container, mutate, options)         同步改 DOM + 自动高度平滑过渡 + 换内容双主题渐入（防瞬切）
 *   NekoUI.smoothInlineSize(element, mutate)              状态按钮改文案时若宽度变化，用 WAAPI 平滑展开/缩回（带超时兜底清理）
 *   NekoUI.revealSwap(target)                             重播单个或一批节点的 .nk-swap-enter 渐入动效
 *   NekoUI.highlightActionRefs(root)                      给说明文案里引用的按钮名（「…」/“…”/«…»/"…"）套 .nk-action-ref
 *   NekoUI.icon(name)                                     线性图标（static/avatar/avatar-ui-icons.js）
 *
 * 不用调、加载了这个文件就有的：浮动滚动条；悬停滚动（写了 text-overflow: ellipsis 又放不下的一行字，鼠标移上去滚动着看全）。
 * 悬停滚动还认三个写在 HTML 上的标记（Vue、React、原生页面都一样写，不用 window.NekoUI，控制台也能用）：
 *   data-nk-hover-row                    写在整张卡、整行、整格上：鼠标移到它里面任何地方，里面放不下的字就滚。
 *                                        高度 96 以内的按钮、li、tr、label 等本来就算「一行」，不用写。
 *   data-nk-hover-row=".card-name"       同上，只滚选择器选中的那几段（要选中带省略号的那个元素自己）；指针落在别的放不下的字上时滚那一段。
 *   data-nk-hover-line                   写在平时折两行、放不下末尾省略的字上（-webkit-line-clamp: 2）：悬停时变成一行滚动，宽高锁住不跳，移开恢复。
 *                                        里面只放文字，不放 <br> 和块级元素。
 *   data-nk-hover-tab                    写在一整块（一页、一个弹窗）上：里面放不下、又不在按钮和链接里的字，只用键盘的人按 Tab 也走得到，聚焦时照样滚。
 *                                        只有这一刻真的放不下的才是停靠点，放得下了就不是。
 *
 * 工厂只管「长什么样、怎么交互」，不管业务：读写哪个设置由调用方在回调里做。
 * 返回的都是原生元素（<input>、<button>），可以照常加类名、data- 属性、事件。
 */
(function () {
    'use strict';

    if (typeof window === 'undefined' || window.NekoUI) return;

    function translate(key, fallback) {
        if (key && typeof window.t === 'function') {
            try {
                const text = window.t(key);
                if (text && text !== key) return text;
            } catch (_) {}
        }
        return fallback || '';
    }

    function addClasses(node, className) {
        String(className || '').split(/\s+/).filter(Boolean).forEach((name) => node.classList.add(name));
    }

    function icon(name, options) {
        if (window.NekoIcons && typeof window.NekoIcons.create === 'function') {
            return window.NekoIcons.create(name, options);
        }
        return document.createElement('span');
    }

    // ── 刚刚被点亮 ──────────────────────────────────────────
    // 一个东西被点亮的那一刻（拨开开关、选中一档、勾上一格、切到一个导航项、她身边的圆钮亮起来）动一下：
    // 给元素加 is-just-lit，样式库按主题播各自的动画（晴窗是「漫」：铺过去、从中心漫开、星转四分之一圈；
    // 星辉是「点」：过曝、金光散开、星迸星芒、小星点散开），播完自己摘掉；还没播完它就不亮了的当场摘掉（见下面 watchUnlit）。
    // 见 neko-ui.css 的 8.5 节。
    // 只在用户操作的那一刻调；程序设值、面板刚打开时不调（不要给已经开着的东西都来一遍）。
    // 元素自己的底得是点亮的（background: var(--nk-lit)）。「减少动效」下什么都不做。
    const FLASH_CLASS = 'is-just-lit';
    const UNFLASH_CLASS = 'is-just-unlit';   // 刚刚被用户取消：现在只有勾选格用它（肉垫抬起来）
    const FLASH_TIMEOUT = 2400;   // 兜底：比两个主题里最长的那一下（星的 --nk-t-glow，900ms）长得多；体验页会把时长调大
    function flash(element) { playMoment(element, FLASH_CLASS); }
    // 用户刚取消的那一刻（勾选格：肉垫抬起来）。规矩和 flash 一样：只在用户操作时调
    function flashOff(element) { playMoment(element, UNFLASH_CLASS); }
    // 状态中途退出（如试听提前停止）时立刻撤销尚未播完的点亮/取消动效，避免高亮残留在空闲态
    function cancelFlash(element) {
        if (!element || !element.classList) return;
        if (typeof element._nekoFlashDone === 'function') element._nekoFlashDone();
        element.classList.remove(FLASH_CLASS, UNFLASH_CLASS);
    }
    // 只收「点亮」那一下；「取消」那一下（is-just-unlit）照常播完
    function endLitMoment(element) {
        if (element && element.classList && element.classList.contains(FLASH_CLASS)) cancelFlash(element);
    }
    // 这一页的共用弹窗（static/common_dialogs.js）是不是晴窗 / 星辉的样子：body 上带这两个类之一。
    // 独立窗口页面带 nk-standalone-page，首页和聊天窗带 nk-dialogs。脚本里只有这一份名单，common_dialogs.js 也问这里；
    // 样式那边是 neko-ui.css「共用弹窗」一节的 body:is(…)，加页面种类时两处一起改。
    const STELLAR_DIALOG_BODY_CLASSES = ['nk-standalone-page', 'nk-dialogs'];
    function usesStellarDialogs() {
        const classList = typeof document !== 'undefined' && document.body ? document.body.classList : null;
        if (!classList || typeof classList.contains !== 'function') return false;
        return STELLAR_DIALOG_BODY_CLASSES.some((name) => classList.contains(name));
    }
    // 「刚刚被点亮」只对还亮着的东西有意义。这一下还没播完它就不亮了（同组的另一颗被选中、导航切到别的分区、开关又被拨回去），
    // 这一下当场结束：不然类名还挂着，点亮的底照画（晴窗里还接着往右铺），字色却已经是没选中的，等动画播完底色才一下子没了。
    // 亮不亮看它自己身上的标记：原生勾选框、单选看 checked；别的看下面这几个属性和类名。
    // 插件管理页的 frontend/plugin-manager/src/motion/nkFlash.ts 有一份一样的，两边一起改
    const LIT_ATTRIBUTES = ['aria-pressed', 'aria-selected', 'aria-current', 'aria-checked'];
    const LIT_CLASSES = ['active', 'is-active', 'is-checked'];
    function isLitNow(node) {
        if (node.matches('input[type="checkbox"], input[type="radio"]')) return node.checked;
        return LIT_ATTRIBUTES.some((name) => {
            const value = node.getAttribute(name);
            return value !== null && value !== 'false';
        }) || LIT_CLASSES.some((name) => node.classList.contains(name));
    }
    // 看着 node：亮过之后又不亮了，就调 end。开始时还没亮的（框架下一拍才把选中画上去）等它亮起来再算；
    // 一直不亮的（主按钮这类没有选中状态的）什么都不做。返回停止看的函数
    function watchUnlit(node, end) {
        if (typeof MutationObserver !== 'function') return () => {};
        let seenLit = isLitNow(node);
        const check = () => {
            if (isLitNow(node)) seenLit = true;
            else if (seenLit) end();
        };
        const observer = new MutationObserver(check);
        observer.observe(node, { attributes: true, attributeFilter: ['class'].concat(LIT_ATTRIBUTES) });
        // checked 不是属性，上面看不到；单选被同组另一个顶掉时自己连 change 都不发，所以在整页上听
        const doc = node.matches('input') ? node.ownerDocument : null;
        if (doc) doc.addEventListener('change', check, true);
        return () => {
            observer.disconnect();
            if (doc) doc.removeEventListener('change', check, true);
        };
    }
    function playMoment(element, className) {
        if (!element || !element.classList || !element.isConnected) return;
        if (typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
        // 连着点两下：先把上一次的摘掉、强制算一次样式，动画才会从头再播。
        // 平时不强制算：状态（:checked、aria-current）和这个类名要在同一次样式计算里生效，过渡才会按这一下的节奏走
        if (element._nekoFlashDone) { element._nekoFlashDone(); void element.offsetWidth; }
        element.classList.add(className);
        let timer = 0;
        let finished = false;
        let unwatch = null;
        const done = () => {
            if (finished) return;
            finished = true;
            clearTimeout(timer);
            if (unwatch) unwatch();
            element.classList.remove(className);
            if (element._nekoFlashDone === done) element._nekoFlashDone = null;
        };
        timer = setTimeout(done, FLASH_TIMEOUT);
        element._nekoFlashDone = done;
        // 只管「点亮」这一下；「取消」那一下（is-just-unlit，勾选格的肉垫抬起来）本来就是在不亮的时候播的
        if (className === FLASH_CLASS) unwatch = watchUnlit(element, done);
        // 这一下里有好几个动画（元素自己的、星和小星点在伪元素上的），时长各不相同，而且跟着主题变：
        // 等它们全部播完再摘类名。不会结束的（呼吸那一类）不等
        if (typeof element.getAnimations === 'function') {
            let running = [];
            try {
                running = element.getAnimations({ subtree: true }).filter((animation) => {
                    const effect = animation.effect;
                    if (!effect || effect.target !== element) return false;
                    const timing = typeof effect.getComputedTiming === 'function' ? effect.getComputedTiming() : null;
                    return !!timing && Number.isFinite(timing.endTime);
                });
            } catch (_) { running = []; }
            if (running.length) {
                Promise.all(running.map((animation) => animation.finished.catch(() => {}))).then(done);
            } else {
                // 这个元素在这一下里什么都不播（它的样式没写、或者它现在不显示）：类名不用挂着
                setTimeout(done, 0);
            }
        }
    }

    // 等待刚刚触发的点亮动效（is-just-lit，如晴窗 nk-wash / 星辉 nk-flare）亮起来再执行离场、切页或弹窗关闭，
    // 默认上限跟随当前主题的基础节奏变量 --nk-t-base（晴窗 360ms、星辉 150ms），避免按钮刚点下去就被瞬切也避免久等；
    // 「减少动效」或当前未播动效时立刻返回。
    function parseCssMsList(raw) {
        return String(raw || '').split(',').map((part) => {
            const trimmed = part.trim();
            const value = parseFloat(trimmed);
            if (!Number.isFinite(value)) return 0;
            return /ms$/i.test(trimmed) ? value : value * 1000;
        });
    }

    function parseCssMs(raw, fallback) {
        const max = parseCssMsList(raw).reduce((acc, cur) => Math.max(acc, cur), 0);
        return max > 0 ? max : fallback;
    }

    function computeTransitionTimeoutMs(style, targetProperty) {
        if (!style) return 0;
        const durations = parseCssMsList(style.transitionDuration);
        const delays = parseCssMsList(style.transitionDelay);
        const props = String(style.transitionProperty || '')
            .split(',')
            .map((part) => part.trim().toLowerCase())
            .filter(Boolean);
        const wanted = targetProperty ? String(targetProperty).trim().toLowerCase() : '';
        if (props.length > 0) {
            if (wanted) {
                let matchedIndex = -1;
                for (let index = 0; index < props.length; index += 1) {
                    if (props[index] === wanted || props[index] === 'all') {
                        matchedIndex = index;
                    }
                }
                if (matchedIndex === -1) return 0;
                const dur = durations[matchedIndex % durations.length] || 0;
                const del = delays[matchedIndex % delays.length] || 0;
                return dur > 0 || del > 0 ? Math.max(0, dur + del) : 0;
            }
            let longest = 0;
            for (let index = 0; index < props.length; index += 1) {
                if (props[index] === 'none') continue;
                const dur = durations[index % durations.length] || 0;
                const del = delays[index % delays.length] || 0;
                if (dur > 0 || del > 0) {
                    longest = Math.max(longest, Math.max(0, dur + del));
                }
            }
            return longest;
        }
        return durations.reduce((most, dur, index) => {
            const del = delays[index % delays.length] || 0;
            return dur > 0 || del > 0 ? Math.max(most, Math.max(0, dur + del)) : most;
        }, 0);
    }

    function readBaseDurationMs(element, fallback) {
        const targets = [element, typeof document !== 'undefined' ? document.documentElement : null];
        for (let index = 0; index < targets.length; index += 1) {
            const target = targets[index];
            if (!target || typeof window.getComputedStyle !== 'function') continue;
            try {
                const ms = parseCssMs(window.getComputedStyle(target).getPropertyValue('--nk-t-base'), 0);
                if (ms > 0) return ms;
            } catch (_) {}
        }
        return fallback;
    }

    function waitFlash(element, options) {
        if (!element || !element.isConnected || prefersReducedMotion()) return Promise.resolve();
        if (!element.classList || !element.classList.contains(FLASH_CLASS)) return Promise.resolve();
        const opts = typeof options === 'number' ? { maxMs: options } : (options || {});
        let maxWait = Number(opts.maxMs);
        if (!Number.isFinite(maxWait) || maxWait <= 0) {
            maxWait = readBaseDurationMs(element, 360);
        }
        maxWait = Math.max(0, Math.min(maxWait, 900));
        let own = [];
        if (typeof element.getAnimations === 'function') {
            try {
                own = element.getAnimations({ subtree: false }).filter((animation) => {
                    const effect = animation.effect;
                    if (!effect || effect.target !== element || effect.pseudoElement) return false;
                    const timing = typeof effect.getComputedTiming === 'function' ? effect.getComputedTiming() : null;
                    return !!timing && Number.isFinite(timing.endTime);
                });
            } catch (_) { own = []; }
            if (!own.length) return Promise.resolve();
        }
        return new Promise((resolve) => {
            let settled = false;
            const finish = () => {
                if (settled) return;
                settled = true;
                clearTimeout(timer);
                resolve();
            };
            const timer = setTimeout(finish, maxWait);
            if (own.length) {
                Promise.all(own.map((animation) => animation.finished.catch(() => {}))).then(finish);
            }
        });
    }

    // 等待元素自身的 CSS transition（如切换内容前的退场淡出）结束，带时长兜底；「减少动效」或时长为 0 时立刻返回。
    function waitTransition(element, options) {
        if (!element || !element.isConnected || prefersReducedMotion()) return Promise.resolve();
        const opts = options || {};
        let durationMs = Number(opts.fallbackMs);
        if (!Number.isFinite(durationMs) || durationMs <= 0) {
            try {
                const style = getComputedStyle(element);
                durationMs = computeTransitionTimeoutMs(style, opts.property);
            } catch (_) { durationMs = 0; }
        }
        if (durationMs <= 1) return Promise.resolve();
        return new Promise((resolve) => {
            let settled = false;
            const finish = () => {
                if (settled) return;
                settled = true;
                clearTimeout(timer);
                element.removeEventListener('transitionend', onEnd);
                element.removeEventListener('transitioncancel', onEnd);
                resolve();
            };
            const onEnd = (event) => {
                if (event.target !== element) return;
                if (opts.property && event.propertyName !== opts.property) return;
                finish();
            };
            element.addEventListener('transitionend', onEnd);
            element.addEventListener('transitioncancel', onEnd);
            const timer = setTimeout(finish, durationMs + 50);
        });
    }

    // 旧开关和旧勾选格（她身边面板里的「主动搭话」「看屏幕」、设置里的话题格和进阶里的旧开关项）是旧代码建的，
    // 不是工厂建的，没有地方替它们调 flash。在这里统一看着：用户点了一下，点之前它关着、点之后开了，就给它来一下。
    // 程序改它们的状态不会走到这里。工厂建的开关、勾选格在各自的 change 里调，不归这里管。
    const LEGACY_HOSTS = '.nk-toggle-row, .nk-setrow--legacy, .nk-topic, .nk-check[role="switch"]';
    const legacyMark = (host) => host.querySelector('.nk-switch-shim') || (host.matches('.nk-topic, .nk-check[role="switch"]') ? host.querySelector('.nk-pawmark') : null);
    const legacyIsOn = (host, mark) => mark.getAttribute('aria-checked') === 'true' || host.getAttribute('aria-checked') === 'true'
        || (host.matches('.nk-topic') && !!host.querySelector('input:checked'));
    const segButtonIsActive = (btn) => btn.getAttribute('aria-pressed') === 'true'
        || btn.getAttribute('aria-selected') === 'true'
        || btn.classList.contains('active');
    if (typeof document !== 'undefined' && document.addEventListener) {
        document.addEventListener('click', (event) => {
            const target = event.target && typeof event.target.closest === 'function' ? event.target : null;
            if (!target) return;

            // 全局点亮态按钮与分段切换动效：只对原版规范中「点亮态」控件（主按钮、星角、分段选中项）
            // 触发 NekoUI.flash（晴窗 nk-wash+转星 / 星辉 nk-flare+迸星芒+星点）；非主按钮按原版走纯缩放按压。
            const segBtn = target.closest('.nk-seg > button');
            if (segBtn && !segBtn.disabled && !segBtn.classList.contains('disabled')) {
                const wasActive = segButtonIsActive(segBtn);
                const verifySeg = () => {
                    if (!segBtn.isConnected) return;
                    if (!wasActive && segButtonIsActive(segBtn)) flash(segBtn);
                };
                if (typeof window.requestAnimationFrame === 'function') window.requestAnimationFrame(() => window.requestAnimationFrame(verifySeg));
                else setTimeout(verifySeg, 40);
            } else {
                // 共用弹窗（common_dialogs.js）的主按钮：只有弹窗是晴窗 / 星辉样子的页面才点亮
                const primarySelector = usesStellarDialogs()
                    ? '.nk-btn--primary, .nk-starcorner, .modal-btn-primary'
                    : '.nk-btn--primary, .nk-starcorner';
                const btn = target.closest(primarySelector);
                if (btn && !btn.disabled && btn.getAttribute('aria-disabled') !== 'true') {
                    flash(btn);
                }
            }

            const host = target.closest(LEGACY_HOSTS);
            const mark = host ? legacyMark(host) : null;
            if (!mark) return;
            const wasOn = legacyIsOn(host, mark);
            // 旧代码是在点击的处理里改状态的，有的还要等一拍：过两帧再看
            const check = () => {
                if (!mark.isConnected) return;
                const isOn = legacyIsOn(host, mark);
                if (!wasOn && isOn) flash(mark);
                else if (wasOn && !isOn && mark.classList.contains('nk-pawmark')) flashOff(mark);
            };
            if (typeof window.requestAnimationFrame === 'function') window.requestAnimationFrame(() => window.requestAnimationFrame(check));
            else setTimeout(check, 40);
        }, true);
    }

    // ── 开关 ────────────────────────────────────────────────
    // 一个真的 checkbox：键盘、读屏、表单行为都是浏览器自带的，样子跟着 checked 走，不需要另外同步。
    function createSwitch(options) {
        const opts = options || {};
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.className = 'nk-switch';
        addClasses(input, opts.className);
        input.setAttribute('role', 'switch');
        if (opts.id) input.id = opts.id;
        input.checked = !!opts.checked;
        const label = translate(opts.ariaLabelKey, opts.ariaLabel);
        if (label) input.setAttribute('aria-label', label);
        if (opts.ariaLabelKey) input.setAttribute('data-i18n-aria', opts.ariaLabelKey);
        if (opts.disabled) input.disabled = true;
        // change 只在用户操作时触发：拨开的那一刻扫一道光
        input.addEventListener('change', () => {
            if (input.checked) flash(input);
            if (typeof opts.onChange === 'function') opts.onChange(input.checked, input);
        });
        return {
            element: input,
            input,
            // 程序改值：不触发 onChange（那是给用户操作用的）。改成关的时候点亮那一下要当场收掉：
            // checked 变了既不改属性也不发 change，样式库自己看不到
            setChecked(value) {
                input.checked = !!value;
                if (!input.checked) endLitMoment(input);
            },
            setDisabled(disabled) { input.disabled = !!disabled; }
        };
    }

    // ── 星形总开关 ──────────────────────────────────────────
    // 喵能力的总开关，别的总开关用 createSwitch。一颗 role="switch" 的按钮：按下去之后开不开、关不关由用的地方定
    //（关之前可能要先问一句），所以它自己不改状态，只报「按了」；状态由用的地方用 setState 画上去。
    //   state：'on' 开着 / 'off' 关着 / 'warn' 开着但还用不了 / 'unread' 还不知道开没开（点不了）
    const STAR_SWITCH_PATH = 'M12 0C12.7 6.9 17.1 11.3 24 12C17.1 12.7 12.7 17.1 12 24C11.3 17.1 6.9 12.7 0 12C6.9 11.3 11.3 6.9 12 0Z';
    const STAR_SWITCH_STATES = ['on', 'off', 'warn', 'unread'];
    function createStarSwitch(options) {
        const opts = options || {};
        const SVG = 'http://www.w3.org/2000/svg';
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'nk-starswitch';
        addClasses(button, opts.className);
        if (opts.id) button.id = opts.id;
        button.setAttribute('role', 'switch');
        const label = translate(opts.ariaLabelKey, opts.ariaLabel);
        if (label) button.setAttribute('aria-label', label);
        if (opts.ariaLabelKey) button.setAttribute('data-i18n-aria', opts.ariaLabelKey);
        const part = (name) => {
            const node = document.createElement('span');
            node.className = 'nk-starswitch__' + name;
            return node;
        };
        const rail = part('rail');
        rail.setAttribute('aria-hidden', 'true');
        rail.appendChild(part('dots'));
        rail.appendChild(part('tail'));
        const star = document.createElementNS(SVG, 'svg');
        star.setAttribute('class', 'nk-starswitch__star');
        star.setAttribute('viewBox', '0 0 24 24');
        const path = document.createElementNS(SVG, 'path');
        path.setAttribute('d', STAR_SWITCH_PATH);
        star.appendChild(path);
        rail.appendChild(star);
        button.appendChild(rail);
        let state = '';
        const setState = (next) => {
            const value = STAR_SWITCH_STATES.indexOf(next) >= 0 ? next : 'unread';
            if (value === state) return;
            state = value;
            const on = value === 'on' || value === 'warn';
            button.classList.toggle('is-on', on);
            button.classList.toggle('is-off', value === 'off');
            button.classList.toggle('is-warn', value === 'warn');
            button.classList.toggle('is-unread', value === 'unread');
            button.setAttribute('aria-checked', String(on));
            button.disabled = value === 'unread';
            if (value !== 'on') endLitMoment(star);
        };
        setState(opts.state || 'unread');
        button.addEventListener('click', () => {
            if (button.disabled || button.getAttribute('aria-busy') === 'true') return;
            if (typeof opts.onPress === 'function') opts.onPress(state, button);
        });
        return {
            element: button,
            star,
            get state() { return state; },
            setState,
            // 在换的路上：再按不重复发。不用 disabled，键盘的焦点不能丢
            setBusy(busy) {
                if (busy) button.setAttribute('aria-busy', 'true');
                else button.removeAttribute('aria-busy');
            },
            setHint(text) {
                if (text) button.title = text;
                else button.removeAttribute('title');
            },
            // 用户刚把它点亮的那一下。和 flash 一样的规矩：只在用户操作的那一刻调
            flash() { flash(star); }
        };
    }

    // ── 勾选格 ──────────────────────────────────────────────
    // 数量多的小开关用它；少量的功能总开关才用上面的胶囊开关。
    // 一格 = 左边一个盖爪印的勾选框 + 名字 + 可选的一句说明。整格是一个 <label>，里面是真的 checkbox：
    // 点哪里都能切换，键盘、读屏是浏览器自带的。几格放进一个 class="nk-checks" 的容器里。
    function createCheck(options) {
        const opts = options || {};
        const root = document.createElement('label');
        root.className = 'nk-check';
        addClasses(root, opts.className);
        const input = document.createElement('input');
        input.type = 'checkbox';
        if (opts.id) input.id = opts.id;
        input.checked = !!opts.checked;
        const mark = document.createElement('i');
        mark.className = 'nk-pawmark';
        mark.setAttribute('aria-hidden', 'true');
        root.appendChild(input);
        root.appendChild(mark);
        const title = document.createElement('span');
        title.className = 'nk-check__title';
        title.textContent = translate(opts.titleKey, opts.title);
        if (opts.titleKey) title.setAttribute('data-i18n', opts.titleKey);
        root.appendChild(title);
        const hintText = translate(opts.hintKey, opts.hint);
        let hint = null;
        if (hintText) {
            hint = document.createElement('span');
            hint.className = 'nk-check__hint';
            hint.textContent = hintText;
            if (opts.hintKey) hint.setAttribute('data-i18n', opts.hintKey);
            root.appendChild(hint);
        }
        const setDisabled = (disabled) => {
            input.disabled = !!disabled;
            root.setAttribute('aria-disabled', disabled ? 'true' : 'false');
        };
        setDisabled(!!opts.disabled);
        input.addEventListener('change', () => {
            // 勾上：她踩了一个爪印；取消：肉垫抬起来
            if (input.checked) flash(mark);
            else flashOff(mark);
            if (typeof opts.onChange === 'function') opts.onChange(input.checked, input);
        });
        fitChecks(root);
        return {
            element: root,
            input,
            title,
            hint,   // 没给说明时是 null
            // 程序改值：不触发 onChange（那是给用户操作用的）。改成没勾的时候爪印踩下去那一下当场收掉（同开关）；
            // 用户刚取消、肉垫正在抬起来的那一下不动（保存后再同步一次状态是常见写法）
            setChecked(value) {
                input.checked = !!value;
                if (!input.checked) endLitMoment(mark);
            },
            setDisabled
        };
    }

    // 说明在半行宽里放不下一行的那一格，自己占一整行（说明只许一行，设计规范 2.9）。
    // 这一块正显示着就直接量：说明折成了两行就算放不下。量不到的时候（还没显示）按字数估，估的是「超过两行」。
    // 文字会跟着语言变，所以每次要显示这一块之前再调一次：传一个容器，里面所有的格都重新判断。
    const CHECK_WIDE_UNITS = 40;
    function fitChecks(scope) {
        if (!scope) return;
        const cells = scope.classList && scope.classList.contains('nk-check') ? [scope] : Array.from(scope.querySelectorAll('.nk-check'));
        cells.forEach((cell) => {
            const hint = cell.querySelector('.nk-check__hint');
            const text = hint ? hint.textContent || '' : '';
            let units = 0;
            // 中日韩文字一个算一格，字母、数字、标点大约半格
            for (const ch of text) units += ch.codePointAt(0) >= 0x2E80 ? 1 : 0.55;
            let wide = units > CHECK_WIDE_UNITS;
            if (!wide && hint) {
                // 先按半行宽摆，再看说明有没有折行
                cell.classList.remove('nk-check--wide');
                const line = parseFloat(getComputedStyle(hint).lineHeight);
                if (hint.offsetHeight > 0 && Number.isFinite(line) && line > 0) wide = hint.offsetHeight > line * 1.5;
            }
            cell.classList.toggle('nk-check--wide', wide);
        });
    }

    // 同张卡片里的几行档位（.nk-setrow--track .nk-track）：按当前语言实际渲染宽度同步步距（--nk-track-step）和末档右距（--nk-track-end）。
    // 这样不管哪一种语言的译文长短不同：
    //   1. 末档常见短语（如英文 Breathing orb、西文 Esfera respirante）不会被卡死在 64px 硬折成两行；
    //   2. 同一张卡里各行档位共用同一列步距和末档位置，最右圆点及向左对应的各列圆点（含二选一的左星）严丝合缝竖向对齐；
    //   3. 遇到极长多词译文（如俄文 Без ограничений (VSync)）时按上限封顶，自然折成居中两行而不撑爆卡片。
    const TRACK_MIN_STEP = 64;
    const TRACK_MIN_END = 32;
    const TRACK_MAX_END = 64;
    const TRACK_PAD = 16;
    const TRACK_SAFETY = 2;
    function fitTracks(scope) {
        if (!scope || !document.body) return;
        const cards = new Set();
        if (scope.classList && scope.classList.contains('nk-groupcard')) {
            cards.add(scope);
        } else {
            const enclosing = typeof scope.closest === 'function' ? scope.closest('.nk-groupcard') : null;
            if (enclosing) cards.add(enclosing);
            if (typeof scope.querySelectorAll === 'function') {
                scope.querySelectorAll('.nk-groupcard').forEach((card) => cards.add(card));
            }
        }
        cards.forEach((card) => {
            if (!card.isConnected || card.getClientRects().length === 0) return;
            const visible = [];
            card.querySelectorAll('.nk-setrow--track .nk-track').forEach((track) => {
                const row = track.closest('.nk-setrow--track');
                if (!row || track.getClientRects().length === 0 || row.getClientRects().length === 0) return;
                const stops = Array.from(track.querySelectorAll(':scope > button')).filter((btn) => btn.getClientRects().length > 0);
                if (stops.length < 2) return;
                const ctl = track.closest('.nk-setrow__ctl');
                const rowStyle = getComputedStyle(row);
                const rowPadX = (parseFloat(rowStyle.paddingLeft) || 0) + (parseFloat(rowStyle.paddingRight) || 0);
                let availW = Math.floor(row.clientWidth - rowPadX);
                if (ctl) {
                    const val = ctl.querySelector(':scope > .nk-setrow__value');
                    if (val && val.getClientRects().length > 0) {
                        availW -= Math.ceil(val.getBoundingClientRect().width) + 12;
                    }
                }
                if (availW <= 0) return;
                visible.push({ track, row, stops, availW });
            });
            if (!visible.length) return;

            const probe = document.createElement('span');
            probe.setAttribute('aria-hidden', 'true');
            probe.style.cssText = 'position:fixed;left:-99999px;top:0;visibility:hidden;pointer-events:none;margin:0;padding:0;border:0;box-sizing:border-box;font-weight:500;';
            card.appendChild(probe);
            const measured = [];
            try {
                visible.forEach((entry) => {
                    const style = getComputedStyle(entry.stops[0]);
                    probe.style.fontFamily = style.fontFamily;
                    probe.style.fontSize = style.fontSize;
                    probe.style.fontStyle = style.fontStyle;
                    probe.style.lineHeight = style.lineHeight;
                    probe.style.letterSpacing = style.letterSpacing;
                    const single = [];
                    const min = [];
                    entry.stops.forEach((stop) => {
                        const label = stop.querySelector('span') || stop;
                        const text = (label.textContent || '').trim();
                        probe.textContent = text;
                        probe.style.whiteSpace = 'nowrap';
                        probe.style.width = 'max-content';
                        single.push(probe.getBoundingClientRect().width);
                        probe.style.whiteSpace = 'normal';
                        probe.style.width = 'min-content';
                        min.push(probe.getBoundingClientRect().width);
                    });
                    measured.push({ track: entry.track, n: entry.stops.length, availW: entry.availW, single, min });
                });
            } finally {
                probe.remove();
            }

            let cardEnd = TRACK_MIN_END;
            let cardStep = TRACK_MIN_STEP;
            const maxLabelCap = TRACK_MAX_END * 2 + TRACK_PAD;
            measured.forEach((item) => {
                const last = item.n - 1;
                const needEnd = Math.min(TRACK_MAX_END, Math.max(TRACK_MIN_END, Math.ceil((item.single[last] + TRACK_SAFETY) / 2)));
                if (needEnd > cardEnd) cardEnd = needEnd;
                for (let i = 0; i < item.n; i += 1) {
                    const minCol = Math.ceil(item.min[i] + TRACK_PAD + TRACK_SAFETY);
                    const fullCol = Math.ceil(item.single[i] + TRACK_PAD + TRACK_SAFETY);
                    const needCol = i === last
                        ? Math.max(minCol, needEnd * 2)
                        : Math.min(fullCol, Math.max(minCol, maxLabelCap));
                    if (needCol > cardStep) cardStep = needCol;
                }
            });
            if (cardStep < cardEnd * 2) cardStep = cardEnd * 2;
            const maxAffordable = Math.min(...measured.map((item) => Math.floor(item.availW / item.n)));
            if (maxAffordable > 0 && cardStep > maxAffordable) {
                cardStep = maxAffordable;
                cardEnd = Math.min(cardEnd, Math.floor(cardStep / 2));
                if (cardStep >= TRACK_MIN_STEP && cardEnd < TRACK_MIN_END) cardEnd = TRACK_MIN_END;
            }
            measured.forEach((item) => {
                item.track.style.setProperty('--nk-track-step', `${cardStep}px`);
                item.track.style.setProperty('--nk-track-end', `${cardEnd}px`);
                item.track.setAttribute('data-nk-fitted', 'true');
            });
        });
    }

    // ── 一行放不下的文字 ────────────────────────────────────
    // 设备名、窗口标题这类长短不定的字：只占一行，放不下用省略号截断，鼠标移上去（或键盘聚焦）时滚动着把后半截露出来，
    // 移开回到开头。不许自由折行：一行变两行会把整个面板的排版顶乱。
    // 做法和聊天输入框里的选项文字（react-neko-chat 的 composer-option-marquee）一样，速度、停顿用同一组数。
    // text：显示文字的元素；trigger：鼠标移到谁身上就开始滚（一般是文字所在的那一行），不给就是文字自己。
    // 滚动靠 text-indent，不往文字外面套元素：调用方以后直接给 text.textContent 赋值也不会弄坏它。
    // 只是写了省略号的字不用调它：「悬停滚动」那一节整页自动管。要保证这段字只占一行、或者要整行都触发时才用。速度的几个数、两端的渐隐也在那一节。
    // trigger 可以是整张卡。平时要折两行的字不能用它（它只排一行），用那一节的 data-nk-hover-line。
    function attachMarquee(text, trigger) {
        if (!text || text._nekoMarquee) return text;
        text._nekoMarquee = true;
        text.classList.add('nk-marquee');
        const host = trigger || text;
        let inside = false;
        let clearFade = null;
        const stop = () => {
            if (clearFade) clearFade();
            clearFade = null;
            text.removeAttribute('data-nk-marquee');
            text.style.removeProperty('--nk-marquee-distance');
            text.style.removeProperty('--nk-marquee-duration');
        };
        const start = () => {
            stop();
            const overflow = Math.ceil(text.scrollWidth - text.clientWidth);
            if (overflow < MARQUEE_MIN_DISTANCE) return;
            const distance = overflow + marqueeEndPadding(overflow);
            const duration = marqueeDuration(distance);
            text.style.setProperty('--nk-marquee-distance', distance + 'px');
            text.style.setProperty('--nk-marquee-duration', duration + 'ms');
            text.setAttribute('data-nk-marquee', 'true');
            clearFade = scrollFade(text, () => -parseFloat(getComputedStyle(text).textIndent), overflow);
        };
        host.addEventListener('pointerenter', () => { inside = true; start(); });
        host.addEventListener('pointerleave', () => { inside = false; stop(); });
        // 指针停在整张卡上、点了卡里的按钮：焦点进出不关正在滚的字的事，别从头再来
        host.addEventListener('focusin', () => { if (!inside || !clearFade) start(); });
        host.addEventListener('focusout', () => { if (!inside) stop(); });
        return text;
    }

    // ── 贴着按钮开的浮层 ────────────────────────────────────
    // 页面自己写的下拉、菜单（不是 createSelect 建的那种）挂在会裁切、会滚的面板里时用它：
    // 元素留在原来的位置（样式、读屏关系、点外面收起都照旧），只是用 popover 画到最上层，不再被面板裁掉。
    // 开在下面；下面放不下而上面更宽裕就开在上面。高度不超过那一边剩下的，超出的自己滚。
    // 先让 menu 显示出来（display / 类名），再调；收起时调返回的函数。
    // options：maxHeight 平时最高多少（默认 240）；gap 离按钮多远（默认 6）；width 'anchor'（默认，和按钮一样宽）或 'own'；
    //          align 'start'（默认，左边对齐按钮）或 'end'（右边对齐）；
    //          onLost() 按钮滚出视野、被别的东西盖住时调，这时该把它收起。
    // 浏览器没有 popover 时什么都不做，走原来的样式。
    // 记长属性，不记 inset、margin 这些简写：页面只写了 margin-left 时，简写读出来是空的，收起后就还不回去
    const FLOAT_PROPS = ['position', 'top', 'right', 'bottom', 'left', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
        'color', 'box-sizing', 'width', 'max-height',
        'transition-property', 'transition-duration', 'transition-timing-function', 'transition-delay', 'transition-behavior'];
    function floatMenu(menu, anchor, options) {
        const opts = options || {};
        if (!menu || !anchor || typeof menu.showPopover !== 'function') return () => {};
        const limit = opts.maxHeight || 240;
        const gap = opts.gap === undefined ? 6 : opts.gap;
        const edge = 8;
        const saved = FLOAT_PROPS.map((name) => [name, menu.style.getPropertyValue(name), menu.style.getPropertyPriority(name)]);
        menu.setAttribute('popover', 'manual');
        // 浏览器给 popover 的默认样式：居中、系统字色
        menu.style.position = 'fixed';
        menu.style.inset = 'auto';
        menu.style.margin = '0';
        menu.style.color = 'inherit';
        menu.style.transition = 'none';   // 位置和宽度一次到位，别从居中那一版滑过来
        menu.style.boxSizing = 'border-box';   // 下面按整个框算高度
        if (opts.width !== 'own') menu.style.width = anchor.getBoundingClientRect().width + 'px';
        menu.showPopover();

        const place = () => {
            const rect = anchor.getBoundingClientRect();
            const below = window.innerHeight - rect.bottom - gap - edge;
            const above = rect.top - gap - edge;
            const scrolled = menu.scrollTop;   // 放开高度量一下会把它顶回去：量完还原，别让正在选的那一项跳走
            if (opts.width !== 'own') menu.style.width = rect.width + 'px';
            menu.style.maxHeight = limit + 'px';
            const wanted = menu.offsetHeight;
            const up = below < wanted && above > below;
            menu.style.maxHeight = Math.max(0, Math.min(limit, up ? above : below)) + 'px';
            menu.scrollTop = scrolled;
            const left = opts.align === 'end' ? rect.right - menu.offsetWidth : rect.left;
            menu.style.left = Math.max(edge, Math.min(left, window.innerWidth - menu.offsetWidth - edge)) + 'px';
            menu.style.top = (up ? rect.top - gap - menu.offsetHeight : rect.bottom + gap) + 'px';
        };
        const anchorInSight = () => {
            const rect = anchor.getBoundingClientRect();
            const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
            // 按钮暂时不接鼠标（新手引导会禁点）时按点找不到它：只看还在不在窗口里
            if (getComputedStyle(anchor).pointerEvents === 'none') return x > 0 && y > 0 && x < window.innerWidth && y < window.innerHeight;
            return anchor.contains(document.elementFromPoint(x, y));
        };
        const onMove = (event) => {
            if (event.type === 'scroll' && event.target instanceof Node && menu.contains(event.target)) return;
            // 先跟过去再看按钮还露着没有：它可能正好滚到菜单原来的位置底下
            if (menu.isConnected) place();
            if ((!menu.isConnected || !anchorInSight()) && typeof opts.onLost === 'function') opts.onLost();
        };
        // 按钮自己变高（多选选中的标签折行）、菜单的内容重建后高度变了，都重新摆；整块被页面拿掉了就自己收干净，不留监听
        let placeFrame = null;
        const watcher = typeof ResizeObserver !== 'function' ? null : new ResizeObserver(() => {
            if (placeFrame !== null) return;
            // place 会修改被观察的菜单尺寸，等下一帧再写，避免在同一轮尺寸通知里重新触发观察器。
            placeFrame = requestAnimationFrame(() => {
                placeFrame = null;
                if (menu.isConnected && anchor.isConnected) { place(); return; }
                stop();
                if (typeof opts.onLost === 'function') opts.onLost();
            });
        });
        let stopped = false;
        const stop = () => {
            if (stopped) return;
            stopped = true;
            if (watcher) watcher.disconnect();
            if (placeFrame !== null) cancelAnimationFrame(placeFrame);
            window.removeEventListener('scroll', onMove, true);
            window.removeEventListener('resize', onMove);
            if (menu.isConnected && menu.matches(':popover-open')) menu.hidePopover();
            menu.removeAttribute('popover');
            saved.forEach(([name, value, priority]) => {
                if (value) menu.style.setProperty(name, value, priority);
                else menu.style.removeProperty(name);
            });
        };
        place();
        window.addEventListener('scroll', onMove, true);
        window.addEventListener('resize', onMove);
        if (watcher) { watcher.observe(anchor); watcher.observe(menu); }
        return stop;
    }

    // ── 下拉单选 ────────────────────────────────────────────
    // 选项多、名字长短不定的单选（麦克风、播放设备、语言）：一个显示当前值的框，点开是一列选项，当前那一项后面一颗星。
    // 两三档的单选用档位（createTrack），不用这个。
    // options：[{ value, label, labelKey }]；value：当前值；onChange(value)：用户选了另一项时调。
    // 返回 { element, getValue, setValue, setOptions, setDisabled }；程序改值、换选项都不触发 onChange。
    // 选项列表浮在页面上：挂在离它最近的带 data-nk-menu-host 的祖先里，没有就挂在 body 上。
    function createSelect(options) {
        const opts = options || {};
        let items = Array.isArray(opts.options) ? opts.options.slice() : [];
        let current = opts.value;
        let menu = null;

        const trigger = document.createElement('button');
        trigger.type = 'button';
        trigger.className = 'nk-select';
        addClasses(trigger, opts.className);
        trigger.setAttribute('aria-haspopup', 'listbox');
        trigger.setAttribute('aria-expanded', 'false');
        const ariaLabel = translate(opts.ariaLabelKey, opts.ariaLabel);
        if (ariaLabel) trigger.setAttribute('aria-label', ariaLabel);
        if (opts.ariaLabelKey) trigger.setAttribute('data-i18n-aria', opts.ariaLabelKey);
        const valueEl = document.createElement('span');
        valueEl.className = 'nk-select__value';
        const arrow = document.createElement('i');
        arrow.className = 'nk-select__arrow';
        arrow.setAttribute('aria-hidden', 'true');
        trigger.appendChild(valueEl);
        trigger.appendChild(arrow);
        // 当前值可能很长（设备名）：只占一行，鼠标移上去滚动着看全
        attachMarquee(valueEl, trigger);

        const textOf = (item) => translate(item.labelKey, item.label);
        const paint = () => {
            const item = items.find((candidate) => candidate.value === current);
            valueEl.textContent = item ? textOf(item) : translate(opts.placeholderKey, opts.placeholder);
        };

        const onOutside = (event) => {
            if (!menu) return;
            if (menu.contains(event.target) || trigger.contains(event.target)) return;
            close(false);
        };
        const onScroll = (event) => {
            // 列表自己在滚不算；外面的东西一滚，列表和框就对不上了，直接收起
            if (menu && event.target instanceof Node && menu.contains(event.target)) return;
            close(false);
        };
        const onResize = () => close(false);
        const onKey = (event) => {
            if (!menu) return;
            const list = Array.from(menu.querySelectorAll('.nk-select__option'));
            const at = list.indexOf(document.activeElement);
            let next = -1;
            if (event.key === 'ArrowDown') next = at < 0 ? 0 : Math.min(list.length - 1, at + 1);
            else if (event.key === 'ArrowUp') next = at < 0 ? list.length - 1 : Math.max(0, at - 1);
            else if (event.key === 'Home') next = 0;
            else if (event.key === 'End') next = list.length - 1;
            else if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(true); return; }
            else if (event.key === 'Tab') {
                // 从框接着往前或往后走：列表正在退场，焦点不能还留在里面
                try { trigger.focus({ preventScroll: true }); } catch (_) {}
                close(false);
                return;
            }
            else return;
            event.preventDefault();
            event.stopPropagation();
            if (list[next]) focusOption(list[next]);
        };

        function close(returnFocus) {
            if (!menu) return;
            const leaving = menu;
            menu = null;
            trigger.setAttribute('aria-expanded', 'false');
            document.removeEventListener('pointerdown', onOutside, true);
            document.removeEventListener('keydown', onKey, true);
            window.removeEventListener('scroll', onScroll, true);
            window.removeEventListener('resize', onResize);
            // 退场动画期间选项还在页面上：不再接受焦点和点击
            leaving.inert = true;
            playLeave(leaving, () => leaving.remove());
            if (returnFocus) { try { trigger.focus({ preventScroll: true }); } catch (_) {} }
        }

        // 列表开着时程序改了值：选中标记跟着挪，免得回车又选回旧值
        const markSelected = () => {
            if (!menu) return;
            Array.from(menu.querySelectorAll('.nk-select__option')).forEach((option, index) => {
                option.setAttribute('aria-selected', items[index] && items[index].value === current ? 'true' : 'false');
            });
        };

        const choose = (value) => {
            const changed = value !== current;
            current = value;
            paint();
            close(true);
            if (changed && typeof opts.onChange === 'function') opts.onChange(value);
        };

        // 列表能露出来的上沿和下沿。平时就是窗口；调用方把列表改成跟着内容走（position: absolute，声音克隆页）时，
        // 外面会滚、会裁切的那一层把它露得出来的地方收窄了，照那一层算，不然列表上半截伸到标题栏后面去
        const visibleBand = () => {
            let top = 0;
            let bottom = window.innerHeight;
            let position = getComputedStyle(menu).position;
            for (let node = menu.parentElement; node && node !== document.body && position !== 'fixed'; node = node.parentElement) {
                const style = getComputedStyle(node);
                // 绝对定位的东西只被「定了位的祖先」和它外面的那些裁切
                if (position === 'absolute' && style.position === 'static') continue;
                if (style.overflowY !== 'visible') {
                    const inner = node.getBoundingClientRect().top + node.clientTop;
                    top = Math.max(top, inner);
                    bottom = Math.min(bottom, inner + node.clientHeight);
                }
                position = style.position;
            }
            return { top, bottom };
        };

        // 把一个选项滚进列表里。只滚列表自己：用 scrollIntoView 会连外面的页面一起滚，外面一滚列表就收起（见 onScroll）
        const revealOption = (option) => {
            const top = option.offsetTop;
            const end = top + option.offsetHeight;
            if (top < menu.scrollTop) menu.scrollTop = top;
            else if (end > menu.scrollTop + menu.clientHeight) menu.scrollTop = end - menu.clientHeight;
        };
        const focusOption = (option) => {
            try { option.focus({ preventScroll: true }); } catch (_) {}
            revealOption(option);
        };

        // 列表默认开在框的下面、和框右边对齐；下面放不下而上面更宽裕就开在上面
        const place = () => {
            const rect = trigger.getBoundingClientRect();
            menu.style.minWidth = rect.width + 'px';
            const band = visibleBand();
            const below = band.bottom - rect.bottom - 12;
            const above = rect.top - band.top - 12;
            const wanted = Math.min(menu.scrollHeight + 2, 280);
            const up = below < Math.min(wanted, 150) && above > below;
            menu.style.maxHeight = Math.max(96, Math.min(280, up ? above : below)) + 'px';
            const width = menu.offsetWidth;
            const left = Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8));
            menu.style.left = left + 'px';
            menu.style.top = (up ? rect.top - menu.offsetHeight - 6 : rect.bottom + 6) + 'px';
            menu.setAttribute('data-nk-placement', up ? 'up' : 'down');
        };

        const open = () => {
            if (menu || trigger.disabled) return;
            menu = document.createElement('div');
            menu.className = 'nk nk-select__menu nk-surface-enter';
            menu.setAttribute('role', 'listbox');
            if (ariaLabel) menu.setAttribute('aria-label', ariaLabel);
            items.forEach((item) => {
                const option = document.createElement('button');
                option.type = 'button';
                option.className = 'nk-select__option';
                option.setAttribute('role', 'option');
                option.setAttribute('aria-selected', item.value === current ? 'true' : 'false');
                const text = document.createElement('span');
                text.className = 'nk-select__option-text';
                text.textContent = textOf(item);
                option.appendChild(text);
                const star = document.createElement('i');
                star.className = 'nk-star';
                star.setAttribute('aria-hidden', 'true');
                option.appendChild(star);
                // 选项名也可能很长：同样一行，移上去滚动
                attachMarquee(text, option);
                option.addEventListener('click', (event) => {
                    event.stopPropagation();
                    if (!menu || !menu.contains(option)) return;
                    choose(item.value);
                });
                menu.appendChild(option);
            });
            (trigger.closest('[data-nk-menu-host]') || document.body).appendChild(menu);
            place();
            trigger.setAttribute('aria-expanded', 'true');
            const selected = menu.querySelector('[aria-selected="true"]') || menu.firstElementChild;
            if (selected) focusOption(selected);
            document.addEventListener('pointerdown', onOutside, true);
            document.addEventListener('keydown', onKey, true);
            window.addEventListener('scroll', onScroll, true);
            window.addEventListener('resize', onResize);
        };

        trigger.addEventListener('click', (event) => {
            event.stopPropagation();
            if (menu) close(true); else open();
        });
        trigger.addEventListener('keydown', (event) => {
            if (event.key !== 'ArrowDown' || menu) return;
            event.preventDefault();
            open();
        });

        paint();
        if (opts.disabled) trigger.disabled = true;
        return {
            element: trigger,
            getValue() { return current; },
            setValue(value) { current = value; paint(); markSelected(); },
            setOptions(next) { items = Array.isArray(next) ? next.slice() : []; close(false); paint(); },
            setDisabled(disabled) { trigger.disabled = !!disabled; if (disabled) close(false); }
        };
    }

    // ── 滑块 ────────────────────────────────────────────────
    // 走过的那一段要上色，Chromium 没有现成的伪元素，只能把进度写进 --p。
    // 这里把写 --p 的事包起来：用户拖动时更新，程序给 .value 赋值时也更新，调用方不用管。
    const nativeValue = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');

    function updateSliderFill(input) {
        const min = Number(input.min) || 0;
        const max = input.max === '' ? 100 : Number(input.max);
        const value = Number(nativeValue.get.call(input));
        const percent = Math.max(0, Math.min(100, max > min ? ((value - min) / (max - min)) * 100 : 0));
        input.style.setProperty('--p', `${percent}%`);
        input.style.setProperty('--p-inv', fillInverse(percent));
    }

    // 点亮的渐变横跨整条槽，走过的一段只是露出它的前一截（美术稿如此）。走过的一段是按 --p 缩窄的一层，
    // 要让渐变的终点落在整条槽的右端，得知道「整条是这一段的几倍」：100 / p。样式里没法拿百分比除百分比，这里算好写进 --p-inv。
    function fillInverse(percent) {
        return String(percent > 0.5 ? Math.round((100 / percent) * 1000) / 1000 : 200);
    }

    function enhanceSlider(input) {
        if (!input || input._nekoSliderEnhanced) return input;
        input._nekoSliderEnhanced = true;
        input.classList.add('nk-slider');
        Object.defineProperty(input, 'value', {
            configurable: true,
            enumerable: true,
            get() { return nativeValue.get.call(input); },
            set(next) {
                nativeValue.set.call(input, next);
                updateSliderFill(input);
            }
        });
        input.addEventListener('input', () => updateSliderFill(input));
        input.addEventListener('change', () => updateSliderFill(input));
        updateSliderFill(input);
        return input;
    }

    function createSlider(options) {
        const opts = options || {};
        const input = document.createElement('input');
        input.type = 'range';
        addClasses(input, opts.className);
        if (opts.id) input.id = opts.id;
        if (opts.min !== undefined) input.min = String(opts.min);
        if (opts.max !== undefined) input.max = String(opts.max);
        if (opts.step !== undefined) input.step = String(opts.step);
        const label = translate(opts.ariaLabelKey, opts.ariaLabel);
        if (label) input.setAttribute('aria-label', label);
        if (opts.ariaLabelKey) input.setAttribute('data-i18n-aria', opts.ariaLabelKey);
        if (opts.disabled) input.disabled = true;
        enhanceSlider(input);
        if (opts.value !== undefined) input.value = String(opts.value);
        input.addEventListener('input', () => {
            if (typeof opts.onInput === 'function') opts.onInput(Number(input.value), input);
        });
        input.addEventListener('change', () => {
            if (typeof opts.onChange === 'function') opts.onChange(Number(input.value), input);
        });
        return {
            element: input,
            input,
            setValue(value) { input.value = String(value); },
            // min / max 改了以后重算一次进度
            refresh() { updateSliderFill(input); },
            setDisabled(disabled) { input.disabled = !!disabled; },
            // 'boost'：数值进了增强区，走过的一段变暖色；传空值恢复
            setTone(tone) {
                if (tone) input.dataset.tone = tone;
                else delete input.dataset.tone;
            }
        };
    }

    // ── 音量 ────────────────────────────────────────────────
    // 一个静音按钮 + 一条滑块 + 一个数值，三样是同一个状态的三个面。返回三个元素，摆在哪由调用方定
    // （快捷面板里按钮在行首，设置窗口里三样挨着，语音面板里按钮和数值在上、滑块在下）。
    // 静音有两种来法：点按钮（音量数值留着），或者把滑块拖到 0。两种在界面上是同一个样子：
    // 喇叭带斜杠、滑块走过的一段变灰、数值写「静音」。静音时拖滑块就取消静音；
    // 音量是 0 时点按钮，回到上一次听得见的大小。
    // source 是调用方给的读写口（界面不管它背后是哪条音量）：
    //   max                 最大值（100、200）
    //   base, knee          可选。base 是标准音量，超过它是增强区（变暖色）；knee 是 base 在轨道上的位置（0–1）
    //   get()               现在的音量
    //   preview(volume)     拖动途中：只让声音跟着变
    //   commit(volume)      松手：保存
    //   isMuted() / setMuted(bool)
    //   subscribe(listener) 可选。别处改了音量时通知，返回取消订阅的函数。
    //                       别处还在拖动途中（没松手）时给 listener 传 false
    const VOLUME_TRACK_MAX = 1000;
    const VOLUME_SNAP_RADIUS = 2;
    // 取消静音时回到的音量至少这么大（占标准音量的比例）：不然从 1% 一格格按到 0 的，取消静音还是听不见
    const VOLUME_RESTORE_FLOOR = 0.1;
    // 音量控件建好以后多久还没放进页面，就当它已经被丢掉（收到通知时退订）
    const VOLUME_DETACH_GRACE_MS = 1000;

    // 最近一次操作是按在哪个元素上的鼠标（触摸），还是键盘。滑块靠它分清「拖出来的」和「键盘一格格按出来的」。
    // 在 window 的捕获阶段听：有的面板会在半路把指针事件拦掉，滑块自己听不到 pointerdown
    const lastGesture = { pointerTarget: null };
    window.addEventListener('pointerdown', (event) => { lastGesture.pointerTarget = event.target; }, true);
    window.addEventListener('keydown', () => { lastGesture.pointerTarget = null; }, true);

    function createVolume(options) {
        const opts = options || {};
        const source = opts.source || {};
        const max = Number(source.max) > 0 ? Number(source.max) : 100;
        const base = Number(source.base) > 0 && Number(source.base) < max ? Number(source.base) : max;
        const boostable = base < max;
        const knee = boostable && Number(source.knee) > 0 && Number(source.knee) < 1 ? Number(source.knee) : (boostable ? 0.75 : 1);
        const toTrack = (volume) => {
            const position = volume <= base ? (volume / base) * knee : knee + ((volume - base) / (max - base)) * (1 - knee);
            return Math.round(Math.max(0, Math.min(1, position)) * VOLUME_TRACK_MAX);
        };
        const toVolume = (track) => {
            const position = track / VOLUME_TRACK_MAX;
            return Math.round(position <= knee ? (position / knee) * base : base + ((position - knee) / (1 - knee)) * (max - base));
        };
        const read = () => {
            const volume = Number(typeof source.get === 'function' ? source.get() : base);
            return Number.isFinite(volume) ? Math.max(0, Math.min(max, volume)) : base;
        };
        const flagged = () => typeof source.isMuted === 'function' && source.isMuted() === true;

        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'nk-mutebtn';
        const control = createSlider({
            min: 0, max: VOLUME_TRACK_MAX, step: 1,
            id: opts.id, className: opts.className,
            ariaLabelKey: opts.ariaLabelKey, ariaLabel: opts.ariaLabel
        });
        const slider = control.input;
        const value = document.createElement('span');
        value.className = 'nk-volume__value';
        if (opts.valueId) value.id = opts.valueId;

        // 上一次停下来时听得见的音量：音量是 0 时点按钮回到它。只在停下来时记（松手、别处改了），
        // 拖动途中经过的值不算，不然一路拖到 0 的，记下来的是快到 0 时的那个 1%
        let lastAudible = 0;
        let paintedSilent = null;
        const paint = (volume) => {
            const silent = flagged() || volume <= 0;
            const tone = silent ? 'muted' : (volume > base ? 'boost' : '');
            control.setTone(tone);
            if (tone) value.dataset.tone = tone;
            else delete value.dataset.tone;
            value.textContent = silent ? translate('avatarMenu.volume.muted', '静音') : `${volume}%`;
            // 有的地方不放数值（快捷面板）：鼠标移到滑块上也能看到
            slider.title = value.textContent;
            if (silent === paintedSilent) return;
            paintedSilent = silent;
            // 按钮上写的是「点了会怎样」：没静音时是「静音」，静音时是「取消静音」
            const labelKey = silent ? 'avatarMenu.volume.unmute' : 'avatarMenu.volume.mute';
            const label = translate(labelKey, silent ? '取消静音' : '静音');
            button.replaceChildren(icon(silent ? 'volume-off' : 'volume'));
            button.setAttribute('aria-pressed', silent ? 'true' : 'false');
            button.setAttribute('aria-label', label);
            button.setAttribute('data-i18n-aria', labelKey);
            button.title = label;
            button.setAttribute('data-i18n-title', labelKey);
        };

        // 自己正在改的时候，别处发来的通知不理（那是自己引起的）：不然拖动途中滑钮会被取整后的位置拽回去
        let busy = false;
        const sync = (settled) => {
            if (busy) return;
            const volume = read();
            if (volume > 0 && settled !== false) lastAudible = volume;
            control.setValue(toTrack(volume));
            paint(volume);
        };
        const change = (work) => {
            busy = true;
            try { work(); } finally { busy = false; }
        };

        const currentVolume = () => {
            let volume = toVolume(Number(slider.value));
            // 用鼠标拖到标准音量附近时吸过去，方便回到 100%；键盘一格一格走的不吸（不然走不出去）
            if (boostable && lastGesture.pointerTarget === slider && Math.abs(volume - base) <= VOLUME_SNAP_RADIUS) {
                volume = base;
                control.setValue(toTrack(base));
            }
            return volume;
        };
        slider.addEventListener('input', () => {
            const volume = currentVolume();
            change(() => {
                if (volume > 0 && flagged() && typeof source.setMuted === 'function') source.setMuted(false);
                if (typeof source.preview === 'function') source.preview(volume);
            });
            paint(volume);
        });
        slider.addEventListener('change', () => {
            const volume = currentVolume();
            if (volume > 0) lastAudible = volume;
            change(() => {
                if (typeof source.commit === 'function') source.commit(volume);
            });
            paint(volume);
        });
        // 滑块常常放在一整行可点的容器里：点它不算点那一行
        [slider, button].forEach((node) => node.addEventListener('click', (event) => event.stopPropagation()));
        button.addEventListener('click', () => {
            const volume = read();
            change(() => {
                if (flagged() || volume <= 0) {
                    if (flagged() && typeof source.setMuted === 'function') source.setMuted(false);
                    if (volume <= 0 && typeof source.commit === 'function') {
                        source.commit(lastAudible > 0 ? Math.max(lastAudible, Math.round(base * VOLUME_RESTORE_FLOOR)) : base);
                    }
                } else if (typeof source.setMuted === 'function') {
                    source.setMuted(true);
                }
            });
            sync();
        });

        // 面板被摘掉以后（语音面板每次打开都重建）不再跟着重画，把订阅退掉。
        // 「放进过页面」单独记（建好后下一拍就看一次），不靠收到音量变化才记：
        // 不然面板开了又关、期间没动过音量，订阅就永远退不掉。
        // 刚建好还没放进页面的那一小段不算摘掉；过了宽限还不在页面上也退。
        let stop = null;
        let disposed = false;
        let mounted = false;
        const createdAt = Date.now();
        const dispose = () => {
            if (disposed) return;
            disposed = true;
            if (typeof stop === 'function') stop();
        };
        if (typeof source.subscribe === 'function') {
            stop = source.subscribe((settled) => {
                if (disposed) return;
                if (slider.isConnected) mounted = true;
                else if (mounted || Date.now() - createdAt > VOLUME_DETACH_GRACE_MS) {
                    dispose();
                    return;
                }
                sync(settled);
            });
            if (disposed && typeof stop === 'function') stop();
            setTimeout(() => { if (slider.isConnected) mounted = true; }, 0);
        }

        sync();
        return {
            button,
            slider,
            value,
            sync: () => sync(),
            // 面板拆掉时可以直接调它退订；不调也会在下一次音量变化时自己退
            dispose,
            // 标准音量在轨道上的位置（0–1）：有增强区的滑块可以在这里画一条刻度
            anchor: boostable ? knee : null
        };
    }

    // ── 按钮 ────────────────────────────────────────────────
    // variant：primary（一屏只放一个）/ secondary（默认）/ ghost / danger
    // size：sm / md（默认）/ lg；block：占满一行
    function createButton(options) {
        const opts = options || {};
        const button = document.createElement('button');
        button.type = 'button';
        button.className = `nk-btn nk-btn--${opts.variant || 'secondary'}`;
        if (opts.size && opts.size !== 'md') button.classList.add(`nk-btn--${opts.size}`);
        if (opts.block) button.classList.add('nk-btn--block');
        addClasses(button, opts.className);
        if (opts.id) button.id = opts.id;
        if (opts.icon) button.appendChild(icon(opts.icon));
        const text = document.createElement('span');
        text.textContent = translate(opts.labelKey, opts.label);
        if (opts.labelKey) text.setAttribute('data-i18n', opts.labelKey);
        button.appendChild(text);
        if (opts.disabled) button.disabled = true;
        if (typeof opts.onClick === 'function') button.addEventListener('click', opts.onClick);
        return button;
    }

    // ── 档位（星轨）────────────────────────────────────────
    // 几档里选一档，档位有大小顺序时用。options：[{ value, label, labelKey }]，从小到大排。
    // 选中的那一档是一颗星；值不在这几档里时没有星，线上按比例的位置出一个小圆环（只对数值有效）。
    // 鼠标、触摸：点某一档，或者按住拖，星跟着吸到最近的一档，松手才报一次 onChange。
    // 键盘：Tab 进到选中的那一档，左右方向键换档。
    // ordered: false：几个选项没有大小顺序（日间 / 夜间），线上不画「走过的一段」。
    function trackPosition(values, value) {
        const exact = values.indexOf(value);
        if (exact !== -1) return exact;
        const number = Number(value);
        if (value === null || value === '' || !Number.isFinite(number)) return -1;
        for (let index = 0; index < values.length - 1; index += 1) {
            const from = values[index];
            const to = values[index + 1];
            if (typeof from !== 'number' || typeof to !== 'number') continue;
            if ((number - from) * (number - to) < 0) return index + (number - from) / (to - from);
        }
        return -1;
    }

    function createTrack(options) {
        const opts = options || {};
        const list = Array.isArray(opts.options) ? opts.options : [];
        const values = list.map((option) => option.value);
        const root = document.createElement('span');
        root.className = 'nk-track';
        const ordered = opts.ordered !== false;
        if (!ordered) root.classList.add('nk-track--loose');
        addClasses(root, opts.className);
        root.setAttribute('role', 'radiogroup');
        const label = translate(opts.ariaLabelKey, opts.ariaLabel);
        if (label) root.setAttribute('aria-label', label);
        if (opts.ariaLabelKey) root.setAttribute('data-i18n-aria', opts.ariaLabelKey);
        root.style.setProperty('--nk-track-n', String(Math.max(2, list.length)));

        let current = opts.value;
        const custom = document.createElement('i');
        custom.className = 'nk-track__custom';
        custom.setAttribute('aria-hidden', 'true');
        custom.hidden = true;

        const render = () => {
            const position = trackPosition(values, current);
            const selected = Number.isInteger(position) ? position : -1;
            root.style.setProperty('--nk-track-at', String(Math.max(0, position)));
            custom.hidden = position < 0 || selected !== -1;
            stops.forEach((button, index) => {
                button.setAttribute('aria-checked', index === selected ? 'true' : 'false');
                button.setAttribute('data-passed', ordered && position >= 0 && index < position ? 'true' : 'false');
                // 只有一档能用 Tab 进到：选中的那一档；都没选中时是第一档
                button.tabIndex = index === (selected === -1 ? 0 : selected) ? 0 : -1;
            });
        };
        const choose = (index, focus) => {
            if (index < 0 || index >= list.length) return;
            const changed = values[index] !== current;
            current = values[index];
            render();
            if (focus) stops[index].focus();
            if (changed) flash(stops[index]);
            if (typeof opts.onChange === 'function') opts.onChange(current, root);
        };
        const stops = list.map((option, index) => {
            const button = document.createElement('button');
            button.type = 'button';
            button.setAttribute('role', 'radio');
            const text = document.createElement('span');
            text.textContent = translate(option.labelKey, option.label);
            if (option.labelKey) text.setAttribute('data-i18n', option.labelKey);
            button.appendChild(text);
            // 键盘（回车、空格）和读屏走这里；鼠标、触摸已经在下面的拖动里处理过了
            button.addEventListener('click', (event) => {
                event.stopPropagation();
                if (handledByPointer) return;
                choose(index, false);
            });
            button.addEventListener('keydown', (event) => {
                const step = event.key === 'ArrowRight' || event.key === 'ArrowDown' ? 1
                    : event.key === 'ArrowLeft' || event.key === 'ArrowUp' ? -1 : 0;
                if (!step) return;
                event.preventDefault();
                event.stopPropagation();
                choose(Math.max(0, Math.min(list.length - 1, index + step)), true);
            });
            root.appendChild(button);
            return button;
        });
        root.appendChild(custom);

        // 按住拖：每一档一样宽，按横坐标算出最近的是哪一档。拖的过程中只改样子，松手时值变了才报一次
        let drag = null;
        let handledByPointer = false;
        const indexAt = (clientX) => {
            const rect = root.getBoundingClientRect();
            if (!rect.width) return 0;
            return Math.max(0, Math.min(list.length - 1, Math.floor(((clientX - rect.left) / rect.width) * list.length)));
        };
        const preview = (index) => {
            if (values[index] === current) return;
            current = values[index];
            render();
        };
        root.addEventListener('pointerdown', (event) => {
            if (event.pointerType === 'mouse' && event.button !== 0) return;
            // 第二根手指接管时沿用拖动前的值：取消要回到的是存着的值，不是上一根手指的预览
            drag = { id: event.pointerId, from: drag ? drag.from : current };
            try { root.setPointerCapture(event.pointerId); } catch (_) {}
            root.setAttribute('data-dragging', 'true');
            preview(indexAt(event.clientX));
        });
        root.addEventListener('pointermove', (event) => {
            if (!drag || event.pointerId !== drag.id) return;
            preview(indexAt(event.clientX));
        });
        const endDrag = (event, commit) => {
            if (!drag || event.pointerId !== drag.id) return;
            const from = drag.from;
            drag = null;
            root.removeAttribute('data-dragging');
            try { root.releasePointerCapture(event.pointerId); } catch (_) {}
            if (!commit) {
                current = from;
                render();
                return;
            }
            // 这一下已经由拖动处理了：紧跟着的 click 不再处理一遍
            handledByPointer = true;
            setTimeout(() => { handledByPointer = false; }, 0);
            if (current !== from) {
                const at = values.indexOf(current);
                if (at !== -1) flash(stops[at]);
                if (typeof opts.onChange === 'function') opts.onChange(current, root);
            }
        };
        root.addEventListener('pointerup', (event) => endDrag(event, true));
        root.addEventListener('pointercancel', (event) => endDrag(event, false));

        render();
        return {
            element: root,
            // 程序改值：不触发 onChange（那是给用户操作用的）
            // 拖动途中存着的值变了：取消时回到新值
            setValue(value) { current = value; if (drag) drag.from = value; render(); },
            getValue() { return current; },
            // 当前值是不是正好落在某一档上
            isPreset() { return values.indexOf(current) !== -1; }
        };
    }

    // ── 猫耳 ────────────────────────────────────────────────
    // 面板、窗口顶边上的一对小耳朵，只是装饰。放进面板里（面板要 position: relative，而且自己不能裁切内容）。
    function createEars(options) {
        const svgNS = 'http://www.w3.org/2000/svg';
        const svg = document.createElementNS(svgNS, 'svg');
        svg.setAttribute('class', 'nk-ears');
        if (options && options.className) addClasses(svg, options.className);
        svg.setAttribute('viewBox', '0 0 60 18');
        svg.setAttribute('aria-hidden', 'true');
        [
            ['nk-ears__ear', 'M3 18 L11 4.4 Q12.6 1.8 14.3 4.4 L24 18'],
            ['nk-ears__ear', 'M36 18 L45.7 4.4 Q47.4 1.8 49 4.4 L57 18'],
            ['nk-ears__inner', 'M9.4 15.6 L12.6 9.4 L17 15.6Z'],
            ['nk-ears__inner', 'M43 15.6 L47.4 9.4 L50.6 15.6Z']
        ].forEach(([className, d]) => {
            const path = document.createElementNS(svgNS, 'path');
            path.setAttribute('class', className);
            path.setAttribute('d', d);
            svg.appendChild(path);
        });
        return svg;
    }

    // ── 没滚到底的提示 ──────────────────────────────────────
    // 往可滚动的元素里放一个不占高度、粘在底边的小东西（渐隐加一个往下指的三角，三角可以点，点一下往下翻大半屏）。
    // 下面还有内容时在元素上写 data-nk-scroll-more="true"，样式据此显示；滚到底或内容不够长时消失。
    // 内容之后再增减也没关系：它会自己回到最后一个，并重新判断。可以重复调用。
    // 藏起来的不到这么多像素就不提示：差一点点时，渐隐盖住的比它提醒的还多。
    const SCROLL_HINT_MIN_HIDDEN = 12;
    function attachScrollHint(scroller) {
        if (!scroller) return null;
        let hint = scroller._nekoScrollHint;
        if (!hint) {
            hint = document.createElement('div');
            hint.className = 'nk-scrollhint';
            hint.setAttribute('aria-hidden', 'true');
            const fade = document.createElement('span');
            fade.className = 'nk-scrollhint__fade';
            const more = document.createElement('span');
            more.className = 'nk-scrollhint__more';
            more.appendChild(Object.assign(document.createElement('i'), { className: 'nk-scrollhint__arrow' }));
            more.addEventListener('click', (event) => {
                // 只是翻页：别让外面的面板把这一下当成点了它的某一行
                event.preventDefault();
                event.stopPropagation();
                scroller.scrollBy({
                    top: Math.max(48, Math.round(scroller.clientHeight * 0.8)),
                    behavior: prefersReducedMotion() ? 'auto' : 'smooth'
                });
            });
            fade.appendChild(more);
            hint.appendChild(fade);
            scroller._nekoScrollHint = hint;

            const update = () => {
                const remaining = scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop;
                const more = remaining >= SCROLL_HINT_MIN_HIDDEN ? 'true' : 'false';
                // 面板刚打开（容器刚从「没显示」变成「排好了」）的这一次：提示直接到位，不走自己的渐变。
                // 它是面板里的东西，面板自己在淡入，它跟着一起出现；要是另外再渐变一次，面板都显示完了它才冒出来。
                // 之后滚动、内容增减引起的出现和消失照常渐变。
                const showing = scroller.clientHeight > 0;
                const justShown = showing && !scroller._nekoScrollHintShowing;
                scroller._nekoScrollHintShowing = showing;
                if (scroller.dataset.nkScrollMore === more) return;
                if (justShown) hint.dataset.nkInstant = 'true';
                scroller.dataset.nkScrollMore = more;
                if (justShown) {
                    // 先让浏览器按「不渐变」算一次样式，再把标记拿掉：这样这一次没有过渡，以后的变化仍然有
                    void fade.offsetWidth;
                    delete hint.dataset.nkInstant;
                }
            };
            scroller._nekoScrollHintUpdate = update;
            scroller.addEventListener('scroll', update, { passive: true });

            // 下内边距可能随窗口宽度变（响应式），所以跟尺寸变化一起重量
            const layout = () => {
                const style = getComputedStyle(scroller);
                const padding = parseFloat(style.paddingBottom) || 0;
                const offset = padding > 0 ? `-${padding}px` : '';
                // 弹性布局的行间距会算到提示头上（它是最后一个子元素），等于凭空多出一截能滚的空白：用负的上外边距抵掉
                const gap = /flex/.test(style.display) && /column/.test(style.flexDirection) ? (parseFloat(style.rowGap) || 0) : 0;
                const margin = gap > 0 ? `-${gap}px` : '';
                if (hint.style.marginTop !== margin) hint.style.marginTop = margin;
                if (hint.style.getPropertyValue('--nk-scrollhint-offset') !== offset) {
                    if (offset) hint.style.setProperty('--nk-scrollhint-offset', offset);
                    else hint.style.removeProperty('--nk-scrollhint-offset');
                }
                update();
            };
            scroller._nekoScrollHintLayout = layout;
            const resizeObserver = typeof ResizeObserver === 'function' ? new ResizeObserver(layout) : null;
            const watchSizes = () => {
                if (!resizeObserver) return;
                resizeObserver.disconnect();
                resizeObserver.observe(scroller);
                Array.prototype.forEach.call(scroller.children, (child) => {
                    if (child !== hint) resizeObserver.observe(child);
                });
            };
            if (typeof MutationObserver === 'function') {
                new MutationObserver(() => {
                    // 内容是后来才加进来的：把提示挪回最后，重新盯住各个子元素的尺寸
                    if (scroller.lastElementChild !== hint) scroller.appendChild(hint);
                    watchSizes();
                    update();
                }).observe(scroller, { childList: true });
            }
            scroller._nekoScrollHintWatch = watchSizes;
        }
        if (scroller.lastElementChild !== hint) scroller.appendChild(hint);
        scroller._nekoScrollHintWatch();
        scroller._nekoScrollHintLayout();
        if (typeof requestAnimationFrame === 'function') requestAnimationFrame(scroller._nekoScrollHintLayout);
        return hint;
    }

    // ── 浮动滚动条 ──────────────────────────────────────────
    // 自带的滚动条要占版面的宽度：长短不一的内容来回切换时它一会儿有一会儿没有，整个版面跟着横跳半个到一个滚动条宽。
    // 所以标了 data-nk-scrollbar="float" 的范围里（它自己和里面所有的元素），自带的滚动条全部藏掉（neko-ui.css「浮动滚动条」一节），
    // 换成这里画的一条细圆头：浮在可滚动元素的右边（横着滚的在底边），不占宽度，版面就不会跳；颜色跟着主题走。
    // 加载了样式库的页面自动生效：这个文件一跑就在 <html> 上标 data-nk-scrollbar="float"，页面什么都不用写。
    // 整页不想要的（聊天窗自己画了滑块，桌面端的紧凑聊天窗又只认它上报的点击范围），在模板的 <html> 上先写 data-nk-scrollbar="native"。
    // 不用每个容器各接一遍：整页只有一条竖的、一条横的，在文档上听指针和滚动，
    // 鼠标在哪个可滚动元素里、哪个正在被用户滚、正在拖哪一个，就画在哪一个的边上。
    // 鼠标在里面时很淡；用户滚的时候深一点（程序自己滚的不算，字幕自动往下走不该一闪一闪）；
    // 移到滑块上、拖着的时候换成「鼠标移上去」的那个颜色（--nk-hover-ink）、稍微宽一点；内容放得下就不显示。
    // 只换样子不接管滚动：滚轮、键盘、触摸板、读屏照常由浏览器处理；滑块能拖，在滑块上滚滚轮照样滚它下面那一块。
    // 范围里想留着自带滚动条的（自己画了滚动条的编辑器之类）标 data-nk-scrollbar="native"。原生下拉 <select> 不处理。
    // 页面自己写了 scrollbar-width: none 的滚动区，就是作者不要滚动条：浮动滑块也不画（floatbarHiddenByAuthor）。
    const FLOATBAR = {
        minThumb: 32,     // 滑块最短
        edge: 3,          // 两头离开容器边缘
        strip: 14,        // 滚动条那一溜的宽度（滑块本身 6px，悬停 8px，靠外边）
        grip: 14,         // 能拖大小的多行输入框：右下角让出拖柄
        idleMs: 900,      // 停止滚动多久以后回到「很淡」
        intentMs: 1200,   // 用户刚滚过滚轮、按过键、碰过屏幕的这段时间里发生的滚动，才算「用户在滚」
        pollMs: 500,      // 显示着、或者指针停在范围里的时候，隔这么久重新看一次（兜底：指针没动而底下的内容变长了、祖先挪了位置）
        settleFrames: 4,  // 连续这么多帧位置不变就不再逐帧量
        maxFrames: 180    // 一次最多逐帧量这么多帧（祖先在播很长的动画时）
    };
    // 范围里也不画的：原生下拉；Element Plus 的 el-scrollbar 自己画了一条
    const FLOATBAR_SKIP = 'select, .el-scrollbar__wrap';
    const FLOATBAR_AXES = ['y', 'x'];
    const floatbars = { y: null, x: null, pointer: null, pointerAt: null, intentAt: -Infinity, pointerRaf: 0, frame: 0, still: 0, frames: 0, sig: '', poll: 0, watched: [], ro: null, mo: null, last: new WeakMap() };

    function floatbarViewport() {
        return document.scrollingElement || document.documentElement;
    }

    function floatbarServes(el) {
        if (!el || el.nodeType !== 1) return false;
        const mark = el.closest('[data-nk-scrollbar]');
        return !!mark && mark.getAttribute('data-nk-scrollbar') === 'float' && !el.matches(FLOATBAR_SKIP) && !floatbarHiddenByAuthor(el);
    }

    // 页面自己写了 scrollbar-width: none 的滚动区（横着滚的页签条、靠渐隐提示还有内容的列表）：作者本来就不要滚动条，
    // 浮动滑块也不画，不然悬停会冒出一条、还会挡住边上那一截的点击。
    // 样式库自己藏滚动条的那条规则也是 none，分不出来，所以读一遍页面上的样式表，把作者写的那些选择器记下来（样式表增减时重读）。
    // @import 进来的也读（首页的 index.css 就是 @import 了 base.css 这些）：它们晚到时规则数会变，下一次量就重读
    const floatbarAuthor = { key: '', selector: '' };
    function floatbarEachSheet(visit) {
        const seen = new Set();
        const go = (sheet) => {
            if (!sheet || seen.has(sheet)) return;
            seen.add(sheet);
            let rules = null;
            try { rules = sheet.cssRules; } catch (_) { visit(null); return; }   // 还在加载、跨源读不到的
            visit(rules);
            Array.prototype.forEach.call(rules, (rule) => { if (rule.styleSheet) go(rule.styleSheet); });
        };
        Array.prototype.forEach.call(document.styleSheets, go);
    }
    function floatbarAuthorSelector() {
        let key = '';
        floatbarEachSheet((rules) => { key += rules ? `:${rules.length}` : ':x'; });
        if (key === floatbarAuthor.key) return floatbarAuthor.selector;
        const found = [];
        const walk = (rules) => {
            Array.prototype.forEach.call(rules, (rule) => {
                if (!rule.selectorText) { if (rule.cssRules) walk(rule.cssRules); return; }   // @media、@supports、@layer 里面
                if (!rule.style || rule.style.getPropertyValue('scrollbar-width').trim() !== 'none') return;
                if (rule.selectorText.indexOf('data-nk-scrollbar') !== -1) return;   // 样式库自己藏的那条
                try { document.documentElement.matches(rule.selectorText); found.push(rule.selectorText); } catch (_) { /* 带伪元素、认不出的选择器 */ }
            });
        };
        floatbarEachSheet((rules) => { if (rules) walk(rules); });
        floatbarAuthor.key = key;
        floatbarAuthor.selector = found.join(', ');
        return floatbarAuthor.selector;
    }
    function floatbarHiddenByAuthor(el) {
        if (el.style && el.style.getPropertyValue('scrollbar-width').trim() === 'none') return true;
        const selector = floatbarAuthorSelector();
        return !!selector && el.matches(selector);
    }

    // el 在这个方向上能不能滚（axis：'y' 竖着、'x' 横着）
    function floatbarCanScroll(el, axis) {
        const y = axis === 'y';
        if ((y ? el.scrollHeight - el.clientHeight : el.scrollWidth - el.clientWidth) <= 1) return false;
        const html = document.documentElement;
        const style = getComputedStyle(el);
        let value = y ? style.overflowY : style.overflowX;
        if (el === floatbarViewport()) {
            // 整页：html 的 overflow 是 visible 时，浏览器用的是 body 的
            if (value === 'visible' && document.body) {
                const body = getComputedStyle(document.body);
                value = y ? body.overflowY : body.overflowX;
            }
            return value !== 'hidden' && value !== 'clip';
        }
        if (el === document.body) {
            // html 两个方向都是 visible 时，body 的 overflow 交给了视口，它自己不滚
            const root = getComputedStyle(html);
            if (root.overflowX === 'visible' && root.overflowY === 'visible') return false;
        }
        return value === 'auto' || value === 'scroll' || value === 'overlay';
    }

    // 只有指定的子元素在当前方向确实能滚时，才阻止悬停查找越过这组元素。实际滚动不受限制。
    function floatbarStopsHover(el, axis) {
        const selector = el.getAttribute('data-nk-scrollbar-boundary');
        if (!selector) return false;
        let candidates;
        try { candidates = el.querySelectorAll(selector); } catch (_) { return false; }
        return Array.prototype.some.call(candidates, (child) => floatbarCanScroll(child, axis));
    }

    // 从指针下面的元素往外找最近的能滚的。碰到 position: fixed 的一层就停：在浮层上面不显示它底下整页的滚动条
    // node 是指针底下的那个节点（调用处已排除空值），文字节点就从它所在的元素开始
    function floatbarTargetFrom(node, axis) {
        let el = node.nodeType === 1 ? node : node.parentElement;
        if (!el || !el.closest('[data-nk-scrollbar="float"]')) return null;
        for (; el; el = el.parentElement) {
            if (floatbarCanScroll(el, axis)) return floatbarServes(el) ? el : null;
            if (floatbarStopsHover(el, axis)) return null;
            if (el !== document.documentElement && el !== document.body && getComputedStyle(el).position === 'fixed') return null;
        }
        return null;
    }

    // 滚动条挂在哪：可滚动元素所在的那一层浮层（离它最近的 position: fixed 的祖先；<dialog>、popover 也是），没有就挂在 body 上。
    // 挂在同一层里，层叠顺序跟着那一层走：盖在它上面的浮层照样盖住滚动条；
    // 桌面壳的透明窗口按浮层判断「这里能点」（.neko-dialog-overlay、*-popup-* 之类），滚动条在浮层里面也就算在里面。
    // 浏览器顶层里的东西（showModal 打开的 <dialog>、打开着的 popover、全屏的元素）画在所有东西上面，挂在 body 上的滚动条会被它连同遮罩一起盖住：
    // 可滚动的元素自己就在顶层时（对话框本身会滚），滚动条挂进它里面
    const FLOATBAR_TOP_LAYER = [':modal', ':popover-open', ':fullscreen'];
    function floatbarInTopLayer(el) {
        return FLOATBAR_TOP_LAYER.some((selector) => {
            try { return el.matches(selector); } catch (_) { return false; }   // 不认这个选择器的旧内核
        });
    }

    function floatbarHost(target) {
        if (target === floatbarViewport() || target === document.body) return document.body;
        if (floatbarInTopLayer(target)) return target;
        for (let el = target.parentElement; el && el !== document.body && el !== document.documentElement; el = el.parentElement) {
            if (getComputedStyle(el).position === 'fixed') return el;
        }
        return document.body;
    }

    // 在那一层里压过可滚动元素自己：比它和它到那一层之间的祖先里最大的 z-index 再高一点
    function floatbarLayer(target, host) {
        let z = 0;
        for (let el = target; el && el !== host && el !== document.documentElement; el = el.parentElement) {
            const value = parseInt(getComputedStyle(el).zIndex, 10);
            if (!Number.isNaN(value) && value > z) z = value;
        }
        // 挂在 body 上的（整页、独立页的内容区）：粘在顶上的页头（--nk-z-dock）、页里浮起来的小菜单（--nk-z-popover）会盖住它那一溜，
        // 原来的自带滚动条在它们旁边、盖不到。所以至少放到 --nk-z-sheet 那一层，弹窗（--nk-z-dialog）、提示条照样在它上面
        if (host === document.body) {
            const sheet = parseInt(getComputedStyle(document.documentElement).getPropertyValue('--nk-z-sheet'), 10);
            z = Math.max(z, Number.isNaN(sheet) ? 300 : sheet);
        }
        return z + 1;
    }

    // 会裁切它的祖先（overflow 不是 visible 的）：滚动条只画在看得见的那一块里（嵌在别的滚动区里、被卷出去一半的时候）。
    // 只顺着包含块那条链找：position: fixed 的只被能当它包含块的祖先（带 transform、filter 之类）裁，
    // absolute 的跳过中间没定位的祖先；普通的祖先管不到它们，算进来会把滚动条整条裁没
    function floatbarHoldsFixed(style) {
        const set = (value) => !!value && value !== 'none';   // 单独写的 translate / rotate / scale 和 transform 一样算
        return set(style.transform) || set(style.translate) || set(style.rotate) || set(style.scale)
            || style.perspective !== 'none' || style.filter !== 'none'
            || (!!style.backdropFilter && style.backdropFilter !== 'none')
            || /paint|layout|strict|content/.test(style.contain || '')
            || /transform|perspective|filter/.test(style.willChange || '');
    }
    function floatbarClippers(target) {
        const list = [];
        const html = document.documentElement;
        if (target === floatbarViewport()) return list;
        // html 两个方向都是 visible 时，body 的 overflow 交给了视口，它自己不裁
        const rootStyle = getComputedStyle(html);
        const bodyPassesOn = rootStyle.overflowX === 'visible' && rootStyle.overflowY === 'visible';
        let position = getComputedStyle(target).position;
        let el = target;
        for (;;) {
            let next = el.parentElement;
            if (position === 'fixed') {
                while (next && next !== html && !floatbarHoldsFixed(getComputedStyle(next))) next = next.parentElement;
            } else if (position === 'absolute') {
                while (next && next !== html) {
                    const style = getComputedStyle(next);
                    if (style.position !== 'static' || floatbarHoldsFixed(style)) break;
                    next = next.parentElement;
                }
            }
            if (!next || next === html) break;
            const style = getComputedStyle(next);
            const clips = style.overflowX !== 'visible' || style.overflowY !== 'visible';
            if (clips && !(next === document.body && bodyPassesOn)) list.push(next);
            el = next;
            position = style.position;
        }
        return list;
    }

    // 能滚的那一块（边框里面）在视口上的位置
    function floatbarBox(el) {
        if (el === floatbarViewport()) return { left: 0, top: 0, right: el.clientWidth, bottom: el.clientHeight };
        const rect = el.getBoundingClientRect();
        const sx = el.offsetWidth ? rect.width / el.offsetWidth : 1;
        const sy = el.offsetHeight ? rect.height / el.offsetHeight : 1;
        return {
            left: rect.left + el.clientLeft * sx,
            top: rect.top + el.clientTop * sy,
            right: rect.left + (el.clientLeft + el.clientWidth) * sx,
            bottom: rect.top + (el.clientTop + el.clientHeight) * sy
        };
    }

    function floatbarOwns(node) {
        return !!(node && node.nodeType === 1 && node.closest('.nk-floatbar'));
    }

    function floatbarGet(axis) {
        if (floatbars[axis]) return floatbars[axis];
        const root = document.createElement('div');
        root.className = `nk-floatbar nk-floatbar--${axis}`;
        root.setAttribute('aria-hidden', 'true');
        const thumb = document.createElement('div');
        thumb.className = 'nk-floatbar__thumb';
        root.appendChild(thumb);
        const bar = { axis, root, thumb, hover: null, active: null, drag: null, target: null, geo: null, host: null, idle: 0, unmount: 0, shown: false, meta: null };
        // 在滑块上滚滚轮：滑块不在那一块里面，浏览器不会把这一下交给它，这里转过去（只在滑块上，别处的滚轮不经过这里）
        root.addEventListener('wheel', (event) => {
            if (!bar.shown || event.ctrlKey) return;
            const target = bar.target;
            event.preventDefault();
            const unit = event.deltaMode === 1 ? 20 : (event.deltaMode === 2 ? (axis === 'y' ? target.clientHeight : target.clientWidth) : 1);
            let dx = event.deltaX * unit;
            let dy = event.deltaY * unit;
            // 横着的那条上竖着滚，当成横着滚
            if (axis === 'x' && !dx) { dx = dy; dy = 0; }
            floatbarWheelChain(target, dx, dy);
        }, { passive: false });
        // 拖着的时候指针被滑块捕获；移动和松开在 window 的捕获阶段听（见 installFloatbars），这里只管捕获丢了的情况
        thumb.addEventListener('lostpointercapture', () => floatbarEndDrag(bar));
        floatbars[axis] = bar;
        return bar;
    }

    // 不在 pointerdown 上 preventDefault：那样浏览器就不再发按着键的 mousemove，
    // 桌面壳靠它认出「正在拖」，拖出面板时才不会半路把窗口切成鼠标穿透。不选中文字、不抢焦点由 mousedown 上的 preventDefault 管
    // 滑块上的滚轮：先给它下面那一块，那一块滚到头、用不完的往外传给下一个还能滚的祖先（程序滚动不会自己往外传）；
    // 写了 overscroll-behavior: contain / none 的到它为止，和浏览器自己的规矩一样
    function floatbarWheelChain(start, dx, dy) {
        const viewport = floatbarViewport();
        let el = start;
        while (el && (Math.abs(dx) > 0.5 || Math.abs(dy) > 0.5)) {
            const style = getComputedStyle(el);
            const top = el.scrollTop;
            const left = el.scrollLeft;
            const moveY = dy && floatbarCanScroll(el, 'y') ? dy : 0;
            const moveX = dx && floatbarCanScroll(el, 'x') ? dx : 0;
            if (moveX || moveY) el.scrollBy({ left: moveX, top: moveY, behavior: 'instant' });
            dy -= el.scrollTop - top;
            dx -= el.scrollLeft - left;
            if (/contain|none/.test(style.overscrollBehaviorY || '')) dy = 0;
            if (/contain|none/.test(style.overscrollBehaviorX || '')) dx = 0;
            if (el === viewport) break;
            // 固定定位的那一层往外就是整页
            el = style.position === 'fixed' ? viewport : (el.parentElement || viewport);
        }
    }

    function floatbarStartDrag(bar, event) {
        const target = bar.target;
        if (!target || !bar.geo || event.button !== 0) return;
        try { bar.thumb.setPointerCapture(event.pointerId); } catch (_) {}
        const y = bar.axis === 'y';
        const from = y ? target.scrollTop : target.scrollLeft;
        const ratio = bar.geo.span > 0 ? bar.geo.range / bar.geo.span : 0;
        bar.drag = target;
        bar.dragFrom = { pointer: y ? event.clientY : event.clientX, scroll: from, ratio, id: event.pointerId };
        floatbarKick();
    }

    function floatbarMoveDrag(bar, event) {
        const drag = bar.dragFrom;
        if (!bar.drag || !drag || event.pointerId !== drag.id) return;
        const y = bar.axis === 'y';
        const to = drag.scroll + ((y ? event.clientY : event.clientX) - drag.pointer) * drag.ratio;
        bar.drag.scrollTo(y ? { top: to, behavior: 'instant' } : { left: to, behavior: 'instant' });
    }

    function floatbarEndDrag(bar) {
        if (!bar.drag) return;
        bar.drag = null;
        bar.dragFrom = null;
        floatbarKick();
    }

    function floatbarTarget(bar) {
        // 指针从内容区直接移到滑块上时，hover 仍记着原来的内容。滚动结束后保持指针下的滑块。
        // 触屏轻点也可能留下 :hover，只有记录过非触屏指针的位置才采信它。
        const onThumb = bar.shown && floatbars.pointerAt && bar.thumb.matches(':hover');
        return bar.drag || bar.active || (onThumb ? bar.target : bar.hover);
    }

    // 量一条：返回要画的样子，不画就返回 null。只读不写（两条都量完再一起写，一帧只排一次版）
    function floatbarMeasure(bar, target) {
        if (!target || !target.isConnected || !floatbarCanScroll(target, bar.axis)) return null;
        // 挂在哪一层、压过谁、被谁裁，每次量都重算：祖先的定位、变换随时会变（面板进场、页面切换），
        // 只在换了目标时算一次的话，裁切和层叠会停在旧的样子上。祖先链很短、样式都是现成的，一帧算一次不费事
        const style = getComputedStyle(target);
        const host = floatbarHost(target);
        bar.meta = {
            host,
            z: floatbarLayer(target, host),
            clippers: floatbarClippers(target),
            grip: target.tagName === 'TEXTAREA' && style.resize !== 'none'
        };
        // 颜色取它所在的那块玻璃上的：导航栏、内容区的「字的第二档」不一样。每次都重读：在设置里换了日夜，滚动条跟着换
        const ink = style.getPropertyValue('--nk-ink-2').trim();
        const hot = (style.getPropertyValue('--nk-hover-ink') || style.getPropertyValue('--nk-primary')).trim();
        const y = bar.axis === 'y';
        const box = floatbarBox(target);
        const clip = { left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight };
        bar.meta.clippers.forEach((el) => {
            const b = floatbarBox(el);
            clip.left = Math.max(clip.left, b.left); clip.top = Math.max(clip.top, b.top);
            clip.right = Math.min(clip.right, b.right); clip.bottom = Math.min(clip.bottom, b.bottom);
        });
        clip.left = Math.max(clip.left, box.left); clip.top = Math.max(clip.top, box.top);
        clip.right = Math.min(clip.right, box.right); clip.bottom = Math.min(clip.bottom, box.bottom);
        if (clip.right - clip.left < 1 || clip.bottom - clip.top < 1) return null;
        const view = y ? target.clientHeight : target.clientWidth;
        const full = y ? target.scrollHeight : target.scrollWidth;
        const pos = y ? target.scrollTop : target.scrollLeft;
        return {
            target, box, clip, view, full, pos, ink, hot,
            start: (y ? box.top : box.left) + FLOATBAR.edge,
            end: (y ? box.bottom : box.right) - FLOATBAR.edge - (y && bar.meta.grip ? FLOATBAR.grip : 0),
            // 滚动条现在实际在哪（它挂的那一层要是有 transform，position: fixed 就以那一层为准，量出来补上）
            placed: bar.root.isConnected && bar.root.parentNode === bar.meta.host ? bar.root.getBoundingClientRect() : null
        };
    }

    function floatbarApply(bar, m) {
        const root = bar.root;
        if (!m) {
            bar.geo = null;
            bar.meta = null;
            bar.lastCss = null;
            if (bar.shown) {
                bar.shown = false;
                root.classList.remove('is-on', 'is-active', 'is-dragging');
                // 淡出播完再从那一层里摘下来，平时不留在别人的元素里
                clearTimeout(bar.unmount);
                bar.unmount = setTimeout(() => {
                    if (bar.shown) return;
                    bar.target = null;
                    root.remove();
                }, 800);
            }
            return '';
        }
        const y = bar.axis === 'y';
        const track = Math.round(m.end - m.start);
        if (track < FLOATBAR.minThumb + 8) return floatbarApply(bar, null);
        const size = Math.max(FLOATBAR.minThumb, Math.round(track * m.view / m.full));
        const span = track - size;
        const range = m.full - m.view;
        const offset = range > 0 ? Math.round(span * Math.min(1, Math.max(0, m.pos / range))) : 0;
        const targetChanged = bar.target !== m.target;
        bar.target = m.target;
        bar.geo = { span, range };
        const meta = bar.meta;
        clearTimeout(bar.unmount);
        if (root.parentNode !== meta.host) {
            meta.host.appendChild(root);
            m.placed = null;
            bar.lastCss = null;
        }
        root.style.zIndex = String(meta.z);
        if (m.ink) root.style.setProperty('--nk-floatbar-ink', m.ink); else root.style.removeProperty('--nk-floatbar-ink');
        if (m.hot) root.style.setProperty('--nk-floatbar-hot', m.hot); else root.style.removeProperty('--nk-floatbar-hot');
        // 它挂的那一层要是有 transform（圆钮栏一直带着 scale，面板进场时在挪），position: fixed 就以那一层为准、跟着缩放。
        // 所以先量出那一层的原点和缩放：上一帧写下的位置是 last，实际量到的是 placed；刚挂上去的先放到 0,0 量一次
        let placed = m.placed;
        let last = bar.lastCss;
        if (!placed || !last) {
            root.style.left = '0px';
            root.style.top = '0px';
            placed = root.getBoundingClientRect();
            last = { left: 0, top: 0 };
        }
        let scale = (y ? placed.width : placed.height) / FLOATBAR.strip;
        if (!(scale > 0.05)) scale = 1;
        const originX = placed.left - last.left * scale;
        const originY = placed.top - last.top * scale;
        // 下面先按屏幕上的像素算，写的时候换回那一层里的像素
        const thick = FLOATBAR.strip * scale;
        const left = y ? m.box.right - thick : m.start;
        const top = y ? m.start : m.box.bottom - thick;
        const css = (v) => Math.round(v / scale * 100) / 100;
        bar.lastCss = { left: css(left - originX), top: css(top - originY) };
        root.style.left = `${bar.lastCss.left}px`;
        root.style.top = `${bar.lastCss.top}px`;
        root.style[y ? 'height' : 'width'] = `${css(track)}px`;
        root.style[y ? 'width' : 'height'] = '';
        // 只画看得见的那一块
        const width = y ? thick : track;
        const height = y ? track : thick;
        const cut = [
            Math.max(0, m.clip.top - top), Math.max(0, left + width - m.clip.right),
            Math.max(0, top + height - m.clip.bottom), Math.max(0, m.clip.left - left)
        ].map(css);
        root.style.clipPath = cut.some((v) => v > 0.5) ? `inset(${cut.map((v) => `${v}px`).join(' ')})` : '';
        bar.thumb.style[y ? 'height' : 'width'] = `${css(size)}px`;
        bar.thumb.style[y ? 'width' : 'height'] = '';
        bar.thumb.style.transform = y ? `translateY(${css(offset)}px)` : `translateX(${css(offset)}px)`;
        // 内外两层交替滚动时，保持滑块的透明度，避免每次换目标都从透明开始。
        const active = bar.active === m.target;
        const continuingScroll = active && root.classList.contains('is-active');
        root.classList.toggle('is-active', active);
        root.classList.toggle('is-dragging', !!bar.drag);
        // 淡出期间记住原来的滚动区，指针移回来时从当前透明度接着淡入。
        if (!bar.shown) {
            bar.shown = true;
            root.classList.add('is-on');
        }
        if (targetChanged && !continuingScroll) {
            root.classList.add('is-entering');
            void getComputedStyle(root).opacity;
            root.classList.remove('is-entering');
        }
        return `${bar.lastCss.left},${bar.lastCss.top},${track},${size},${offset},${cut.join(',')}`;
    }

    function floatbarFrame() {
        floatbars.frame = 0;
        const bars = FLOATBAR_AXES.map((axis) => floatbars[axis]).filter(Boolean);
        const targets = bars.map(floatbarTarget);
        const measured = bars.map((bar, i) => floatbarMeasure(bar, targets[i]));
        // 同一块里两条都有：竖的那条在底下让开横的那一溜
        if (measured.length === 2 && measured[0] && measured[1] && measured[0].target === measured[1].target) {
            measured[0].end -= FLOATBAR.strip - FLOATBAR.edge;
            measured[1].end -= FLOATBAR.strip - FLOATBAR.edge;
        }
        const sig = bars.map((bar, i) => floatbarApply(bar, measured[i])).join('|');
        // 指针所在的那一块就算现在放得下也盯着：内容一变长，马上画出来
        floatbarWatch(targets);
        floatbarPolling();
        if (!bars.some((bar) => bar.shown)) return;
        floatbars.still = sig === floatbars.sig ? floatbars.still + 1 : 0;
        floatbars.sig = sig;
        floatbars.frames += 1;
        if (floatbars.still < FLOATBAR.settleFrames && floatbars.frames < FLOATBAR.maxFrames) {
            floatbars.frame = requestAnimationFrame(floatbarFrame);
        }
    }

    // 有动静就从下一帧起逐帧量，直到连续几帧不再变
    function floatbarKick() {
        floatbars.still = 0;
        floatbars.frames = 0;
        if (!floatbars.frame && typeof requestAnimationFrame === 'function') floatbars.frame = requestAnimationFrame(floatbarFrame);
    }

    // 显示着、或者指针停在范围里的时候慢慢地再看：指针没动的话浏览器不会再告诉我们它底下是谁
    function floatbarPolling() {
        const pointerIn = !!floatbars.pointerAt && !!document.querySelector('[data-nk-scrollbar="float"]');
        const needed = FLOATBAR_AXES.some((axis) => floatbars[axis] && floatbars[axis].shown) || pointerIn;
        if (needed && !floatbars.poll) {
            floatbars.poll = setInterval(() => {
                if (floatbars.pointerAt) floatbarResolvePointer(); else floatbarKick();
            }, FLOATBAR.pollMs);
        } else if (!needed && floatbars.poll) {
            clearInterval(floatbars.poll);
            floatbars.poll = 0;
        }
    }

    // 盯住正在画的那一块：它和它的直接子元素变大变小、子元素增减，都重量
    function floatbarWatch(targets) {
        const list = targets.filter((el, i) => el && targets.indexOf(el) === i);
        if (list.length === floatbars.watched.length && list.every((el, i) => el === floatbars.watched[i])) return;
        floatbars.watched = list;
        if (!floatbars.ro && typeof ResizeObserver === 'function') floatbars.ro = new ResizeObserver(floatbarKick);
        if (!floatbars.mo && typeof MutationObserver === 'function') {
            floatbars.mo = new MutationObserver(() => {
                if (floatbars.ro) floatbars.ro.disconnect();
                floatbars.watched.forEach(floatbarObserve);
                floatbarKick();
            });
        }
        if (floatbars.ro) floatbars.ro.disconnect();
        if (floatbars.mo) floatbars.mo.disconnect();
        list.forEach((el) => {
            floatbarObserve(el);
            if (floatbars.mo) floatbars.mo.observe(el === floatbarViewport() ? document.body : el, { childList: true });
        });
    }

    function floatbarObserve(el) {
        if (!floatbars.ro) return;
        const box = el === floatbarViewport() ? document.body : el;
        if (!box) return;
        floatbars.ro.observe(box);
        Array.prototype.forEach.call(box.children, (child) => { if (!child.classList.contains('nk-floatbar')) floatbars.ro.observe(child); });
    }

    function floatbarResolvePointer() {
        floatbars.pointerRaf = 0;
        let node = floatbars.pointer && floatbars.pointer.isConnected ? floatbars.pointer : null;
        if (!node && floatbars.pointerAt) {
            // 指针底下原来那个元素被换掉了：按指针最后的位置重新找
            node = document.elementFromPoint(floatbars.pointerAt.x, floatbars.pointerAt.y);
            if (floatbarOwns(node)) return floatbarKick();
            floatbars.pointer = node;
        }
        FLOATBAR_AXES.forEach((axis) => {
            const target = node ? floatbarTargetFrom(node, axis) : null;
            if (target || floatbars[axis]) floatbarGet(axis).hover = target;
        });
        floatbarKick();
    }

    function floatbarOnScroll(event) {
        let el = event.target;
        if (el === document || el === window) el = floatbarViewport();
        if (!el || el.nodeType !== 1 || !floatbarServes(el)) return;
        const before = floatbars.last.get(el) || { x: 0, y: 0 };
        const now = { x: el.scrollLeft, y: el.scrollTop };
        floatbars.last.set(el, now);
        // 程序自己滚的（字幕往下走、切分区时回到顶上、滚到选中项）只挪位置，不把滑块点深
        const byUser = Date.now() - floatbars.intentAt < FLOATBAR.intentMs
            || FLOATBAR_AXES.some((axis) => floatbars[axis] && floatbars[axis].drag === el);
        let moved = FLOATBAR_AXES.filter((axis) => before[axis] !== now[axis]);
        if (!moved.length) moved = FLOATBAR_AXES.filter((axis) => floatbarCanScroll(el, axis));
        if (!byUser) moved = [];
        moved.forEach((axis) => {
            const bar = floatbarGet(axis);
            bar.active = el;
            clearTimeout(bar.idle);
            bar.idle = setTimeout(() => {
                if (bar.active === el) bar.active = null;
                floatbarKick();
            }, FLOATBAR.idleMs);
        });
        floatbarKick();
    }

    function installFloatbars() {
        if (typeof document === 'undefined' || typeof document.addEventListener !== 'function' || typeof window.addEventListener !== 'function') return;
        // 加载了样式库就整页生效；模板里先写了 data-nk-scrollbar 的（比如聊天窗写的 native）照它的
        const html = document.documentElement;
        if (html && !html.hasAttribute('data-nk-scrollbar')) html.setAttribute('data-nk-scrollbar', 'float');
        const listen = { capture: true, passive: true };
        document.addEventListener('scroll', floatbarOnScroll, listen);
        // 记下用户刚刚有没有在滚：滚轮、手指划、按滚动用的键。点按钮不算：点导航切分区时内容区会被程序滚回顶上，那一下不该点深
        const intent = () => { floatbars.intentAt = Date.now(); };
        ['wheel', 'touchmove'].forEach((type) => window.addEventListener(type, intent, listen));
        const SCROLL_KEYS = ['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'PageUp', 'PageDown', 'Home', 'End', ' '];
        window.addEventListener('keydown', (event) => {
            const target = event.target;
            const typing = target && target.nodeType === 1 && (target.isContentEditable || target.matches('input, textarea, select, button, [role="button"]'));
            if (SCROLL_KEYS.indexOf(event.key) !== -1 && !typing) intent();
        }, listen);
        document.addEventListener('pointerover', (event) => {
            if (event.pointerType === 'touch' || floatbarOwns(event.target)) return;   // 指针在滚动条自己身上：还是原来那一块
            floatbars.pointer = event.target;
            floatbars.pointerAt = { x: event.clientX, y: event.clientY };
            if (!floatbars.pointerRaf && typeof requestAnimationFrame === 'function') floatbars.pointerRaf = requestAnimationFrame(floatbarResolvePointer);
        }, listen);
        document.addEventListener('pointerout', (event) => {
            if (event.pointerType === 'touch' || event.relatedTarget) return;
            floatbars.pointer = null;   // 指针离开了页面
            floatbars.pointerAt = null;
            if (!floatbars.pointerRaf && typeof requestAnimationFrame === 'function') floatbars.pointerRaf = requestAnimationFrame(floatbarResolvePointer);
        }, listen);
        // 滚动条是页面上额外的东西：按下、点击不让页面上别的监听看到（不然「点了浮层外面就收起」会把正要拖它的那个浮层收掉）。
        // 在 window 的捕获阶段拦，比挂在 document 上的那些都早。
        // 移动、松开不拦：桌面壳靠按着键的 mousemove 认出「正在拖」、靠松开解除，拦了会让它的穿透判断卡住
        ['pointerdown', 'mousedown', 'click', 'dblclick', 'auxclick', 'contextmenu'].forEach((type) => {
            window.addEventListener(type, (event) => {
                if (!floatbarOwns(event.target)) return;
                const bar = FLOATBAR_AXES.map((axis) => floatbars[axis]).find((candidate) => candidate && candidate.root.contains(event.target));
                if (bar && type === 'pointerdown') floatbarStartDrag(bar, event);
                if (type === 'mousedown' || type === 'contextmenu') event.preventDefault();
                event.stopPropagation();
            }, true);
        });
        // 拖着的时候：移动、松开在 window 的捕获阶段听，只看不拦。
        // 弹窗会在自己的捕获阶段拦掉 pointermove / pointerup（底下是她的模型），挂在弹窗里的滑块自己收不到
        window.addEventListener('pointermove', (event) => {
            FLOATBAR_AXES.forEach((axis) => { const bar = floatbars[axis]; if (bar && bar.drag) floatbarMoveDrag(bar, event); });
        }, listen);
        ['pointerup', 'pointercancel'].forEach((type) => window.addEventListener(type, (event) => {
            FLOATBAR_AXES.forEach((axis) => {
                const bar = floatbars[axis];
                if (bar && bar.drag && bar.dragFrom && bar.dragFrom.id === event.pointerId) floatbarEndDrag(bar);
            });
        }, listen));
        window.addEventListener('resize', floatbarKick, { passive: true });
        // 祖先在播进场、收起这类动画时滚动条要跟着挪：动画开始、结束都重量。
        // 没在显示的时候，动画一结束就重新看指针底下是哪一块：进场时的 .nk-scroll-settle 播完，那一块才算「能滚」
        ['animationstart', 'animationend', 'transitionrun', 'transitionend'].forEach((type) => {
            document.addEventListener(type, () => {
                if (floatbars.y && floatbars.y.shown || floatbars.x && floatbars.x.shown) floatbarKick();
                else if (floatbars.pointerAt && /end$/.test(type) && !floatbars.pointerRaf && typeof requestAnimationFrame === 'function') {
                    floatbars.pointerRaf = requestAnimationFrame(floatbarResolvePointer);
                }
            }, listen);
        });
    }
    installFloatbars();

    // ── 悬停滚动 ────────────────────────────────────────────
    // 一行放不下、被省略号截断的字：鼠标移到它所在的那一行上（或者用键盘聚焦到那一行），就滚动着把后半截露出来，移开回到开头。
    // 加载了样式库的页面自动生效，不用每处各接一遍：整页只在文档上听一次指针，凡是写了
    // text-overflow: ellipsis、又真的放不下的字都算。自己已经会滚的、表格里带 show-overflow-tooltip 的不管（HOVER_SCROLL_SKIP）。
    // 页面可以写三个标记（用法在文件头）：data-nk-hover-row 把整张卡算成「一行」；data-nk-hover-line 让平时折两行的字悬停时排成一行滚；
    // data-nk-hover-tab 让一整块里放不下的字按 Tab 也走得到。
    // 喵能力控制台也跑这一段（和浮动滚动条一起切过去的），所以这里只用浏览器自己的东西和本节、上一节的函数。
    // attachMarquee 的速度、渐隐也用下面这组数。
    // 门槛是 1：省略号一出现就得滚得起来，不然那几个像素永远看不全。scrollWidth 和 clientWidth 都是整数，
    // 放得下的字两个数相等，差到 1 就是真的超出了，零点几像素的宽度不会让放得下的字动起来。
    const MARQUEE_MIN_DISTANCE = 1;
    const MARQUEE_END_PADDING = 28;
    const MARQUEE_FADE = 10;         // 滚动时两端淡掉这么宽
    const MARQUEE_PIXELS_PER_SECOND = 96;
    const MARQUEE_MIN_DURATION_MS = 1400;
    const MARQUEE_MAX_DURATION_MS = 12000;
    const HOVER_SCROLL = {
        delayMs: 200,    // 停这么久才开始滚：鼠标一路划过一张列表时，不要每一行都抽一下
        rowMax: 96,      // 比这高的不算「一行」（卡片、大块的按钮）：只有移到字自己身上才滚
        titleMs: 5000,   // 滚完要这么久的（长路径），自带的小框留着，看它比等滚完快
        maxNodes: 200
    };
    const HOVER_SCROLL_ROW = 'button, a, label, li, tr, summary, [role="button"], [role="option"], [role="listitem"], '
        + '[role="menuitem"], [role="menuitemradio"], [role="tab"], [role="row"]';
    const HOVER_SCROLL_SKIP = 'input, textarea, select, [contenteditable="true"], .nk-marquee, [data-neko-marquee], .is-marquee, '
        + '.compact-chat-choice-anchor .composer-galgame-option, .el-tooltip';
    const HOVER_SCROLL_CARD = 'data-nk-hover-row';
    const HOVER_SCROLL_LINE = 'data-nk-hover-line';
    const HOVER_SCROLL_TAB = 'data-nk-hover-tab';
    const HOVER_SCROLL_PRESSED = 'button, a[href], summary, label, [role="button"], [role="option"], [role="tab"], [role^="menuitem"]';
    const HOVER_SCROLL_STOP = 'button, a[href], summary, input, select, textarea, [tabindex]';
    const hoverScroll = { host: null, byFocus: false, timer: 0, items: [], watch: null };
    const hoverScrollOurs = new WeakMap();   // 正在被我们挪滚动位置的元素 → 哪一次；它们的 scroll 事件不往外传

    function marqueeDuration(distance) {
        const ms = Math.ceil((distance / MARQUEE_PIXELS_PER_SECOND) * 1000);
        return Math.min(Math.max(ms, MARQUEE_MIN_DURATION_MS), MARQUEE_MAX_DURATION_MS);
    }

    // 靠缩进滚的，末尾多走一截留白。只超出几个像素的少走一点，不然字为了露出 1px 要挪半个手指宽
    function marqueeEndPadding(overflow) {
        return Math.min(MARQUEE_END_PADDING, overflow);
    }

    function hoverScrollClipped(el) {
        if (hoverScroll.items.some((item) => item.el === el)) return true;   // 正在滚的：样式已经换过，别再量
        if (!el.clientWidth || el.closest(HOVER_SCROLL_SKIP)) return false;
        const over = el.scrollWidth - el.clientWidth >= MARQUEE_MIN_DISTANCE;
        if (el.hasAttribute(HOVER_SCROLL_LINE)) {
            // 藏着整整一行才算：行高排得紧时，字的上下边会比行高多出几像素
            const style = getComputedStyle(el);
            const line = parseFloat(style.lineHeight) || parseFloat(style.fontSize) * 1.2;
            return (over || el.scrollHeight - el.clientHeight > line / 2) && !!el.textContent.trim();
        }
        if (!over) return false;
        const style = getComputedStyle(el);
        return style.textOverflow.indexOf('ellipsis') !== -1
            && (style.whiteSpace === 'nowrap' || style.whiteSpace === 'pre')
            && (style.overflowX === 'hidden' || style.overflowX === 'clip')
            // clip 的靠缩进滚，flex 里的图标不跟着缩进走，字会从它上面滑过去
            && !(style.overflowX === 'clip' && /flex|grid/.test(style.display) && el.children.length)
            && !!el.textContent.trim();
    }

    // 页面标了 data-nk-hover-row 的整张卡：多高都算。从卡里伸到外面去的（展开的菜单）不算在卡里
    function hoverScrollCard(target) {
        const card = target.closest('[' + HOVER_SCROLL_CARD + ']');
        if (!card) return null;
        const box = card.getBoundingClientRect();
        const rect = target.getBoundingClientRect();
        const middle = (rect.top + rect.bottom) / 2;
        return middle >= box.top && middle <= box.bottom ? card : null;
    }

    // 指针落在卡里别的放不下的字上（卡只滚名字，指针在简介上）：滚那一段，其余地方都算整张卡
    function hoverScrollHost(target) {
        const near = hoverScrollNear(target);
        const card = hoverScrollCard(target);
        if (!card) return near;
        if (near && near !== card && card.contains(near)) {
            if (near === hoverScroll.host) return near;   // 正盯着的那段：暂时变短了也留着，过一会儿可能又变长
            const wanted = hoverScrollFind(card);
            if (hoverScrollFind(near).some((el) => !wanted.includes(el))) return near;
        }
        return card;
    }

    // 指针底下算哪一行：一层层往外找，到不再是「一行」为止。展开的下拉菜单挂在某一行里时，
    // 菜单项落在那一行的外面，各算各的
    function hoverScrollNear(target) {
        let host = null;
        let box = null;
        for (let row = target.closest(HOVER_SCROLL_ROW); row; row = row.parentElement && row.parentElement.closest(HOVER_SCROLL_ROW)) {
            const rect = row.getBoundingClientRect();
            if (rect.height > HOVER_SCROLL.rowMax || (box && (rect.top > box.top + 1 || rect.bottom < box.bottom - 1))) break;
            host = row;
            box = rect;
        }
        if (host) return host;
        for (let el = target, up = 0; el && up < 4; el = el.parentElement, up += 1) {
            if (el === hoverScroll.host || hoverScrollClipped(el)) return el;   // 正盯着的那段：字暂时变短了也不丢，过一会儿可能又变长
        }
        return null;
    }

    function hoverScrollStyle(item, el, values) {
        Object.keys(values).forEach((name) => {
            const value = el.style.getPropertyValue(name);
            const priority = el.style.getPropertyPriority(name);
            item.undo.push(() => {
                if (el.style.getPropertyPriority(name) !== 'important') return;   // 我们写的都带 important；不带了就是页面自己改过，别拿旧的盖掉
                if (value) el.style.setProperty(name, value, priority); else el.style.removeProperty(name);
            });
            el.style.setProperty(name, values[name], 'important');
        });
    }

    // ── 滚动时两端的渐隐 ──
    // 字滚起来以后硬切在边上会露出半个字母，所以两端各淡掉约 10px。藏着多少淡多少：开头那侧滚出去才有，末尾那侧滚到头就没有，
    // 不滚的时候什么都不加。只动画面，不动尺寸。
    // 用遮罩：竖着重复、不裁盒子外面（no-clip），盒子裁矮了的字（.nk-capbox）上下才不会被切。光写 no-clip，Chrome 还是只画到盒子的边，
    // 要再加一圈透明的阴影把它画的范围撑大。
    // 遮罩会连元素自己的底、边框、阴影、焦点框一起淡掉，所以有这些的（胶囊、页签、链接）换一种：字改用「从透明到字色」的渐变来填。
    // 那样填出来的表情符号会变成一块纯色，字里有表情、有文字阴影、有几种颜色、底本身是图的，宁可不加。
    // 而且这样填的字不跟着 scrollLeft 走（Chrome 照没滚的位置画），只能靠缩进滚：hoverScrollRun 会先把它换成 overflow: clip。
    function scrollFadeWay(el) {
        const style = getComputedStyle(el);
        const clear = (color) => /^transparent$|^rgba\(.*, 0\)$|\/ 0\)$/.test(color);
        const inked = (style.backgroundClip || '').indexOf('text') !== -1;   // 渐变色的字：底就是字，不是一块看得见的底
        const lined = ['Top', 'Right', 'Bottom', 'Left'].some((side) => parseFloat(style['border' + side + 'Width']) > 0
            && style['border' + side + 'Style'] !== 'none' && !clear(style['border' + side + 'Color']));
        const boxed = el.tabIndex >= 0 || lined || style.boxShadow !== 'none' || style.outlineStyle !== 'none'
            || (!inked && (!clear(style.backgroundColor) || style.backgroundImage !== 'none'));
        if (!boxed) return style.maskImage === 'none' ? 'mask' : '';
        const plain = style.backgroundImage === 'none' && style.textShadow === 'none' && !/\p{Extended_Pictographic}/u.test(el.textContent)
            && Array.from(el.querySelectorAll('*')).every((child) => getComputedStyle(child).color === style.color);
        const clip = style.overflowX === 'clip';
        // 换成 clip 会让行内块换一条基线，和旁边的字错开；flex 里的图标不跟着缩进走
        const turns = clip || !(/^inline/.test(style.display) || (/flex|grid/.test(style.display) && el.children.length));
        return plain && turns ? 'ink' : '';
    }

    // 返回 paint(滚出去多少, 末尾还藏着多少)
    function scrollFadePainter(item, el) {
        const way = scrollFadeWay(el);
        if (!way) return () => {};
        const rtl = getComputedStyle(el).direction === 'rtl';
        const ink = way === 'mask' ? '#000' : 'currentColor';
        const width = (hidden) => Math.round(Math.min(Math.max(hidden, 0), MARQUEE_FADE) * 10) / 10;
        const image = (left, right) => 'linear-gradient(90deg, transparent 0, ' + ink + ' ' + left + 'px, '
            + ink + ' calc(100% - ' + right + 'px), transparent 100%)';
        const name = way === 'mask' ? 'mask' : 'background-image';
        const value = (left, right) => image(left, right) + (way === 'mask' ? ' 0 0 / 100% 100% repeat-y padding-box no-clip' : ', none');
        let shown = '';
        return (before, after) => {
            const left = width(rtl ? after : before);
            const right = width(rtl ? before : after);
            if (!shown) {
                const values = { [name]: value(left, right) };
                if (way === 'mask' && getComputedStyle(el).overflowY === 'visible') values['box-shadow'] = '0 0 0 1em transparent';
                if (way === 'ink') Object.assign(values, { 'background-clip': 'text, border-box', '-webkit-text-fill-color': 'transparent' });
                hoverScrollStyle(item, el, values);
            } else if (shown !== left + ' ' + right) {
                el.style.setProperty(name, value(left, right), 'important');
            }
            shown = left + ' ' + right;
        };
    }

    // 不归这一节滚的字（attachMarquee、页面自己写的滚动）套同一个渐隐。box：裁切文字、自己不动的那个元素；
    // scrolled()：这一刻滚出去多少像素；overflow：一共藏着多少像素。返回收掉渐隐的函数，不滚了就调。
    // 例（字在 inner 里靠 transform 滚，外面 box 裁切）：
    //   const clear = NekoUI.scrollFade(box, () => -new DOMMatrix(getComputedStyle(inner).transform).m41, inner.scrollWidth - box.clientWidth);
    function scrollFade(box, scrolled, overflow) {
        const item = { undo: [] };
        const paint = scrollFadePainter(item, box);
        let frame = 0;
        const step = () => {
            const at = scrolled();
            paint(at, overflow - at);
            frame = box.isConnected ? requestAnimationFrame(step) : 0;   // 整行被重画掉了，不会再有「移开」
        };
        step();
        return () => {
            cancelAnimationFrame(frame);
            item.undo.reverse().forEach((undo) => undo());
            item.undo = [];
        };
    }

    // 从头匀速挪到末尾，put(x) 是怎么挪。中途字长了一点，终点跟着往后，已经停住的再动起来
    function hoverScrollMove(item, put, extra) {
        const speed = (item.distance + extra) / item.duration;
        let at = 0;
        let last = 0;
        let frame = 0;
        const step = (now) => {
            at = Math.min(at + Math.max(now - last, 0) * speed, item.distance + extra);
            last = now;
            put(at);
            frame = at < item.distance + extra ? requestAnimationFrame(step) : 0;
        };
        const go = () => { last = performance.now(); frame = requestAnimationFrame(step); };
        item.retarget = (distance) => { item.distance = distance; if (!frame) go(); };
        item.undo.push(() => cancelAnimationFrame(frame));
        go();
        return () => at;
    }

    // 绝大多数是 overflow: hidden 的：挪 scrollLeft，版面一点都不受影响。
    // 它会发 scroll 事件，而有的下拉一收到滚动就自己收起，所以在最外层拦掉（installHoverScroll）。
    function hoverScrollSlide(item) {
        const el = item.el;
        const sign = getComputedStyle(el).direction === 'rtl' ? -1 : 1;   // 从右往左排的（想露出末尾的路径），藏着的在左边，滚动位置是负的
        hoverScrollOurs.set(el, item);
        item.undo.push(() => {
            el.scrollLeft = 0;
            // 回到开头的这一下也会发事件，要等下一帧才发，等它过去再放开：这个元素以后可能真的要滚（状态文字报错时变成多行）
            requestAnimationFrame(() => requestAnimationFrame(() => { if (hoverScrollOurs.get(el) === item) hoverScrollOurs.delete(el); }));
        });
        const paint = scrollFadePainter(item, el);
        hoverScrollMove(item, (x) => { el.scrollLeft = sign * x; paint(x, item.distance - x); }, 0);
    }

    // overflow-x: clip 的不是滚动容器，只能和 attachMarquee 一样动 text-indent。缩进会让这段字的固有宽度变小，
    // flex 里会跟着重新分地方、旁边的东西挪一两像素，所以先把宽度定在现在这么宽
    function hoverScrollIndent(item) {
        const el = item.el;
        const style = getComputedStyle(el);
        const parent = el.parentElement ? getComputedStyle(el.parentElement) : null;
        const values = { width: style.width, 'min-width': style.width, 'max-width': style.width, 'text-align': 'start', 'text-indent': '0px' };
        if (parent && /flex/.test(parent.display) && parent.flexDirection.indexOf('row') === 0) values.flex = '0 0 auto';
        hoverScrollStyle(item, el, values);
        // text-indent 会传给子元素：行内块自己也会再缩一次，变成走两倍
        Array.from(el.children).forEach((child) => {
            if (/^inline-/.test(getComputedStyle(child).display)) hoverScrollStyle(item, child, { 'text-indent': '0px' });
        });
        const paint = scrollFadePainter(item, el);
        const put = (x) => el.style.setProperty('text-indent', -x + 'px', 'important');
        const at = hoverScrollMove(item, (x) => { put(x); paint(x, item.distance - x); }, marqueeEndPadding(item.distance));
        // 缩进着的时候 scrollWidth 少算了滚出去的那截，要回到开头才量得准
        item.measure = () => { put(0); const overflow = el.scrollWidth - el.clientWidth; put(at()); return overflow; };
    }

    // 平时折两行的字排成一行。宽高先锁成折行时的样子：下面的东西不许跳，字也不许把格子撑宽
    function hoverScrollOneLine(item) {
        const el = item.el;
        const style = getComputedStyle(el);
        const parent = el.parentElement ? getComputedStyle(el.parentElement) : null;
        const values = {
            width: style.width, 'min-width': style.width, 'max-width': style.width,
            height: style.height, 'min-height': style.height, 'max-height': style.height,
            display: 'block', '-webkit-line-clamp': 'none', 'white-space-collapse': 'collapse', 'text-wrap-mode': 'nowrap', 'text-align': 'start'
        };
        if (parent && /flex/.test(parent.display)) Object.assign(values, { 'flex-grow': '0', 'flex-shrink': '0', 'flex-basis': 'auto' });
        hoverScrollStyle(item, el, values);
    }

    // 要滚多远。折两行的先排成一行量一下再还回去，这中间不会画出来
    function hoverScrollDistance(el) {
        if (!el.hasAttribute(HOVER_SCROLL_LINE)) return el.scrollWidth - el.clientWidth;
        const trial = { el, undo: [] };
        hoverScrollOneLine(trial);
        const distance = el.scrollWidth - el.clientWidth;
        trial.undo.reverse().forEach((undo) => undo());
        return distance;
    }

    function hoverScrollRun(item) {
        if (item.el.hasAttribute(HOVER_SCROLL_LINE)) hoverScrollOneLine(item);
        if (scrollFadeWay(item.el) === 'ink') hoverScrollStyle(item, item.el, { 'overflow-x': 'clip', 'overflow-y': 'clip' });
        const clip = getComputedStyle(item.el).overflowX === 'clip';
        item.distance = item.el.scrollWidth - item.el.clientWidth;   // 停着等的那一会儿字可能变过
        hoverScrollStyle(item, item.el, { 'text-overflow': 'clip' });
        if (clip) hoverScrollIndent(item); else hoverScrollSlide(item);
    }

    function hoverScrollLeave() {
        clearTimeout(hoverScroll.timer);
        if (hoverScroll.watch) hoverScroll.watch.disconnect();
        hoverScroll.items.forEach((item) => item.undo.reverse().forEach((undo) => undo()));
        hoverScroll.items = [];
        hoverScroll.host = null;
        hoverScroll.byFocus = false;
    }

    // 这一行里要滚的是哪几段
    function hoverScrollFind(host) {
        const box = host.getBoundingClientRect();
        const only = host.getAttribute(HOVER_SCROLL_CARD);
        const inner = only ? Array.from(host.querySelectorAll(only)) : [host].concat(Array.from(host.querySelectorAll('*')).slice(0, HOVER_SCROLL.maxNodes));
        return inner.filter((el) => {
            if (!hoverScrollClipped(el)) return false;
            const rect = el.getBoundingClientRect();
            const middle = (rect.top + rect.bottom) / 2;
            return middle >= box.top && middle <= box.bottom;
        });
    }

    function hoverScrollEnter(host, byFocus) {
        hoverScrollLeave();
        hoverScroll.host = host;
        if (!host) return;
        hoverScroll.byFocus = byFocus;
        // 字换了（状态、进度）：要滚的换了几段、或者长短差得多，就按新的重来，不然短下来的字会停在框外面。
        // 只是跳个秒数、长短没怎么变的接着滚。眼下没有要滚的也看着：过一会儿可能又变长
        if (typeof MutationObserver === 'function') {
            hoverScroll.watch = new MutationObserver(() => {
                const items = hoverScroll.items;
                const found = host.isConnected ? hoverScrollFind(host) : null;
                const now = found && found.map((el) => {
                    const item = items.find((candidate) => candidate.el === el);
                    return item && item.measure ? item.measure() : el.scrollWidth - el.clientWidth;
                });
                const same = found && found.length === items.length
                    && items.every((item, index) => item.el === found[index]
                        && now[index] >= MARQUEE_MIN_DISTANCE   // 放得下了就得回到开头，哪怕原来只超出一点点
                        && Math.abs(now[index] - item.distance) < MARQUEE_END_PADDING);
                if (!same) hoverScrollEnter(found ? host : null, hoverScroll.byFocus);
                else items.forEach((item, index) => { if (item.retarget) item.retarget(now[index]); });
            });
            hoverScroll.watch.observe(host, { childList: true, characterData: true, subtree: true });
        }
        const slower = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 1.6 : 1;   // 只有滚起来才读得全，所以照滚，放慢
        hoverScroll.items = hoverScrollFind(host).map((el) => {
            const distance = hoverScrollDistance(el);
            return { el, distance, duration: marqueeDuration(distance) * slower, undo: [] };
        });
        if (!hoverScroll.items.length) return;
        // 浏览器自带的小框（title）说的是同一句话，还会盖在正在滚的字上：先收走，移开还回去。说的是别的就留着
        hoverScroll.items.forEach((item) => {
            if (item.duration > HOVER_SCROLL.titleMs) return;
            for (let el = item.el; el; el = el === host ? null : el.parentElement) {
                const title = el.getAttribute('title');
                if (!title || title.trim() !== item.el.textContent.trim()) continue;
                el.removeAttribute('title');
                item.undo.push(() => { if (!el.hasAttribute('title')) el.setAttribute('title', title); });
            }
        });
        hoverScroll.timer = setTimeout(() => hoverScroll.items.forEach(hoverScrollRun), HOVER_SCROLL.delayMs);
    }

    // ── 只用键盘的人也走得到 ──
    // 聚焦到一行时它本来就会滚，可是状态、说明这些字不在按钮和链接里，聚焦不到。标了 data-nk-hover-tab 的那一块里，
    // 按下 Tab、焦点还没动的那一刻量一遍：放不下、又没有别的停靠点带着它滚的，给它一个停靠点；上一回给的先收走，所以放得下了就不再是。
    // 到按 Tab 才量，不用一直盯着整块的尺寸和文字。
    let hoverScrollStops = [];
    let hoverScrollNamed = 0;

    // Tab 现在走不走得到这个东西。藏着的按钮（visibility: hidden）、inert 里的、整组禁用的，都还在版面上，却走不到；只是透明的走得到
    function hoverScrollReachable(stop) {
        if (stop.tabIndex < 0 || stop.matches(':disabled') || stop.closest('[inert]') || !stop.getClientRects().length) return false;
        return getComputedStyle(stop).visibility === 'visible';
    }

    // 聚焦到它那一行里别的东西（同一行的按钮）时，它是不是跟着滚
    function hoverScrollCarried(el) {
        const host = hoverScrollHost(el) || el;
        return [host].concat(Array.from(host.querySelectorAll(HOVER_SCROLL_STOP))).some((stop) => {
            if (!hoverScrollReachable(stop)) return false;
            const own = hoverScrollHost(stop);
            return !!own && hoverScrollFind(own).includes(el);
        });
    }

    function hoverScrollPlaceStops() {
        hoverScrollStops = hoverScrollStops.filter((el) => {
            if (el === document.activeElement) return true;   // 焦点正在它上面：收走的话焦点就丢了，下一回再说
            el.removeAttribute('tabindex');
            el.removeAttribute('data-nk-hover-stop');
            if (el.getAttribute('aria-labelledby') === el.id) el.removeAttribute('aria-labelledby');
            return false;
        });
        document.querySelectorAll('[' + HOVER_SCROLL_TAB + '] *').forEach((el) => {
            if (!hoverScrollClipped(el)) return;
            // 按钮里面不能再套停靠点：高过一行的按钮要整颗都滚，写 data-nk-hover-row
            if (el.hasAttribute('tabindex') || el.closest(HOVER_SCROLL_PRESSED + ', [aria-hidden="true"], [inert]')) return;
            if (typeof el.checkVisibility === 'function' && !el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return;
            if (hoverScrollCarried(el)) return;
            el.setAttribute('tabindex', '0');
            el.setAttribute('data-nk-hover-stop', '');
            // 聚焦到它时读屏念的是名字，普通的字没有名字：指着它自己，念的就是全文，字换了也跟着换
            if (!el.hasAttribute('aria-label') && !el.hasAttribute('aria-labelledby')) {
                if (!el.id) el.id = 'nk-hover-tab-' + (hoverScrollNamed += 1);
                el.setAttribute('aria-labelledby', el.id);
            }
            hoverScrollStops.push(el);
        });
    }

    function installHoverScroll() {
        if (typeof document === 'undefined' || typeof document.addEventListener !== 'function' || typeof window.addEventListener !== 'function') return;
        ['scroll', 'scrollend'].forEach((type) => window.addEventListener(type, (event) => {
            if (hoverScrollOurs.has(event.target)) event.stopImmediatePropagation();
        }, true));
        const listen = { capture: true, passive: true };
        const follow = (target, byFocus) => {
            const host = target && target.nodeType === 1 ? hoverScrollHost(target) : null;
            if (host !== hoverScroll.host) hoverScrollEnter(host, byFocus);
            else if (!byFocus) hoverScroll.byFocus = false;   // 键盘聚焦的那行，指针也移上来了：以后按指针算
        };
        document.addEventListener('pointerover', (event) => {
            if (event.pointerType === 'touch') return;
            if (!event.buttons) follow(event.target, false);
            else if (hoverScroll.host && !hoverScroll.host.contains(event.target)) hoverScrollLeave();   // 按着键是在拖东西：拖出这一行就停，路过的不滚
        }, listen);
        document.addEventListener('pointerout', (event) => {
            if (!event.relatedTarget) hoverScrollLeave();   // 指针离开了页面
        }, listen);
        document.addEventListener('focusin', (event) => {
            if (event.target && event.target.nodeType === 1 && event.target.matches(':focus-visible')) follow(event.target, true);
        }, listen);
        document.addEventListener('focusout', (event) => {
            // 指针停着的那行，别处失焦不关它的事
            if (hoverScroll.byFocus && !hoverScroll.host.contains(event.relatedTarget)) hoverScrollLeave();
        }, listen);
        document.addEventListener('keydown', (event) => {
            if (event.key === 'Tab' && !event.altKey && !event.ctrlKey && !event.metaKey) hoverScrollPlaceStops();
        }, listen);
    }
    installHoverScroll();

    // ── 弹层的离场 ──────────────────────────────────────────
    // 进场只要加类名 nk-surface-enter；离场要等动效播完才能摘元素，所以包成两个函数。
    function prefersReducedMotion() {
        return typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    }

    // 给元素加上离场的类，播完（或超时兜底）后调 done，done 只会被调一次。
    // 返回可取消句柄 { cancel, done }：cancel() 会取消兜底定时与事件监听、移除离场类并阻止 done 回调；
    // done 是 Promise（正常播完 resolve(true)，被取消 resolve(false)）。兼容忽略返回值或只传回调的旧用法。
    // options.className：离场用的类，默认 nk-surface-leave；options.timeout：兜底毫秒数。
    function playLeave(element, done, options) {
        const callback = typeof done === 'function' ? done : null;
        const opts = (typeof done === 'object' && done !== null && !options) ? done : (options || {});
        const leaveClass = opts.className || 'nk-surface-leave';
        let settled = false;
        let timer = 0;
        let expectedNames = [];
        let trackedAnimations = [];
        let resolveDone = null;
        const donePromise = new Promise((resolve) => { resolveDone = resolve; });

        const cleanupListeners = () => {
            clearTimeout(timer);
            if (element) {
                element.removeEventListener('animationend', onEnd);
                element.removeEventListener('animationcancel', onEnd);
                if (element._nekoLeaveCancel === cancel) element._nekoLeaveCancel = null;
            }
        };
        const finish = () => {
            if (settled) return;
            settled = true;
            cleanupListeners();
            try {
                if (callback) callback();
            } finally {
                resolveDone(true);
            }
        };
        const cancel = () => {
            if (settled) return;
            settled = true;
            cleanupListeners();
            if (element && element.classList) {
                element.classList.remove(leaveClass);
            }
            resolveDone(false);
        };
        const onEnd = (event) => {
            if (event.target !== element) return;
            if (expectedNames.length > 0 && event.animationName && !expectedNames.includes(event.animationName)) return;
            if (event.type === 'animationcancel' && trackedAnimations.length > 0) {
                const matching = event.animationName
                    ? trackedAnimations.filter((anim) => anim.animationName === event.animationName)
                    : trackedAnimations;
                const stillActive = matching.some((anim) => anim.playState !== 'idle' && anim.playState !== 'finished');
                if (stillActive) return;
            }
            finish();
        };
        if (!element || !element.isConnected || prefersReducedMotion()) {
            if (element && typeof element._nekoLeaveCancel === 'function') {
                element._nekoLeaveCancel();
            }
            finish();
            return { cancel: () => {}, done: donePromise };
        }
        if (typeof element._nekoLeaveCancel === 'function') {
            element._nekoLeaveCancel();
            void element.offsetWidth;
        }
        element._nekoLeaveCancel = cancel;
        element.classList.add(leaveClass);
        let own = null;
        try {
            own = window.getComputedStyle(element);
            expectedNames = String(own.animationName || '')
                .split(',')
                .map((part) => part.trim())
                .filter((part) => part && part !== 'none');
        } catch (_) {
            own = null;
            expectedNames = [];
        }
        if (typeof element.getAnimations === 'function' && expectedNames.length > 0) {
            try {
                trackedAnimations = element.getAnimations({ subtree: false }).filter((animation) => {
                    const effect = animation.effect;
                    if (!effect || effect.target !== element || effect.pseudoElement) return false;
                    return expectedNames.includes(animation.animationName);
                });
            } catch (_) {
                trackedAnimations = [];
            }
        }
        if (trackedAnimations.length > 0) {
            Promise.all(trackedAnimations.map((animation) => animation.finished.catch(() => {}))).then(() => {
                if (!settled) finish();
            });
        }
        element.addEventListener('animationend', onEnd);
        element.addEventListener('animationcancel', onEnd);
        // 兜底的定时器按这个元素收起动效实际的时长算（时长是主题变量，晴窗比星辉慢得多；原来写死 280 毫秒，
        // 晴窗的收起要 360 毫秒，播到一多半就被它掐掉了）。读不出来时照旧 280
        let wait = opts.timeout || 0;
        if (!wait) {
            try {
                const style = own || window.getComputedStyle(element);
                const durations = parseCssMsList(style.animationDuration);
                const delays = parseCssMsList(style.animationDelay);
                const longest = durations.reduce((most, duration, index) => Math.max(most, Math.max(0, duration + (delays[index % delays.length] || 0))), 0);
                wait = longest > 0 ? longest + 80 : 280;
            } catch (_) { wait = 280; }
        }
        timer = setTimeout(finish, wait);
        return { cancel, done: donePromise };
    }

    // 旧代码里有些弹层是直接从页面上摘掉的，后面还跟着一串依赖「已经摘掉」的逻辑，不好改成等动效。
    // 在它摘掉之前调这个：原地克隆一个只给人看的替身，替身淡出后自己消失，旧逻辑一行不用动。
    // 替身不带 id、不接鼠标；options.stripAttributes / stripClasses 列出业务代码按它们找元素的属性和类名，一并去掉。
    function leaveGhost(element, options) {
        if (!element || !element.isConnected || prefersReducedMotion()) return null;
        const rect = element.getBoundingClientRect();
        if (rect.width < 1 || rect.height < 1) return null;
        const opts = options || {};
        const ghost = element.cloneNode(true);
        [ghost].concat(Array.from(ghost.querySelectorAll('[id]'))).forEach((node) => node.removeAttribute('id'));
        (opts.stripAttributes || []).forEach((name) => ghost.removeAttribute(name));
        (opts.stripClasses || []).forEach((name) => ghost.classList.remove(name));
        ghost.classList.remove('nk-surface-enter');
        ghost.setAttribute('aria-hidden', 'true');
        ghost.setAttribute('data-nk-ghost', '');
        ghost.inert = true;
        Object.assign(ghost.style, {
            position: 'fixed',
            left: `${rect.left}px`,
            top: `${rect.top}px`,
            right: 'auto',
            bottom: 'auto',
            width: `${rect.width}px`,
            height: `${rect.height}px`,
            margin: '0',
            pointerEvents: 'none'
        });
        document.body.appendChild(ghost);
        playLeave(ghost, () => ghost.remove());
        return ghost;
    }

    // 异步刷新列表或切换容器子视图时的通用防瞬切三件套：
    // 1. beginSwapLeave(target)：先淡出旧内容并设 inert（与网络请求并行，减少动效/无连接时返回 null 零开销）；
    // 2. revealSwap(target)：清理旧退场态并重播双主题 .nk-swap-enter（晴窗轻浮漫入、星辉零位移原位显影）；
    // 3. smoothSwap(container, mutate, options)：同步量高 -> 同步执行 mutate() -> 平滑容器高度 -> 播新内容渐入。
    function clearSwapLeave(node) {
        if (!node) return;
        if (typeof node.length === 'number' && !node.nodeType) {
            Array.from(node).forEach(clearSwapLeave);
            return;
        }
        if (typeof node._nekoSwapLeaveCancel === 'function') {
            node._nekoSwapLeaveCancel();
        } else {
            if (node.classList) node.classList.remove('nk-swap-leaving');
            if (node._nekoSwapLeaveWasInert !== undefined) {
                node.inert = node._nekoSwapLeaveWasInert;
                delete node._nekoSwapLeaveWasInert;
            }
        }
    }

    function clearSwapLeaveTree(root) {
        if (!root) return;
        clearSwapLeave(root);
        if (typeof root.querySelectorAll === 'function') {
            root.querySelectorAll('.nk-swap-leaving').forEach(clearSwapLeave);
        }
    }

    function beginSwapLeave(target) {
        if (!target || !target.isConnected || !target.classList || prefersReducedMotion()) return null;
        if (typeof target._nekoSwapDone === 'function') target._nekoSwapDone();
        if (target._nekoSwapLeaveWasInert === undefined) {
            target._nekoSwapLeaveWasInert = Boolean(target.inert);
        }
        const alreadyLeaving = target.classList.contains('nk-swap-leaving');
        target.inert = true;
        target.classList.add('nk-swap-leaving');
        const cancel = () => {
            if (target._nekoSwapLeaveCancel !== cancel) return;
            target._nekoSwapLeaveCancel = null;
            target.classList.remove('nk-swap-leaving');
            if (target._nekoSwapLeaveWasInert !== undefined) {
                target.inert = target._nekoSwapLeaveWasInert;
                delete target._nekoSwapLeaveWasInert;
            }
        };
        target._nekoSwapLeaveCancel = cancel;
        let alreadyFaded = false;
        if (alreadyLeaving && typeof window.getComputedStyle === 'function') {
            try { alreadyFaded = parseFloat(window.getComputedStyle(target).opacity) <= 0.05; }
            catch (_) {}
        }
        const done = alreadyFaded ? Promise.resolve() : waitTransition(target, { property: 'opacity' });
        return { done, cancel };
    }

    function revealSwap(target) {
        if (!target) return;
        const nodes = (typeof target.length === 'number' && !target.nodeType)
            ? Array.from(target)
            : [target];
        const live = nodes.filter((node) => node && node.nodeType === 1 && node.isConnected && node.classList);
        if (!live.length) return;
        live.forEach((node) => {
            clearSwapLeave(node);
            if (typeof node._nekoSwapDone === 'function') node._nekoSwapDone();
            node.classList.remove('nk-swap-enter');
        });
        if (prefersReducedMotion()) return;
        // 单次强制重排让同批次所有节点同步从首帧重播，不产生逐节点 layout thrashing
        void live[0].offsetWidth;
        live.forEach((node) => {
            node.classList.add('nk-swap-enter');
            let pendingNames = new Set();
            let fallbackMs = 0;
            try {
                const style = window.getComputedStyle(node);
                String(style.animationName || '')
                    .split(',')
                    .map((part) => part.trim())
                    .filter((part) => part && part !== 'none')
                    .forEach((name) => pendingNames.add(name));
                fallbackMs = parseCssMs(style.animationDuration, 0);
            } catch (_) {
                pendingNames = new Set();
            }
            if (!pendingNames.size || fallbackMs <= 1) {
                node.classList.remove('nk-swap-enter');
                return;
            }
            let finished = false;
            let timer = 0;
            const done = () => {
                if (finished) return;
                finished = true;
                clearTimeout(timer);
                node.removeEventListener('animationend', onEnd);
                node.removeEventListener('animationcancel', onEnd);
                node.classList.remove('nk-swap-enter');
                if (node._nekoSwapDone === done) node._nekoSwapDone = null;
            };
            const onEnd = (event) => {
                if (event.target !== node) return;
                if (pendingNames.size > 0 && event.animationName) {
                    pendingNames.delete(event.animationName);
                    if (pendingNames.size > 0) return;
                }
                done();
            };
            node.addEventListener('animationend', onEnd);
            node.addEventListener('animationcancel', onEnd);
            timer = setTimeout(done, fallbackMs + 80);
            node._nekoSwapDone = done;
        });
    }

    function animateContainerHeight(node, fromHeight, toHeight) {
        if (!node || !node.isConnected) return;
        if (Math.abs(toHeight - fromHeight) <= 1 || (fromHeight <= 0 && toHeight <= 0)) return;
        const prevHeight = node.style.height;
        const prevBoxSizing = node.style.boxSizing;
        const prevOverflow = node.style.overflow;
        const prevTransition = node.style.transition;
        let durationMs = 360;
        try {
            durationMs = parseCssMs(window.getComputedStyle(node).getPropertyValue('--nk-t-base'), 360);
        } catch (_) {}
        node.style.transition = 'none';
        node.style.boxSizing = 'border-box';
        node.style.height = `${fromHeight}px`;
        node.style.overflow = 'hidden';
        void node.offsetHeight;
        node.style.transition = `height var(--nk-t-base, ${durationMs}ms) var(--nk-ease, ease)`;
        node.style.height = `${toHeight}px`;

        let finished = false;
        let timer = 0;
        const cleanup = () => {
            if (finished) return;
            finished = true;
            clearTimeout(timer);
            node.removeEventListener('transitionend', onEnd);
            node.style.height = prevHeight;
            node.style.boxSizing = prevBoxSizing;
            node.style.overflow = prevOverflow;
            node.style.transition = prevTransition;
            if (node._nekoHeightDone === cleanup) node._nekoHeightDone = null;
        };
        const onEnd = (event) => {
            if (event.target !== node || event.propertyName !== 'height') return;
            cleanup();
        };
        node.addEventListener('transitionend', onEnd);
        timer = setTimeout(cleanup, durationMs + 80);
        node._nekoHeightDone = cleanup;
    }

    function smoothSwap(container, mutate, options) {
        const opts = options || {};
        const runMutate = typeof mutate === 'function' ? mutate : null;
        const resolveContent = () => (
            typeof opts.content === 'function'
                ? opts.content()
                : (opts.content !== undefined ? opts.content : container)
        );
        if (!container || !container.isConnected || typeof container.getBoundingClientRect !== 'function' || prefersReducedMotion()) {
            clearSwapLeaveTree(container);
            if (runMutate) runMutate();
            if (opts.content !== null) {
                const rawTarget = resolveContent();
                if (rawTarget) {
                    const list = (typeof rawTarget.length === 'number' && !rawTarget.nodeType) ? Array.from(rawTarget) : [rawTarget];
                    list.forEach(clearSwapLeave);
                }
            }
            return;
        }

        const animateHeight = opts.animateHeight !== false;
        let fromHeight = 0;
        const activeAncestors = [];
        if (animateHeight) {
            fromHeight = container.getBoundingClientRect().height;
            if (typeof container._nekoHeightDone === 'function') container._nekoHeightDone();
            // 若外层容器正在播高度补间，一并记录其当前帧高度并释放锁高，避免内层展开被外层临时 overflow: hidden 裁切
            let parent = container.parentElement;
            while (parent && parent !== document.body && parent !== document.documentElement) {
                if (typeof parent._nekoHeightDone === 'function') {
                    activeAncestors.push({ node: parent, fromHeight: parent.getBoundingClientRect().height });
                    parent._nekoHeightDone();
                }
                parent = parent.parentElement;
            }
        }

        clearSwapLeaveTree(container);
        if (runMutate) runMutate();

        if (animateHeight && container.isConnected) {
            const toHeight = container.getBoundingClientRect().height;
            const ancestorTargets = activeAncestors.map((item) => ({
                node: item.node,
                fromHeight: item.fromHeight,
                toHeight: item.node.isConnected ? item.node.getBoundingClientRect().height : item.fromHeight
            }));
            animateContainerHeight(container, fromHeight, toHeight);
            ancestorTargets.forEach((item) => animateContainerHeight(item.node, item.fromHeight, item.toHeight));
        }

        if (opts.content !== null) {
            const rawTarget = resolveContent();
            if (rawTarget) {
                if (opts.animateContent !== false) revealSwap(rawTarget);
                else {
                    const list = (typeof rawTarget.length === 'number' && !rawTarget.nodeType) ? Array.from(rawTarget) : [rawTarget];
                    list.forEach(clearSwapLeave);
                }
            }
        }
    }

    // 状态按钮文案变更时（如多语言下「预览」<->「Reproduciendo vista previa」），若宽度确实变化，
    // 通过 WAAPI 从旧实测宽度平滑过渡到新自然宽度，不占用 style.transition，绝不与 .is-just-lit 冲突。
    function smoothInlineSize(element, mutate) {
        const runMutate = typeof mutate === 'function' ? mutate : null;
        if (
            !element
            || !element.isConnected
            || typeof element.getBoundingClientRect !== 'function'
            || typeof element.animate !== 'function'
            || prefersReducedMotion()
        ) {
            if (element && typeof element._nekoInlineSizeDone === 'function') element._nekoInlineSizeDone();
            if (runMutate) runMutate();
            return;
        }
        const fromWidth = element.getBoundingClientRect().width;
        if (typeof element._nekoInlineSizeDone === 'function') element._nekoInlineSizeDone();
        if (runMutate) runMutate();
        if (!element.isConnected) return;
        const toWidth = element.getBoundingClientRect().width;
        if (Math.abs(toWidth - fromWidth) <= 1 || (fromWidth <= 0 && toWidth <= 0)) return;
        let durationMs = 360;
        let easing = 'cubic-bezier(.45, .05, .25, 1)';
        try {
            const style = window.getComputedStyle(element);
            durationMs = parseCssMs(style.getPropertyValue('--nk-t-base'), 360);
            const rawEase = String(style.getPropertyValue('--nk-ease') || '').trim();
            if (rawEase) easing = rawEase;
        } catch (_) {}
        const prevOverflow = element.style.overflow;
        const prevBoxSizing = element.style.boxSizing;
        const prevWidth = element.style.width;
        element.style.boxSizing = 'border-box';
        element.style.overflow = 'hidden';
        let anim = null;
        let timer = 0;
        let finished = false;
        const cleanup = () => {
            if (finished) return;
            finished = true;
            clearTimeout(timer);
            if (anim) {
                anim.onfinish = null;
                anim.oncancel = null;
                try { anim.cancel(); } catch (_) {}
                anim = null;
            }
            element.style.overflow = prevOverflow;
            element.style.boxSizing = prevBoxSizing;
            element.style.width = prevWidth;
            if (element._nekoInlineSizeDone === cleanup) element._nekoInlineSizeDone = null;
        };
        element._nekoInlineSizeDone = cleanup;
        timer = setTimeout(cleanup, durationMs + 120);
        try {
            anim = element.animate(
                [{ width: `${fromWidth}px` }, { width: `${toWidth}px` }],
                { duration: durationMs, easing }
            );
            anim.onfinish = cleanup;
            anim.oncancel = cleanup;
        } catch (_) {
            cleanup();
        }
    }

    // ── 输入框 ──────────────────────────────────────────────
    // 设置行里要用户敲一个值的地方（域名、端口、宽高）。外面是一层带框的 <label>，里面一个真的 <input>：点框上哪里光标都进得去。
    // type：'text'（默认）/ 'number'（只收整数，别的字符敲不进去；getValue 给出数字，空着时是 null）。
    // min / max 只对 number 有效：值出了范围，框标成有误。只是标出来，不替用户改数。
    // width：框的宽度（数字按像素算，也可以写 '100%'）；不给时文字框 220px、数字框 96px。
    // onInput(value)：每敲一下；onCommit(value)：按回车或光标离开时，值和上次交出去的不一样才调。
    // 返回 { element, input, getValue, setValue, setInvalid, setDisabled }；程序改值不触发回调。
    function createField(options) {
        const opts = options || {};
        const numeric = opts.type === 'number';
        const hasMin = numeric && typeof opts.min === 'number';
        const hasMax = numeric && typeof opts.max === 'number';
        const allowNegative = hasMin && opts.min < 0;

        const root = document.createElement('label');
        root.className = 'nk-field nk-field--row';
        if (numeric) root.classList.add('nk-field--num');
        addClasses(root, opts.className);
        if (opts.width !== undefined && opts.width !== null) {
            root.style.setProperty('--nk-field-width', typeof opts.width === 'number' ? `${opts.width}px` : String(opts.width));
        }
        const input = document.createElement('input');
        input.type = 'text';
        if (numeric) input.inputMode = 'numeric';
        input.autocomplete = 'off';
        input.spellcheck = false;
        if (opts.id) input.id = opts.id;
        if (opts.maxLength) input.maxLength = opts.maxLength;
        const placeholder = translate(opts.placeholderKey, opts.placeholder);
        if (placeholder) input.placeholder = placeholder;
        if (opts.placeholderKey) input.setAttribute('data-i18n-placeholder', opts.placeholderKey);
        const ariaLabel = translate(opts.ariaLabelKey, opts.ariaLabel);
        if (ariaLabel) input.setAttribute('aria-label', ariaLabel);
        if (opts.ariaLabelKey) input.setAttribute('data-i18n-aria', opts.ariaLabelKey);
        root.appendChild(input);

        const clean = (text) => {
            if (!numeric) return text;
            const digits = text.replace(/[^0-9]/g, '');
            return allowNegative && text.trim().charAt(0) === '-' ? `-${digits}` : digits;
        };
        const read = () => {
            if (!numeric) return input.value;
            const text = input.value;
            if (text === '' || text === '-') return null;
            const number = Number(text);
            return Number.isFinite(number) ? number : null;
        };
        const write = (value) => {
            input.value = value === null || value === undefined ? '' : clean(String(value));
        };

        // 标成有误有两个来源：调用方说的（比如端口重复了），和数字自己出了范围的。两个都没有才算好
        let flagged = false;
        const paintInvalid = () => {
            const value = read();
            const outOfRange = numeric && value !== null && ((hasMin && value < opts.min) || (hasMax && value > opts.max));
            const invalid = flagged || outOfRange;
            root.classList.toggle('is-error', invalid);
            if (invalid) input.setAttribute('aria-invalid', 'true');
            else input.removeAttribute('aria-invalid');
        };

        write(opts.value);
        let committed = read();
        const commit = () => {
            const value = read();
            if (value === committed) return;
            committed = value;
            if (typeof opts.onCommit === 'function') opts.onCommit(value, input);
        };
        input.addEventListener('input', () => {
            const cleaned = clean(input.value);
            if (cleaned !== input.value) input.value = cleaned;
            paintInvalid();
            if (typeof opts.onInput === 'function') opts.onInput(read(), input);
        });
        input.addEventListener('keydown', (event) => {
            // 输入法正在组字时的回车是「上屏」，不是交值
            if (event.key !== 'Enter' || event.isComposing) return;
            event.preventDefault();
            commit();
        });
        input.addEventListener('blur', commit);

        const setDisabled = (disabled) => {
            input.disabled = !!disabled;
            root.setAttribute('aria-disabled', disabled ? 'true' : 'false');
        };
        setDisabled(!!opts.disabled);
        paintInvalid();
        return {
            element: root,
            input,
            getValue: read,
            setValue(value) { write(value); committed = read(); paintInvalid(); },
            setInvalid(invalid) { flagged = !!invalid; paintInvalid(); },
            setDisabled
        };
    }

    // ── 多行输入框 ──────────────────────────────────────────
    // 要用户写一段话的地方（自我介绍、备注）。就是一个带 nk-textarea 的 <textarea>：和单行输入框同一种描边、圆角和聚焦光圈，
    // 没有浏览器自带的拖动把手，高度跟着内容走（最少四行），写多了在框里滚动。现成的 <textarea> 直接加 nk-textarea 这个类也行。
    // rows：不认「高度跟内容走」的旧内核按它定高，默认 4。maxLength、placeholder、ariaLabel 的写法同单行输入框。
    // onInput(value)：每敲一下；onCommit(value)：光标离开时，值和上次交出去的不一样才调。回车是换行，不交值。
    // 返回 { element, input, getValue, setValue, setInvalid, setDisabled }；element 和 input 是同一个节点；程序改值不触发回调。
    function createTextArea(options) {
        const opts = options || {};
        const input = document.createElement('textarea');
        input.className = 'nk-textarea';
        addClasses(input, opts.className);
        input.rows = Number.isFinite(opts.rows) && opts.rows > 0 ? opts.rows : 4;
        input.spellcheck = false;
        if (opts.id) input.id = opts.id;
        if (opts.maxLength) input.maxLength = opts.maxLength;
        const placeholder = translate(opts.placeholderKey, opts.placeholder);
        if (placeholder) input.placeholder = placeholder;
        if (opts.placeholderKey) input.setAttribute('data-i18n-placeholder', opts.placeholderKey);
        const ariaLabel = translate(opts.ariaLabelKey, opts.ariaLabel);
        if (ariaLabel) input.setAttribute('aria-label', ariaLabel);
        if (opts.ariaLabelKey) input.setAttribute('data-i18n-aria', opts.ariaLabelKey);

        const read = () => input.value;
        const write = (value) => {
            input.value = value === null || value === undefined ? '' : String(value);
        };
        write(opts.value);
        let committed = read();
        input.addEventListener('input', () => {
            if (typeof opts.onInput === 'function') opts.onInput(read(), input);
        });
        input.addEventListener('blur', () => {
            const value = read();
            if (value === committed) return;
            committed = value;
            if (typeof opts.onCommit === 'function') opts.onCommit(value, input);
        });

        const setInvalid = (invalid) => {
            input.classList.toggle('is-error', !!invalid);
            if (invalid) input.setAttribute('aria-invalid', 'true');
            else input.removeAttribute('aria-invalid');
        };
        const setDisabled = (disabled) => { input.disabled = !!disabled; };
        setDisabled(!!opts.disabled);
        return {
            element: input,
            input,
            getValue: read,
            setValue(value) { write(value); committed = read(); },
            setInvalid,
            setDisabled
        };
    }

    // ── 折叠组 ──────────────────────────────────────────────
    // 很少动的一组设置先收着：一行标题（名字、可选的一句说明、右边一个小箭头），点了在下面展开 body。
    // 标题是一个真的 <button>（aria-expanded），键盘和读屏是浏览器自带的。往 body 里放行就行。
    // 返回 { element, head, body, setOpen, isOpen }；setOpen 是程序改的，不触发 onToggle。
    let disclosureSerial = 0;
    function createDisclosure(options) {
        const opts = options || {};
        const root = document.createElement('div');
        root.className = 'nk-disclosure';
        addClasses(root, opts.className);

        const head = document.createElement('button');
        head.type = 'button';
        head.className = 'nk-disclosure__head';
        const title = document.createElement('span');
        title.className = 'nk-disclosure__title';
        title.textContent = translate(opts.titleKey, opts.title);
        if (opts.titleKey) title.setAttribute('data-i18n', opts.titleKey);
        head.appendChild(title);
        const hintText = translate(opts.hintKey, opts.hint);
        if (hintText) {
            const hint = document.createElement('span');
            hint.className = 'nk-disclosure__hint';
            hint.textContent = hintText;
            if (opts.hintKey) hint.setAttribute('data-i18n', opts.hintKey);
            head.appendChild(hint);
        }
        const arrow = document.createElement('i');
        arrow.className = 'nk-disclosure__arrow';
        arrow.setAttribute('aria-hidden', 'true');
        head.appendChild(arrow);

        const body = document.createElement('div');
        body.className = 'nk-disclosure__body';
        disclosureSerial += 1;
        body.id = opts.id || `nk-disclosure-${disclosureSerial}`;
        head.setAttribute('aria-controls', body.id);

        let open = false;
        const paint = () => {
            head.setAttribute('aria-expanded', open ? 'true' : 'false');
            root.setAttribute('data-open', open ? 'true' : 'false');
            body.hidden = !open;
            if (open) {
                fitChecks(body);
                fitTracks(body);
            } else {
                fitTracks(root);
            }
        };
        head.addEventListener('click', (event) => {
            event.stopPropagation();
            open = !open;
            paint();
            if (typeof opts.onToggle === 'function') opts.onToggle(open);
        });

        root.appendChild(head);
        root.appendChild(body);
        open = !!opts.open;
        paint();
        return {
            element: root,
            head,
            body,
            setOpen(value) { open = !!value; paint(); },
            isOpen() { return open; }
        };
    }

    // ── 键位框 ──────────────────────────────────────────────
    // 录一个快捷键：框里是现在的键位（没设时是 placeholder），点一下进入「请按键」，下一次按键就是新的键位。
    // 按下的键怎么写成字符串由调用方的 parse(event) 定：返回字符串就录下它并退出，返回 null 表示这一下不算（只按了修饰键、不认的键），接着等。
    // 录键期间按键不往外传（不会触发页面上别的快捷键，也不会关掉所在的窗口）：
    //   单按 Esc 是「不录了」；单按 Tab / Shift+Tab 是「不录了，去下一个」；鼠标点到别处、窗口失去焦点也是不录了。
    // onRecord(value)：录到了一个键，框里已经显示它；调用方不认的话自己 setValue 改回去。
    // onFocusChange(active)：进入、退出录键时各调一次（桌面端要据此让壳放行或收回它拦着的键）。
    // onClear()：给了它，框右边在有键位时多一个清除钮。
    // 返回 { element, key, getValue, setValue, setInvalid, setDisabled, isRecording }；程序改值不触发回调。
    function createKeyRecorder(options) {
        const opts = options || {};
        let current = typeof opts.value === 'string' ? opts.value : '';
        let recording = false;

        const root = document.createElement('span');
        root.className = 'nk-keyrec';
        addClasses(root, opts.className);
        const key = document.createElement('button');
        key.type = 'button';
        key.className = 'nk-keyrec__key';
        const ariaLabel = translate(opts.ariaLabelKey, opts.ariaLabel);
        if (ariaLabel) key.setAttribute('aria-label', ariaLabel);
        if (opts.ariaLabelKey) key.setAttribute('data-i18n-aria', opts.ariaLabelKey);
        const text = document.createElement('span');
        text.className = 'nk-keyrec__text';
        key.appendChild(text);
        root.appendChild(key);

        let clear = null;
        if (typeof opts.onClear === 'function') {
            clear = document.createElement('button');
            clear.type = 'button';
            clear.className = 'nk-keyrec__clear';
            const clearLabel = translate(opts.clearLabelKey, opts.clearLabel);
            if (clearLabel) { clear.setAttribute('aria-label', clearLabel); clear.title = clearLabel; }
            if (opts.clearLabelKey) {
                clear.setAttribute('data-i18n-aria', opts.clearLabelKey);
                clear.setAttribute('data-i18n-title', opts.clearLabelKey);
            }
            clear.addEventListener('click', (event) => {
                event.stopPropagation();
                opts.onClear();
            });
            root.appendChild(clear);
        }

        const paint = () => {
            root.setAttribute('data-recording', recording ? 'true' : 'false');
            root.setAttribute('data-empty', current ? 'false' : 'true');
            key.setAttribute('aria-pressed', recording ? 'true' : 'false');
            if (recording) text.textContent = translate(opts.recordingTextKey, opts.recordingText || '…');
            else text.textContent = current || translate(opts.placeholderKey, opts.placeholder);
            if (clear) clear.hidden = !current || recording;
        };

        // 录到键的那一下，键还按着：松开时不能再被当成一次点击（空格松开会点按钮，又进入录键）
        const swallowNextKeyup = () => {
            const off = () => window.removeEventListener('keyup', onKeyup, true);
            const onKeyup = (event) => {
                off();
                event.preventDefault();
                event.stopPropagation();
            };
            window.addEventListener('keyup', onKeyup, true);
            setTimeout(off, 1500);
        };

        // 挂在 window 的捕获阶段：比页面上别的按键处理都早，录键期间它们一个键也收不到
        const onKeydown = (event) => {
            if (!recording) return;
            if (!root.isConnected) { stop(); return; }
            if (event.isComposing || event.keyCode === 229) return;
            const plain = !event.ctrlKey && !event.altKey && !event.metaKey;
            if ((event.key === 'Tab' || event.code === 'Tab') && plain) {
                // 留给浏览器去挪焦点
                stop();
                return;
            }
            event.preventDefault();
            event.stopPropagation();
            event.stopImmediatePropagation();
            // 按着回车进来的：回车还没松开时的连发不算
            if (event.repeat) return;
            if (event.key === 'Escape' && plain && !event.shiftKey) {
                stop();
                swallowNextKeyup();
                return;
            }
            let value = null;
            try { value = typeof opts.parse === 'function' ? opts.parse(event) : null; } catch (_) { value = null; }
            if (typeof value !== 'string' || !value) return;
            current = value;
            stop();
            swallowNextKeyup();
            if (typeof opts.onRecord === 'function') opts.onRecord(value);
        };
        const onLeave = () => stop();

        function start() {
            if (recording || key.disabled) return;
            recording = true;
            try { key.focus({ preventScroll: true }); } catch (_) {}
            window.addEventListener('keydown', onKeydown, true);
            window.addEventListener('blur', onLeave);
            paint();
            if (typeof opts.onFocusChange === 'function') opts.onFocusChange(true);
        }
        function stop() {
            if (!recording) return;
            recording = false;
            window.removeEventListener('keydown', onKeydown, true);
            window.removeEventListener('blur', onLeave);
            paint();
            if (typeof opts.onFocusChange === 'function') opts.onFocusChange(false);
        }

        key.addEventListener('click', (event) => {
            event.stopPropagation();
            if (recording) stop(); else start();
        });
        key.addEventListener('blur', onLeave);

        const setDisabled = (disabled) => {
            if (disabled) stop();
            key.disabled = !!disabled;
            if (clear) clear.disabled = !!disabled;
            root.setAttribute('aria-disabled', disabled ? 'true' : 'false');
        };
        setDisabled(!!opts.disabled);
        paint();
        return {
            element: root,
            key,
            getValue() { return current; },
            setValue(value) { current = typeof value === 'string' ? value : ''; paint(); },
            setInvalid(invalid) { root.classList.toggle('is-error', !!invalid); },
            setDisabled,
            isRecording() { return recording; }
        };
    }

    // ── 音量条 ──────────────────────────────────────────────
    // 只给人看、不能拖的一条：试麦时跟着声音大小走。set(percent, tone)：0 到 100；
    // tone：'idle'（没在测）/ 'waiting'（等声音）/ 'normal' / 'low'（太小）/ 'high'（偏大）/ 'clipping'（爆了）。
    // 返回 { element, set }。
    const METER_TONES = ['idle', 'waiting', 'normal', 'low', 'high', 'clipping'];
    function createMeter(options) {
        const opts = options || {};
        const root = document.createElement('span');
        root.className = 'nk-meter';
        addClasses(root, opts.className);
        root.setAttribute('role', 'meter');
        root.setAttribute('aria-valuemin', '0');
        root.setAttribute('aria-valuemax', '100');
        const ariaLabel = translate(opts.ariaLabelKey, opts.ariaLabel);
        if (ariaLabel) root.setAttribute('aria-label', ariaLabel);
        if (opts.ariaLabelKey) root.setAttribute('data-i18n-aria', opts.ariaLabelKey);
        const fill = document.createElement('i');
        fill.className = 'nk-meter__fill';
        fill.setAttribute('aria-hidden', 'true');
        root.appendChild(fill);
        const set = (percent, tone) => {
            const number = Number(percent);
            const level = Number.isFinite(number) ? Math.max(0, Math.min(100, number)) : 0;
            root.style.setProperty('--p', `${level}%`);
            root.style.setProperty('--p-inv', fillInverse(level));
            root.setAttribute('aria-valuenow', String(Math.round(level)));
            root.setAttribute('data-tone', METER_TONES.indexOf(tone) === -1 ? 'idle' : tone);
        };
        set(0, 'idle');
        return { element: root, set };
    }

    // ── 行内操作名高亮 ──────────────────────────────────────
    // 把引导/说明文案里用引号括起来的按钮名称（「检查并加载资源」、"Start enrollment"、「…」、“…”、«…»）
    // 安全地包成 <span class="nk-action-ref">，保留原 textContent 不变、不用 innerHTML、切换语言自动重标。
    const ACTION_REF_PATTERN = /(「[^」]{1,40}」|“[^”]{1,48}”|‘[^’]{1,48}’|«[^»]{1,48}»|"[^"\n]{1,48}")/g;
    function collectHighlightTextNodes(node, out) {
        for (let child = node.firstChild; child; child = child.nextSibling) {
            if (child.nodeType === 3) {
                out.push(child);
            } else if (child.nodeType === 1) {
                if (child.classList && child.classList.contains('nk-action-ref')) continue;
                const tag = child.tagName;
                if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'TEXTAREA' || tag === 'CODE' || tag === 'PRE') continue;
                collectHighlightTextNodes(child, out);
            }
        }
    }

    function highlightElementActionRefs(el) {
        if (!el || el.nodeType !== 1) return;
        const textNodes = [];
        collectHighlightTextNodes(el, textNodes);
        textNodes.forEach((textNode) => {
            const rawText = textNode.nodeValue || '';
            if (!rawText) return;
            ACTION_REF_PATTERN.lastIndex = 0;
            if (!ACTION_REF_PATTERN.test(rawText)) return;
            ACTION_REF_PATTERN.lastIndex = 0;
            const frag = document.createDocumentFragment();
            let lastIndex = 0;
            let match;
            while ((match = ACTION_REF_PATTERN.exec(rawText)) !== null) {
                if (match.index > lastIndex) {
                    frag.appendChild(document.createTextNode(rawText.slice(lastIndex, match.index)));
                }
                const token = match[0];
                const ref = document.createElement('span');
                ref.className = 'nk-action-ref';
                if (token.length >= 3) {
                    const openQ = document.createElement('span');
                    openQ.className = 'nk-action-ref__q';
                    openQ.textContent = token.slice(0, 1);
                    const label = document.createElement('span');
                    label.className = 'nk-action-ref__label';
                    label.textContent = token.slice(1, -1);
                    const closeQ = document.createElement('span');
                    closeQ.className = 'nk-action-ref__q';
                    closeQ.textContent = token.slice(-1);
                    ref.appendChild(openQ);
                    ref.appendChild(label);
                    ref.appendChild(closeQ);
                } else {
                    ref.textContent = token;
                }
                frag.appendChild(ref);
                lastIndex = match.index + token.length;
            }
            if (lastIndex < rawText.length) {
                frag.appendChild(document.createTextNode(rawText.slice(lastIndex)));
            }
            if (textNode.parentNode) {
                textNode.parentNode.replaceChild(frag, textNode);
            }
        });
    }

    function highlightActionRefs(root) {
        const scope = root && root.nodeType ? root : document;
        if (scope.nodeType === 1 && scope.hasAttribute && scope.hasAttribute('data-nk-highlight-refs')) {
            highlightElementActionRefs(scope);
        }
        if (typeof scope.querySelectorAll === 'function') {
            scope.querySelectorAll('[data-nk-highlight-refs]').forEach(highlightElementActionRefs);
        }
    }

    if (typeof document !== 'undefined') {
        const refreshActionRefs = () => highlightActionRefs(document);
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', refreshActionRefs, { once: true });
        } else {
            refreshActionRefs();
        }
        window.addEventListener('localechange', refreshActionRefs);
    }

    // ── 她在场的页面：状态胶囊、大方案卡、屏标题那一行、安静的文字入口、她和气泡 ──────────
    // 「一步一屏、她在旁边带路」那种页面的五个零件。样式在 neko-ui.css 的 9.5 节。
    // 文字都可以给 xxxKey（文案键），切语言时页面照常重画；也可以只给 xxx（现成的字）。

    function setText(node, key, fallback) {
        node.textContent = translate(key, fallback);
        if (key) node.setAttribute('data-i18n', key);
        else node.removeAttribute('data-i18n');
    }

    // 状态胶囊：这一屏只回答「现在是好的吗」。
    // kind：圆记号的样子。'ok' 点亮（好了）、'idle' 不点亮（存着，还不知道好不好）、'wait' 等用户做一件事、'error' 出了错。
    //       没测过的东西不要给 'ok'。
    // icon：圆记号里的图标名，不给时 ok 是对勾、别的是钥匙。
    // title / titleKey：那句大的状态。statusKind（'ok' | 'warn' | 'error' | ''）和 statusText / statusTextKey：小状态点和短句。
    // action：右端的动作，给一个现成的元素，或者 { label, labelKey, variant, onClick }（照 createButton 建）；不给或给 null 就没有。
    // stack: true：状态那句话长的时候用，大字一行，小状态点和短句另起一行、可以折行。
    // 返回 { element, update(同样的选项，只写要改的), action }。
    function createStatePill(options) {
        const root = document.createElement('section');
        root.className = 'nk-card nk-statepill';
        root.setAttribute('role', 'status');
        const seal = document.createElement('span');
        seal.className = 'nk-statepill__seal';
        seal.setAttribute('aria-hidden', 'true');
        const sep = document.createElement('span');
        sep.className = 'nk-statepill__sep';
        sep.setAttribute('aria-hidden', 'true');
        const title = document.createElement('span');
        title.className = 'nk-statepill__title';
        const status = document.createElement('span');
        status.className = 'nk-statepill__status';
        const dot = document.createElement('i');
        dot.className = 'nk-statepill__dot';
        dot.setAttribute('aria-hidden', 'true');
        const statusText = document.createElement('span');
        status.appendChild(dot);
        status.appendChild(statusText);
        const actionSlot = document.createElement('span');
        actionSlot.className = 'nk-statepill__action';
        root.appendChild(seal);
        root.appendChild(sep);
        root.appendChild(title);
        root.appendChild(status);
        root.appendChild(actionSlot);

        const api = { element: root, action: null, update };
        let sealIcon = '';
        function update(next) {
            const opts = next || {};
            if ('kind' in opts || 'icon' in opts) {
                const kind = opts.kind || root.getAttribute('data-kind') || 'ok';
                root.setAttribute('data-kind', kind);
                const name = opts.icon || (kind === 'ok' ? 'check' : 'key');
                if (name !== sealIcon) {
                    sealIcon = name;
                    seal.replaceChildren(icon(name));
                }
            }
            if ('title' in opts || 'titleKey' in opts) setText(title, opts.titleKey, opts.title);
            if ('stack' in opts) root.toggleAttribute('data-nk-stack', !!opts.stack);
            if ('statusKind' in opts) status.setAttribute('data-kind', opts.statusKind || '');
            if ('statusText' in opts || 'statusTextKey' in opts) {
                setText(statusText, opts.statusTextKey, opts.statusText);
                status.hidden = !statusText.textContent;
            }
            if ('action' in opts) {
                const action = opts.action;
                let node = null;
                if (action instanceof Node) node = action;
                else if (action) node = createButton({ label: action.label, labelKey: action.labelKey, variant: action.variant || 'secondary', onClick: action.onClick });
                actionSlot.replaceChildren();
                if (node) actionSlot.appendChild(node);
                api.action = node;
            }
            return api;
        }
        update(Object.assign({ kind: 'ok', statusKind: '', statusText: '' }, options || {}));
        addClasses(root, options && options.className);
        return api;
    }

    // 大方案卡：几条路里选一条。几张并排放进一个 class="nk-plancards" 的容器。
    // icon：图标名；title / titleKey：名字；hint / hintKey：下面一行小字。
    // current: true 表示现在走的就是这条路（卡片的选中态：主色的边、角上一颗星）；别的是入口。
    // 几张卡只是几个去处、不是几选一的页面，就都不给 current。小字会变的（一个数字）用 setHint 换。
    // 返回 { element, setCurrent(是不是), setHint(字, 文案键) }。
    function createPlanCard(options) {
        const opts = options || {};
        const root = document.createElement('button');
        root.type = 'button';
        root.className = 'nk-card nk-plancard';
        addClasses(root, opts.className);
        if (opts.id) root.id = opts.id;
        if (opts.icon) root.appendChild(icon(opts.icon, { entry: true }));
        const title = document.createElement('span');
        title.className = 'nk-plancard__title';
        setText(title, opts.titleKey, opts.title);
        const hint = document.createElement('span');
        hint.className = 'nk-plancard__hint';
        root.appendChild(title);
        root.appendChild(hint);
        const setHint = (text, key) => {
            setText(hint, key, text);
            hint.hidden = !hint.textContent;
        };
        const setCurrent = (value) => {
            if (value) root.setAttribute('aria-current', 'true');
            else root.removeAttribute('aria-current');
        };
        setHint(opts.hint, opts.hintKey);
        setCurrent(!!opts.current);
        if (typeof opts.onClick === 'function') root.addEventListener('click', opts.onClick);
        return { element: root, title, hint, setCurrent, setHint };
    }

    // 屏标题那一行：一步一屏的页面里每一屏最上面的一行。
    // title / titleKey：这一屏的名字；onBack：给了才有返回的圆钮（backLabel / backLabelKey 是它的读屏名字）。
    // extra：名字后面跟的东西（一个小标签），给现成的元素。
    // 返回 { element, back, title, setTitle(字, 文案键) }。
    function createScreenHead(options) {
        const opts = options || {};
        const root = document.createElement('div');
        root.className = 'nk-screenhead';
        addClasses(root, opts.className);
        let back = null;
        if (typeof opts.onBack === 'function') {
            back = document.createElement('button');
            back.type = 'button';
            back.className = 'nk-iconbtn nk-screenhead__back';
            const backLabel = translate(opts.backLabelKey, opts.backLabel);
            if (backLabel) back.setAttribute('aria-label', backLabel);
            if (opts.backLabelKey) back.setAttribute('data-i18n-aria', opts.backLabelKey);
            back.appendChild(icon('chev-left'));
            back.addEventListener('click', opts.onBack);
            root.appendChild(back);
        }
        const title = document.createElement('h2');
        title.className = 'nk-screenhead__title';
        setText(title, opts.titleKey, opts.title);
        root.appendChild(title);
        if (opts.extra instanceof Node) {
            const extra = document.createElement('span');
            extra.className = 'nk-screenhead__extra';
            extra.appendChild(opts.extra);
            root.appendChild(extra);
        }
        return { element: root, back, title, setTitle: (text, key) => setText(title, key, text) };
    }

    // 安静的文字入口：一般不用进去的地方（「进阶」）。一行带下划线的字加一个小箭头，是一颗按钮。一屏一两个。
    // label / labelKey：字；onClick：点了做什么。返回元素本身。
    // opensWindow：点了会打开另一个窗口（「打开事务所」）。字前面放开新窗口的图标，后面不再有小箭头。
    // 和页面标题、一颗按钮排在同一条上时用小号：className: 'nk-quietlink--sm'。
    function createQuietLink(options) {
        const opts = options || {};
        const root = document.createElement('button');
        root.type = 'button';
        root.className = 'nk-quietlink';
        addClasses(root, opts.className);
        if (opts.id) root.id = opts.id;
        const text = document.createElement('span');
        setText(text, opts.labelKey, opts.label);
        if (opts.opensWindow) root.append(icon('external'), text);
        else root.append(text, icon('chev-right'));
        if (typeof opts.onClick === 'function') root.addEventListener('click', opts.onClick);
        return root;
    }

    // 她和气泡：页面角落里的她，加一句她说的话。
    // 她的图从哪来只在这一处定：默认是内置形象包里的 Q 版待机图；那张图要跑过前端构建才有，
    // 拿不到时换成仓库里现成的那张，再拿不到就只出气泡、不留空白。要换成别的图改这里（或者 NekoUI.guideImage.src = '…'）。
    const guideImage = {
        src: '/static/pngtuber/yui-lolita/idle.png',
        fallbackSrc: '/static/icons/small_easter_egg.png'
    };
    // say / sayKey：一开始说的那句。她是 Q 版小人，气泡里的字用圆体。
    // compactQuery：一条媒体查询，比如 '(max-height: 620px)'；窗口小到满足它时只留气泡（一条横的，没有尾巴，贴在哪由页面摆）。
    // onPoke：给了，她就是一颗能点的按钮（pokeLabel / pokeLabelKey 是读屏名字）。
    // 返回 { element, bubble, image, pet, say(字, 文案键, 动作) }。
    // say() 换一句话，气泡重播一次进场；内容一样就什么都不做。「减少动效」下样式库不播。
    // 动作（可以不给）：{ label, labelKey, onClick }，那句话下面的一颗小按钮，她要带人去做一件事时用；不给就没有按钮。
    function createGuide(options) {
        const opts = options || {};
        const root = document.createElement('aside');
        root.className = 'nk-guide';
        addClasses(root, opts.className);
        root.setAttribute('data-nk-avatar', 'pngtuber');
        const bubble = document.createElement('div');
        bubble.className = 'nk-bubble nk-guide__bubble';
        bubble.setAttribute('aria-live', 'polite');
        const sayNode = document.createElement('span');
        sayNode.className = 'nk-guide__say';
        bubble.appendChild(sayNode);
        const actionNode = document.createElement('button');
        actionNode.type = 'button';
        actionNode.className = 'nk-btn nk-btn--tonal nk-btn--sm nk-guide__action';
        actionNode.hidden = true;
        let onAction = null;
        actionNode.addEventListener('click', () => { if (onAction) onAction(); });
        bubble.appendChild(actionNode);
        const pet = document.createElement(typeof opts.onPoke === 'function' ? 'button' : 'span');
        pet.className = 'nk-guide__pet';
        if (pet.tagName === 'BUTTON') {
            pet.type = 'button';
            const pokeLabel = translate(opts.pokeLabelKey, opts.pokeLabel);
            if (pokeLabel) pet.setAttribute('aria-label', pokeLabel);
            if (opts.pokeLabelKey) pet.setAttribute('data-i18n-aria', opts.pokeLabelKey);
            pet.addEventListener('click', opts.onPoke);
        }
        const image = document.createElement('img');
        image.alt = '';
        image.decoding = 'async';
        image.draggable = false;
        pet.appendChild(image);
        root.appendChild(bubble);
        root.appendChild(pet);

        const fallback = guideImage.fallbackSrc || '';
        image.addEventListener('error', () => {
            // 只退一次：回落的那张也拿不到（或者没有回落）时不再换，收成只有气泡
            if (fallback && image.getAttribute('src') !== fallback) {
                image.setAttribute('data-nk-fallback', '');   // 回落的那张四周透明边多，样式库按这个记号把它放大一点
                image.src = fallback;
            } else {
                root.setAttribute('data-nk-nopet', '');
            }
        });
        const setCompact = (value) => root.toggleAttribute('data-nk-compact', !!value);
        const fill = (text, key, action) => {
            setText(sayNode, key, text);
            onAction = action && typeof action.onClick === 'function' ? action.onClick : null;
            actionNode.hidden = !onAction;
            if (onAction) setText(actionNode, action.labelKey, action.label);
            bubble.toggleAttribute('data-nk-action', !!onAction);
            bubble.toggleAttribute('data-nk-empty', !sayNode.textContent);
        };
        let said = '';
        const say = (text, key, action) => {
            const next = JSON.stringify([translate(key, text), key || '', action ? [translate(action.labelKey, action.label), action.labelKey || ''] : '']);
            if (next === said) {
                // 同一句话：只换点了以后做什么，不重播进场
                if (action && typeof action.onClick === 'function') onAction = action.onClick;
                return;
            }
            said = next;
            fill(text, key, action);
            bubble.classList.remove('nk-surface-enter');
            void bubble.offsetWidth;
            if (!bubble.hasAttribute('data-nk-empty')) bubble.classList.add('nk-surface-enter');
        };
        if (guideImage.src) image.src = guideImage.src;
        else if (fallback) {
            image.setAttribute('data-nk-fallback', '');
            image.src = fallback;
        } else root.setAttribute('data-nk-nopet', '');
        if (opts.compactQuery && typeof window.matchMedia === 'function') {
            const media = window.matchMedia(opts.compactQuery);
            setCompact(media.matches);
            media.addEventListener('change', (event) => setCompact(event.matches));
        }
        fill(opts.say, opts.sayKey);
        said = JSON.stringify([translate(opts.sayKey, opts.say), opts.sayKey || '', '']);
        return { element: root, bubble, image, pet, say };
    }

    // 小胶囊标签（「一般不用改」那种）：只用来看，不能点。
    // label / labelKey：字。返回元素本身。
    function createChip(options) {
        const opts = options || {};
        const root = document.createElement('span');
        root.className = 'nk-chip';
        addClasses(root, opts.className);
        setText(root, opts.labelKey, opts.label);
        return root;
    }

    window.NekoUI = {
        usesStellarDialogs,
        icon,
        createSwitch,
        createStarSwitch,
        createCheck,
        fitChecks,
        fitTracks,
        createSlider,
        enhanceSlider,
        createVolume,
        createButton,
        createTrack,
        createSelect,
        createField,
        createTextArea,
        createDisclosure,
        createKeyRecorder,
        createMeter,
        createEars,
        createStatePill,
        createPlanCard,
        createScreenHead,
        createQuietLink,
        createGuide,
        guideImage,
        createChip,
        attachMarquee,
        scrollFade,
        attachScrollHint,
        floatMenu,
        updateScrollbars: floatbarKick,
        highlightActionRefs,
        flash,
        flashOff,
        cancelFlash,
        waitFlash,
        waitTransition,
        playLeave,
        leaveGhost,
        beginSwapLeave,
        clearSwapLeave,
        revealSwap,
        smoothSwap,
        smoothInlineSize
    };
})();
