/**
 * 她身边的菜单（「星辉」）：快捷面板 + 页面内的「设置」窗口。
 *
 * - 快捷面板：点四芒星圆钮打开，外壳仍是原来的设置弹窗（id、开合、定位都没变），
 *   里面换成喵能力和三行常用设置，下面一组磁贴，不再用鼠标悬停展开的多级菜单。
 *   喵能力那一行在 avatar-ui-menu-power.js。
 * - 「设置」窗口：其余设置按分区放在一个窗口里，左侧导航。
 *
 * 设置项的读写统一走读写层（frontend/app-shell/src/settings/app-settings-store.ts / window.NekoSettingsStore）：
 * - 快捷面板与页内「设置」窗口的所有开关均采用声明式控件（pillRow / switchRow / checkCell），
 *   读写与副作用全部收口到 NekoSettingsStore，并同步保留外层 id="${prefix}-toggle-${id}"
 *   （pillRow / switchRow 保持 role="switch"，checkCell 保持原生 checkbox 语义以免命中 neko-ui.js 旧勾选格动画钩子）
 *   与内层原生 <input type="checkbox" id="${prefix}-${id}" data-neko-setting="${key}"> 供教程与测试锚定；
 * - 和桌面端独立设置窗口共用同一套声明式控件与状态契约。
 *
 * 样式在 static/css/neko-avatar-menu.css。
 */
(function () {
    'use strict';

    if (typeof window === 'undefined' || window.NekoAvatarMenu) return;

    const SETTINGS_ROOT_ID = 'neko-settings-window';
    const POINTER_EVENTS = ['pointerdown', 'pointermove', 'pointerup', 'mousedown', 'mousemove', 'mouseup', 'touchstart', 'touchmove', 'touchend', 'wheel'];

    // ── 小工具 ──────────────────────────────────────────────

    function tr(key, fallback, params) {
        if (key && typeof window.t === 'function') {
            try {
                const text = window.t(key, params || {});
                if (text && text !== key) return text;
            } catch (_) {}
        }
        if (!params || typeof fallback !== 'string') return fallback;
        return fallback.replace(/\{\{(\w+)\}\}/g, (_, name) => (name in params ? String(params[name]) : ''));
    }

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined && text !== null) node.textContent = text;
        return node;
    }

    // 带多语言键的文字：切换语言时由 i18n 模块按 data-i18n 自动刷新
    function textNode(tag, className, key, fallback) {
        const node = el(tag, className, tr(key, fallback));
        if (key) node.setAttribute('data-i18n', key);
        return node;
    }

    // entry：按入口图标画（晴窗剪纸、星辉细线）。用在 22px 以上的入口上：快捷面板的磁贴、设置导航、设置里的卡片
    function icon(name, className, entry) {
        if (window.NekoIcons && typeof window.NekoIcons.create === 'function') {
            const options = {};
            if (className) options.className = className;
            if (entry) options.entry = true;
            return window.NekoIcons.create(name, options);
        }
        return el('span', className || '');
    }

    // ── 设置的读写 ──────────────────────────────────────────
    // 设置窗口里的行不直接碰 window 上的全局变量，读写都走读写层（frontend/app-shell/src/settings/app-settings-store.ts）。
    // 同一份界面在她所在的页面里是直接读写，在桌面端的独立设置窗口里是通过壳读写，区别只在读写层换一种来源。
    const store = () => window.NekoSettingsStore || null;
    const sget = (key) => (store() ? store().get(key) : undefined);
    const sdisplay = (key) => {
        const current = store();
        if (!current) return undefined;
        if (typeof current.getDisplayState === 'function') return current.getDisplayState(key).value;
        return current.get(key);
    };
    const spending = (key) => !!store() && typeof store().isPending === 'function' && store().isPending(key) === true;
    const sset = (key, value) => (store() ? store().set(key, value) : Promise.resolve({ ok: false }));
    const spreview = (key, value) => { if (store()) store().preview(key, value); };
    const savailable = (key) => !!store() && store().isAvailable(key);
    // 不是「改一个值」的事（恢复默认模型、登录、请壳打开一个页面）：来源提供了才能做
    const scanRun = (action) => !!store() && typeof store().canRun === 'function' && store().canRun(action) === true;
    const srun = (action, payload) => (scanRun(action) ? store().run(action, payload) : Promise.resolve({ ok: false }));

    // 给一行配上读写：opts.key 是读写层里的键。行自己已经写了 get / set 的（值要先换算一下的那几行）照它自己的
    function bound(opts) {
        if (!opts || !opts.key) return opts;
        const key = opts.key;
        const next = Object.assign({}, opts);
        if (typeof next.get !== 'function') next.get = () => sdisplay(key);
        if (typeof next.set !== 'function') next.set = (value) => sset(key, value);
        if (next.settlesLater === undefined && store()) next.settlesLater = store().settlesLater(key);
        return next;
    }

    // 这一行跟着读写层走：它管的键在别处变了（另一行改的、别的窗口改的、她自己改的），就重画。行不在页面上了就不再听
    function follow(node, keys) {
        const current = store();
        if (!current || !node || !keys || !keys.length) return node;
        // 行是先建好、紧接着才放进页面的：过了这一拍还不在页面上，就是窗口已经关了
        let placed = false;
        setTimeout(() => { placed = true; }, 0);
        const off = current.subscribe((detail) => {
            if (!node.isConnected) {
                if (placed) off();
                return;
            }
            if (detail && detail.key && keys.indexOf(detail.key) === -1) return;
            if (typeof node._nkSync === 'function') node._nkSync();
        });
        return node;
    }

    function onActivate(node, handler) {
        node.addEventListener('click', (event) => {
            event.stopPropagation();
            handler(event);
        });
        node.addEventListener('keydown', (event) => {
            if (event.key !== 'Enter' && event.key !== ' ') return;
            event.preventDefault();
            event.stopPropagation();
            handler(event);
        });
    }

    function getCharacterName() {
        return (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
    }

    // ── 声明式开关锚点与快捷行 ──────────────────────────────
    // 统一为 pillRow / switchRow / checkCell 补齐外层容器 id="${prefix}-toggle-${legacyId}"
    // 与内层原生 <input type="checkbox" id="${prefix}-${legacyId}" data-neko-setting="${key}">。
    // 快捷面板（preferAnchor=true）对同名锚点享有优先权（若设置窗先开着且占用了 id，先释放设置窗的 id 再由快捷面板接管）；
    // 设置窗在原持有者断开 DOM 后，下次 _nkSync() 会自动补领回锚点，全程保证文档内 0 重名 id。
    function bindControlAnchors(outer, input, opts, control) {
        if (!opts) return () => {};
        if (input && opts.key) {
            input.dataset.nekoSetting = opts.key;
        }
        if (input && opts.inverted !== undefined) {
            input.dataset.nekoInverted = opts.inverted ? 'true' : 'false';
        }
        const claimAnchors = () => {
            if (!opts.prefix || !opts.legacyId || typeof document === 'undefined' || typeof document.getElementById !== 'function') {
                return;
            }
            const outerId = `${opts.prefix}-toggle-${opts.legacyId}`;
            const inputId = `${opts.prefix}-${opts.legacyId}`;
            if (outer && outer.id !== outerId) {
                const existingOuter = document.getElementById(outerId);
                if (opts.preferAnchor === true) {
                    if (existingOuter && existingOuter !== outer) existingOuter.removeAttribute('id');
                    outer.id = outerId;
                } else if (!existingOuter || !existingOuter.isConnected) {
                    outer.id = outerId;
                }
            }
            if (input && input.id !== inputId) {
                const existingInput = document.getElementById(inputId);
                if (opts.preferAnchor === true) {
                    if (existingInput && existingInput !== input) existingInput.removeAttribute('id');
                    input.id = inputId;
                } else if (!existingInput || !existingInput.isConnected) {
                    input.id = inputId;
                }
            }
        };
        claimAnchors();
        // input.updateStyle 供 createSettingsPopupShowSync 等调用方在写入 input.checked 后刷新视觉/ARIA，
        // 绝不反调 opts.get() 覆写刚写入的 input.checked（避免覆盖 MMD 鼠标跟踪或无 store 回退值）；
        // 主动从 NekoSettingsStore 拉取刷新仍走 outer._nkSync。
        if (input && outer) {
            input.updateStyle = () => {
                const checked = input.checked === true;
                if (outer.getAttribute('role') === 'switch') {
                    outer.setAttribute('aria-checked', checked ? 'true' : 'false');
                }
                if (control && typeof control.setChecked === 'function') {
                    control.setChecked(checked);
                }
            };
        }
        return claimAnchors;
    }

    // 快捷面板里的开关行：行首图标 + 名字 + 右侧原生胶囊开关（NekoUI.createSwitch）。
    // 整行可点、可键盘切换，直接读写 NekoSettingsStore。
    function pillRow(options) {
        const opts = bound(options);
        const row = el('div', 'nk-toggle-row');
        applyTip(row, opts);
        row.setAttribute('role', 'switch');
        row.tabIndex = 0;
        const labelText = tr(opts.titleKey, opts.title);
        if (labelText) row.setAttribute('aria-label', labelText);
        if (opts.titleKey) row.setAttribute('data-i18n-aria', opts.titleKey);

        if (opts.icon) {
            row.appendChild(icon(opts.icon));
        }
        row.appendChild(textNode('span', 'nk-toggle-row__label', opts.titleKey, opts.title));

        const control = window.NekoUI.createSwitch({});
        control.input.removeAttribute('role');
        control.input.setAttribute('aria-hidden', 'true');
        control.input.tabIndex = -1;
        control.input.style.pointerEvents = 'none';
        row.appendChild(control.element);

        const syncDisabled = () => {
            const disabled = typeof opts.isDisabled === 'function' && opts.isDisabled();
            control.setDisabled(disabled);
            row.setAttribute('aria-disabled', disabled ? 'true' : 'false');
            row.tabIndex = disabled ? -1 : 0;
        };
        let claimAnchors = () => {};
        const sync = () => {
            claimAnchors();
            const on = !!opts.get();
            row.setAttribute('aria-checked', on ? 'true' : 'false');
            control.setChecked(on);
            syncDisabled();
            if (typeof opts.onSync === 'function') opts.onSync(row, control);
        };
        claimAnchors = bindControlAnchors(row, control.input, Object.assign({}, opts, { preferAnchor: true }), control);

        onActivate(row, () => {
            if (row.getAttribute('aria-disabled') === 'true') return;
            const next = !opts.get();
            const done = opts.set(next);
            if (opts.settlesLater) {
                row.setAttribute('aria-checked', next ? 'true' : 'false');
                control.setChecked(next);
                syncDisabled();
            } else {
                sync();
            }
            if (next && window.NekoUI && typeof window.NekoUI.flash === 'function') {
                window.NekoUI.flash(control.input);
            }
            if (done && typeof done.then === 'function') {
                done.then((result) => {
                    sync();
                    if (typeof opts.onSettled === 'function') opts.onSettled(result);
                }, () => {
                    sync();
                    if (typeof opts.onSettled === 'function') opts.onSettled({ ok: false });
                });
            }
            if (typeof opts.after === 'function') opts.after();
        });
        row._nkSync = sync;
        sync();
        if (opts.key) follow(row, [opts.key].concat(opts.watch || []));
        return row;
    }

    // 往里放一行；节点为空就跳过
    function put(parent, node) {
        if (node) parent.appendChild(node);
        return node;
    }

    // 一张卡里放小开关的那一块：几个勾选格排在一起，放在卡头下面、档位和滑块上面
    function checkGrid(card) {
        const grid = el('div', 'nk-checks');
        card.appendChild(grid);
        return grid;
    }

    // 跟着卡头总开关出现、收起的一块（带 nk-setreveal 类）。收起是 hidden（display: none），键盘和读屏都到不了。
    // 窗口开着、这张卡看得见的时候状态变了才播过渡（样式里 is-revealing 那几条）；刚建好、刚打开窗口、
    // 分区藏着、系统开了「减少动效」时直接到位。
    // 用户的鼠标或键盘焦点正停在这一块里时先不收（刚点过的东西不能在手底下消失，总纲 3.5），离开后再调 resync 收起
    function revealBlock(node, show, resync) {
        if (!node._nkRevealWatch) {
            node._nkRevealWatch = true;
            node._nkPointerIn = false;
            const settle = () => {
                if (!node._nkRevealDeferred) return;
                node._nkRevealDeferred = false;
                resync();
            };
            node.addEventListener('pointerenter', () => { node._nkPointerIn = true; });
            node.addEventListener('pointerleave', () => { node._nkPointerIn = false; settle(); });
            node.addEventListener('focusout', (event) => { if (!node.contains(event.relatedTarget)) settle(); });
        }
        if (!show && !node.hidden && (node._nkPointerIn || node.querySelector(':focus-visible'))) {
            node._nkRevealDeferred = true;
            return;
        }
        node._nkRevealDeferred = false;
        if (node.hidden === !show) return;
        const card = node.parentElement;
        const animate = node.isConnected && !!card && card.getClientRects().length > 0
            && !(typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
        const token = (node._nkRevealToken || 0) + 1;
        node._nkRevealToken = token;
        node.classList.toggle('is-revealing', animate);
        node.hidden = !show;
        // 说明的长短和档位线的步距要排出来才量得准：露出和收起时都重新对齐同卡档位线
        if (window.NekoUI) {
            if (show && typeof window.NekoUI.fitChecks === 'function') window.NekoUI.fitChecks(node);
            if (typeof window.NekoUI.fitTracks === 'function') window.NekoUI.fitTracks(node);
        }
        if (!animate) return;
        const done = () => { if (node._nkRevealToken === token) node.classList.remove('is-revealing'); };
        if (window.NekoUI && typeof window.NekoUI.waitTransition === 'function') {
            window.NekoUI.waitTransition(node, { property: 'height' }).then(done);
        } else {
            setTimeout(done, 600);
        }
    }

    // 小开关（勾选格）。opts 和 switchRow 一样：key（读写层里的键）或者自己写 get / set，titleKey/title、hintKey/hint、isDisabled、after
    // 外层 <label class="nk-check"> 不设 role="switch"（原生 checkbox 语义落在内层 input 上），
    // 避免命中 static/neko-ui.js 全局点击捕获里的旧勾选格兼容选择器 .nk-check[role="switch"] 导致爪印动画连播 2～3 次。
    function checkCell(options) {
        const opts = bound(options);
        const control = window.NekoUI.createCheck({
            titleKey: opts.titleKey, title: opts.title,
            hintKey: opts.hintKey, hint: opts.hint,
            onChange: (checked) => {
                const done = opts.set(checked);
                // settlesLater：值要等答复才变，勾选框已经按新值画了，但禁用态（如在途防重入）需立即同步，答复回来再全量对齐
                if (!opts.settlesLater) sync();
                else syncDisabled();
                if (done && typeof done.then === 'function') {
                    done.then((result) => {
                        sync();
                        if (typeof opts.onSettled === 'function') opts.onSettled(result);
                    }, () => {
                        sync();
                        if (typeof opts.onSettled === 'function') opts.onSettled({ ok: false });
                    });
                }
                if (typeof opts.after === 'function') opts.after();
            }
        });
        const cell = control.element;
        applyTip(cell, opts);
        const syncDisabled = () => {
            control.setDisabled(typeof opts.isDisabled === 'function' && opts.isDisabled());
        };
        let claimAnchors = () => {};
        const sync = () => {
            claimAnchors();
            const checked = !!opts.get();
            control.setChecked(checked);
            syncDisabled();
            if (typeof opts.onSync === 'function') opts.onSync(cell, control);
        };
        claimAnchors = bindControlAnchors(cell, control.input, opts, control);
        cell._nkSync = sync;
        sync();
        if (opts.key) follow(cell, [opts.key].concat(opts.watch || []));
        return cell;
    }

    // ── 「设置」窗口里的行 ──────────────────────────────────

    // 说明最多一行（设计规范 2.9）；说不完的细节用 tipKey 放进鼠标移上去的提示
    function applyTip(node, opts) {
        if (!opts || !opts.tipKey) return;
        const text = tr(opts.tipKey, opts.tip || '');
        if (!text) return;
        node.title = text;
        node.setAttribute('data-i18n-title', opts.tipKey);
    }

    function rowShell(className, opts) {
        const row = el('div', className);
        applyTip(row, opts);
        row.appendChild(textNode('span', 'nk-setrow__title', opts.titleKey, opts.title));
        if (opts.hintKey || opts.hint) {
            row.appendChild(textNode('span', 'nk-setrow__hint', opts.hintKey, opts.hint));
        }
        return row;
    }

    // 功能总开关：一整行，右边是胶囊开关。小开关不要用它，用上面的 checkCell
    function switchRow(options) {
        const opts = bound(options);
        const row = rowShell('nk-setrow nk-setrow--legacy', opts);
        row.setAttribute('role', 'switch');
        row.tabIndex = 0;
        row.setAttribute('aria-label', tr(opts.titleKey, opts.title));
        if (opts.titleKey) row.setAttribute('data-i18n-aria', opts.titleKey);
        // 右边那颗是通用开关组件；整行都能点，所以它自己不接收点击和键盘焦点（由行来代理）
        const control = window.NekoUI.createSwitch({});
        control.input.removeAttribute('role');
        control.input.setAttribute('aria-hidden', 'true');
        control.input.tabIndex = -1;
        control.input.style.pointerEvents = 'none';
        row.appendChild(control.element);

        const syncDisabled = () => {
            const disabled = typeof opts.isDisabled === 'function' && opts.isDisabled();
            control.setDisabled(disabled);
            row.setAttribute('aria-disabled', disabled ? 'true' : 'false');
            row.tabIndex = disabled ? -1 : 0;
        };
        let claimAnchors = () => {};
        const sync = () => {
            claimAnchors();
            const on = !!opts.get();
            row.setAttribute('aria-checked', on ? 'true' : 'false');
            control.setChecked(on);
            syncDisabled();
            if (typeof opts.onSync === 'function') opts.onSync(row, control);
        };
        claimAnchors = bindControlAnchors(row, control.input, opts, control);

        onActivate(row, () => {
            if (row.getAttribute('aria-disabled') === 'true') return;
            const next = !opts.get();
            const done = opts.set(next);
            if (opts.settlesLater) {
                // 这个值要等答复才变（贴边探身、通过壳读写的每一项）：先按新值画，并立即同步禁用态，答复回来再对齐（没成就画回去）
                row.setAttribute('aria-checked', next ? 'true' : 'false');
                control.setChecked(next);
                syncDisabled();
            } else {
                sync();
            }
            if (next && window.NekoUI && typeof window.NekoUI.flash === 'function') {
                window.NekoUI.flash(control.input);
            }
            if (done && typeof done.then === 'function') {
                done.then((result) => {
                    sync();
                    if (typeof opts.onSettled === 'function') opts.onSettled(result);
                }, () => {
                    sync();
                    if (typeof opts.onSettled === 'function') opts.onSettled({ ok: false });
                });
            }
            if (typeof opts.after === 'function') opts.after();
        });
        row._nkSync = sync;
        sync();
        if (opts.key) follow(row, [opts.key].concat(opts.watch || []));
        return row;
    }

    // 几档里选一档：名字在左，右边一条档位线（NekoUI.createTrack）。
    // 放不下时（俄语、西语的四档）档位线自己折到下一行、靠右，不会把左边的说明挤成一窄条。
    // opts.ordered === false：几个选项没有大小顺序（比如日间 / 夜间），线上不画「走过的一段」。
    function trackRow(options) {
        const opts = bound(options);
        const row = el('div', 'nk-setrow nk-setrow--track');
        const text = el('div', 'nk-setrow__text');
        text.appendChild(textNode('span', 'nk-setrow__title', opts.titleKey, opts.title));
        if (opts.hintKey || opts.hint) {
            text.appendChild(textNode('span', 'nk-setrow__hint', opts.hintKey, opts.hint));
        }
        row.appendChild(text);
        const ctl = el('div', 'nk-setrow__ctl');
        const custom = el('span', 'nk-setrow__value');
        const track = window.NekoUI.createTrack({
            options: opts.options,
            ordered: opts.ordered,
            ariaLabelKey: opts.titleKey, ariaLabel: opts.title,
            onChange: (value) => {
                const done = opts.set(value);
                // 值要等答复才变的：星已经停在新选的那一档，这时去读还是旧值，会把它弹回去；等答复回来再对齐（没成就回到原来那一档）
                if (!opts.settlesLater) sync();
                if (done && typeof done.then === 'function') done.then(sync, sync);
            }
        });
        const sync = () => {
            const current = opts.get();
            track.setValue(current);
            // 这一行现在不能改（另一项把它定死了）：整行变淡，档位线点不了、Tab 也进不去
            if (typeof opts.isDisabled === 'function') {
                const disabled = opts.isDisabled() === true;
                row.setAttribute('aria-disabled', disabled ? 'true' : 'false');
                ctl.inert = disabled;
            }
            // 值不在这几档里（在「进阶」里拖过滑条，或者她自己改过）：把实际的值写在线的左边
            const customText = !track.isPreset() && typeof opts.describeCustom === 'function' ? opts.describeCustom(current) : '';
            const nextText = customText || '';
            const nextDisplay = customText ? '' : 'none';
            const customChanged = custom.textContent !== nextText || custom.style.display !== nextDisplay;
            custom.textContent = nextText;
            custom.style.display = nextDisplay;
            if (customChanged && row.isConnected && window.NekoUI && typeof window.NekoUI.fitTracks === 'function') {
                window.NekoUI.fitTracks(row);
            }
        };
        ctl.appendChild(custom);
        ctl.appendChild(track.element);
        row.appendChild(ctl);
        row._nkSync = sync;
        sync();
        if (opts.key) follow(row, [opts.key].concat(opts.watch || []));
        return row;
    }

    // opts.preview：拖动途中让画面跟着变（不保存）。写 true 就用读写层的预览，也可以自己给一个函数
    function sliderRow(options) {
        const opts = bound(options);
        const row = rowShell('nk-setrow', opts);
        const ctl = el('div', 'nk-setrow__ctl');
        const value = el('span', 'nk-setrow__value');
        const format = typeof opts.format === 'function' ? opts.format : (v) => String(v);
        const preview = opts.preview === true && opts.key ? (current) => spreview(opts.key, current) : opts.preview;
        const control = window.NekoUI.createSlider({
            min: opts.min, max: opts.max, step: opts.step || 1,
            ariaLabelKey: opts.titleKey, ariaLabel: opts.title,
            onInput: (current) => {
                value.textContent = format(current);
                if (typeof preview === 'function') preview(current);
            },
            onChange: (current) => {
                const done = opts.set(current);
                // 值要等答复才变的：滑钮已经停在松手的位置，等答复回来再对齐（没成就回到原来的位置）
                if (!opts.settlesLater) sync();
                if (done && typeof done.then === 'function') done.then(sync, sync);
            }
        });
        const slider = control.input;
        const sync = () => {
            const current = Number(opts.get());
            // 存着的值可能在滑条默认范围之外（比如她自己把间隔调成了 5 秒），放宽范围如实显示，不改它
            slider.min = String(Math.min(opts.min, Number.isFinite(current) ? current : opts.min));
            slider.max = String(Math.max(opts.max, Number.isFinite(current) ? current : opts.max));
            // 存着的值不在格点上（比如 47 秒）：步长放到 1，免得浏览器把它吸到最近的格点显示成近似值
            const step = opts.step || 1;
            const onGrid = !Number.isFinite(current) || Math.abs((current - Number(slider.min)) / step - Math.round((current - Number(slider.min)) / step)) < 1e-9;
            slider.step = String(onGrid ? step : 1);
            if (Number.isFinite(current)) control.setValue(current);
            control.refresh();
            value.textContent = format(Number(slider.value));
        };
        slider.addEventListener('click', (event) => event.stopPropagation());
        ctl.appendChild(slider);
        ctl.appendChild(value);
        row.appendChild(ctl);
        row._nkSync = sync;
        sync();
        if (opts.key) follow(row, [opts.key].concat(opts.watch || []));
        return row;
    }

    // 音量：名字在左，右边是静音按钮、滑块、数值（NekoUI.createVolume）。opts.source 见 volumeSource()
    function volumeRow(opts) {
        const row = rowShell('nk-setrow', opts);
        const ctl = el('div', 'nk-setrow__ctl');
        const control = window.NekoUI.createVolume({
            source: opts.source,
            ariaLabelKey: opts.titleKey, ariaLabel: opts.title
        });
        control.value.classList.add('nk-setrow__value');
        ctl.appendChild(control.button);
        ctl.appendChild(control.slider);
        ctl.appendChild(control.value);
        row.appendChild(ctl);
        row._nkSync = control.sync;
        return row;
    }

    // 搜索会提前建好未打开的分区。只为控件取值的操作（如枚举设备）仍等到第一次进入该分区。
    function onFirstShow(section, load) {
        if (section && section._nkFirstShow) section._nkFirstShow.push(load);
        else load();
    }

    // 选项多的单选（设备、语言）：名字在左，右边一个下拉框（NekoUI.createSelect）。
    // opts.load()：返回选项数组，或者返回一个 Promise（设备要现查）；opts.get / opts.set 读写当前值
    function selectRow(options) {
        const opts = bound(options);
        const row = rowShell('nk-setrow', opts);
        const ctl = el('div', 'nk-setrow__ctl');
        const select = window.NekoUI.createSelect({
            options: [],
            ariaLabelKey: opts.titleKey, ariaLabel: opts.title,
            onChange: (value) => { opts.set(value); }
        });
        ctl.appendChild(select.element);
        row.appendChild(ctl);
        let loadSerial = 0;
        const sync = () => {
            const serial = ++loadSerial;
            Promise.resolve(opts.load()).then((items) => {
                // 窗口已经关了，或者又查了一次：这次的结果不要了
                if (serial !== loadSerial || !row.isConnected) return;
                select.setOptions(items);
                select.setValue(opts.get());
            }).catch(() => {});
        };
        onFirstShow(opts.section, () => {
            row._nkSync = sync;
            sync();
            if (opts.key) follow(row, [opts.key].concat(opts.watch || []));
        });
        return row;
    }

    function linkRow(opts) {
        const row = el('button', 'nk-setrow nk-setrow--link');
        row.type = 'button';
        row.appendChild(textNode('span', 'nk-setrow__title', opts.titleKey, opts.title));
        if (opts.hintKey || opts.hint) {
            row.appendChild(textNode('span', 'nk-setrow__hint', opts.hintKey, opts.hint));
        }
        const ctl = el('span', 'nk-setrow__ctl');
        ctl.appendChild(icon(opts.external === false ? 'chev-right' : 'external'));
        row.appendChild(ctl);
        onActivate(row, opts.onClick);
        return row;
    }

    // 一行右边带一个按钮：做一件事（恢复默认模型、登录），不是改一个值。
    // opts：titleKey / title、hintKey / hint；buttonKey / button 是按钮上的字；variant 是按钮的样子（默认 'secondary'，不可逆的事用 'danger'）；
    //       onClick() 可以返回 Promise，等它回来之前按钮不能再点；isDisabled()；watch 是读写层里哪些键变了要重画。
    // 返回的行上有 _nkSync()，和 _nkSetButton(key, fallback)（换按钮上的字，比如「登录」换成「退出登录」）
    function actionRow(options) {
        const opts = options || {};
        const row = rowShell('nk-setrow', opts);
        const ctl = el('div', 'nk-setrow__ctl');
        const button = window.NekoUI.createButton({
            variant: opts.variant || 'secondary', size: 'sm',
            labelKey: opts.buttonKey, label: opts.button
        });
        let busy = false;
        const sync = () => {
            button.disabled = busy || (typeof opts.isDisabled === 'function' && opts.isDisabled() === true);
        };
        onActivate(button, () => {
            if (button.disabled || typeof opts.onClick !== 'function') return;
            let done = null;
            try { done = opts.onClick(); } catch (_) {}
            if (!done || typeof done.then !== 'function') return;
            busy = true;
            sync();
            const settle = () => { busy = false; sync(); };
            done.then(settle, settle);
        });
        ctl.appendChild(button);
        row.appendChild(ctl);
        row._nkSync = sync;
        row._nkSetButton = (key, fallback) => {
            const text = button.querySelector('span');
            if (!text) return;
            text.textContent = tr(key, fallback);
            if (key) text.setAttribute('data-i18n', key);
            else text.removeAttribute('data-i18n');
        };
        sync();
        if (opts.watch && opts.watch.length) follow(row, opts.watch);
        return row;
    }

    // 一组设置一张卡。给了名字就有卡头；不给就是一张没有卡头的卡。
    // 这一组有总开关时不用卡头：把那一行开关加上 nk-setrow--head 放在最前面，它自己就是卡头。
    function groupCard(key, fallback) {
        const card = el('section', 'nk-groupcard');
        if (key || fallback) {
            const head = el('header', 'nk-groupcard__head');
            head.appendChild(textNode('h3', 'nk-groupcard__title', key, fallback));
            card.appendChild(head);
        }
        return card;
    }

    // 话题后面带的小动作（「连接账号」「进入」）：紧跟在名字后面的一个小图标，鼠标移上去说明它是干什么的。
    // 原来是一行小字，字号和名字不一样，怎么摆都对不齐
    function topicLink(key, fallback, hintKey, hint, onClick) {
        const link = el('button', 'nk-topic__link nk-topic__link--external');
        link.type = 'button';
        link.setAttribute('aria-label', tr(key, fallback));
        if (key) link.setAttribute('data-i18n-aria', key);
        link.title = tr(hintKey, hint) || tr(key, fallback);
        if (hintKey) link.setAttribute('data-i18n-title', hintKey);
        // 外面那一格整格都是「点一下开关这个话题」：链接自己的点击不能传出去
        link.addEventListener('pointerdown', (event) => event.stopPropagation());
        link.appendChild(icon('external', 'nk-topic__glyph nk-icon--xs'));
        onActivate(link, onClick);
        return link;
    }

    // ── 去别的页面 ──────────────────────────────────────────
    // 开哪个窗口、窗口名和尺寸这些规则都在旧菜单项的点击处理里，这里建一个不上页面的旧菜单项来触发它。

    function openMenuTarget(manager, item) {
        if (!manager || typeof manager._createMenuItem !== 'function') {
            if (!item) return;
            // 桌面端独立的设置窗口不许自己开新窗口：请壳在她的页面那边把它打开
            if (item.page && scanRun('openPage')) { void srun('openPage', item.page); return; }
            // 别的没有旧菜单项可以借的环境：直接开那个地址
            if (!item.url) return;
            const name = 'neko_' + String(item.id || 'page').replace(/-/g, '_');
            if (typeof window.openOrFocusWindow === 'function') window.openOrFocusWindow(item.url, name);
            else window.open(item.url, name);
            return;
        }
        manager._createMenuItem(item).click();
    }

    function openCharacterTarget(manager, item) {
        if (!manager || typeof manager._createSidePanelMenuItem !== 'function') return;
        manager._createSidePanelMenuItem(item).click();
    }

    const MENU_TARGETS = {
        // page：这个页面在壳那边的名字（srun('openPage', 名字)），独立的设置窗口里靠它打开
        memory: { id: 'memory', labelKey: 'settings.menu.memoryBrowser', label: '记忆浏览', action: 'navigate', url: '/memory_browser', page: 'memory' },
        apiKeys: { id: 'api-keys', labelKey: 'settings.menu.apiKeys', label: 'AI 服务', action: 'navigate', url: '/api_key', page: 'apiKeys' },
        voiceIdentity: { id: 'voice-identity', labelKey: 'settings.menu.voiceIdentity', label: '声纹身份', action: 'navigate', url: '/voice_identity', page: 'voiceIdentity' },
        themePackages: { id: 'theme-packages', labelKey: 'themePackages.title', label: '主题包', action: 'navigate', url: '/settings/theme-packages' }
    };

    function openPower(manager, prefix) {
        const agentButton = window.nekoAgentButton;
        if (agentButton && typeof agentButton.handleClick === 'function' && agentButton.handleClick(null, prefix, manager)) {
            return;
        }
        // 独立窗口开不了（教程进行中，或个别平台要先在本页拿到屏幕共享）：退回页面里的小面板
        const popup = document.getElementById(`${prefix}-popup-agent`);
        if (popup && manager && typeof manager.showPopup === 'function') {
            manager.showPopup('agent', popup);
        }
    }

    // ── 快捷面板 ────────────────────────────────────────────

    function buildThemeButton() {
        const button = el('button', 'nk-iconbtn nk-iconbtn--sm nk-quick__theme');
        button.type = 'button';
        const label = tr('avatarMenu.quick.theme', '切换日间 / 夜间');
        button.title = label;
        button.setAttribute('aria-label', label);
        button.setAttribute('data-i18n-title', 'avatarMenu.quick.theme');
        button.setAttribute('data-i18n-aria', 'avatarMenu.quick.theme');
        const sync = () => {
            const dark = !!(window.nekoTheme && window.nekoTheme.isDark());
            // 显示「点了会变成什么」：夜间时是太阳，日间时是月亮
            button.replaceChildren(icon(dark ? 'sun' : 'moon'));
            button.setAttribute('aria-pressed', 'false');
        };
        onActivate(button, () => {
            if (window.nekoTheme && typeof window.nekoTheme.toggle === 'function') {
                window.nekoTheme.toggle();
            }
            sync();
        });
        button._nkSync = sync;
        sync();
        return button;
    }

    // 两条对称的音量：她的声音（voice）和系统音效（sfx），读写口在播放模块（window.appVolume）。
    // 快捷面板、设置窗口、语音面板里的音量条都接在它上面，谁改了别处跟着变。
    function volumeSource(name) {
        const channel = window.appVolume && window.appVolume[name];
        if (channel) return channel;
        // 没有播放模块的环境（桌面端独立的设置窗口）：音量和静音走读写层里的键，拖动途中的预览也交给它
        const [volumeKey, mutedKey, max, base] = name === 'voice'
            ? ['speakerVolume', 'speakerMuted', 200, 100]
            : ['sfxVolume', 'sfxMuted', 100, 100];
        if (savailable(volumeKey)) {
            return {
                max, base,
                get: () => Number(sget(volumeKey)),
                preview: (next) => spreview(volumeKey, next),
                commit: (next) => { void sset(volumeKey, next); },
                isMuted: () => sget(mutedKey) === true,
                setMuted: (next) => { void sset(mutedKey, next === true); },
                // 值变了（写入有了答复、别处改的）通知音量控件重画；控件不在页面上了它自己会退订
                subscribe: (listener) => store().subscribe((detail) => {
                    if (!detail || !detail.key || detail.key === volumeKey || detail.key === mutedKey) listener(true);
                })
            };
        }
        // 读写层里也没有这一项：给一个只在本页有效的空壳，界面照常建
        let volume = 100;
        let muted = false;
        return {
            max: 100,
            get: () => volume,
            preview: (next) => { volume = next; },
            commit: (next) => { volume = next; },
            isMuted: () => muted,
            setMuted: (next) => { muted = next === true; }
        };
    }

    function buildVolumeRow() {
        const row = el('div', 'nk-pillrow');
        const control = window.NekoUI.createVolume({
            source: volumeSource('voice'),
            ariaLabelKey: 'speaker.volumeLabel', ariaLabel: '她的音量'
        });
        // 行首的喇叭就是静音按钮（别的行行首只是图标）；这一行窄，数值放在滑块的悬停提示里
        row.appendChild(control.button);
        row.appendChild(textNode('span', 'nk-pillrow__label', 'speaker.volumeLabel', '她的音量'));
        const ctl = el('span', 'nk-pillrow__ctl');
        ctl.appendChild(control.slider);
        row.appendChild(ctl);
        row._nkSync = control.sync;
        return row;
    }

    function buildTile(prefix, anchorId, iconName, key, fallback, onClick) {
        const tile = el('button', 'nk-tile');
        tile.type = 'button';
        // 「记忆」「AI 服务」沿用旧菜单项的 id，新手教程按 id 找入口
        if (anchorId) tile.id = `${prefix}-menu-${anchorId}`;
        tile.setAttribute('data-neko-avatar-popup-action', 'settings-menu');
        tile.appendChild(icon(iconName, '', true));
        tile.appendChild(textNode('span', '', key, fallback));
        onActivate(tile, onClick);
        return tile;
    }

    function buildQuickPanel(manager, prefix, popup) {
        const root = el('div', 'nk nk-quick');
        root.setAttribute('data-nk-quick', prefix);

        // 头部：她的名字 + 昼夜切换
        const head = el('div', 'nk-quick__head');
        const who = el('div', 'nk-quick__who');
        const name = el('div', 'nk-quick__name');
        const nameText = el('span', '', getCharacterName());
        name.appendChild(el('i', 'nk-star nk-star--mark'));   // 当记号用的星：颜色和那一圈细边由样式库管
        name.appendChild(nameText);
        who.appendChild(name);
        head.appendChild(who);
        const themeButton = buildThemeButton();
        head.appendChild(themeButton);
        root.appendChild(head);

        // 喵能力在最上面（设置里可以把它收起来），下面三行常用设置
        const rows = el('div', 'nk-quick__rows');
        if (typeof window.NekoAvatarMenu.buildPowerRow === 'function') {
            rows.appendChild(window.NekoAvatarMenu.buildPowerRow({ prefix, popup, open: () => openPower(manager, prefix) }));
        }
        const proactiveChatRow = pillRow({
            prefix, legacyId: 'proactive-chat',
            key: 'proactiveChatEnabled',
            icon: 'chat',
            titleKey: 'settings.toggles.proactiveChat', title: '主动搭话',
            tipKey: 'avatarMenu.settings.chat.proactiveHint'
        });
        rows.appendChild(proactiveChatRow);
        // 「看屏幕」和原来的「隐私模式」是同一个设置（proactiveVisionEnabled），只是不再反着显示：开 = 她可以主动看
        const proactiveVisionRow = pillRow({
            prefix, legacyId: 'proactive-vision',
            key: 'proactiveVisionEnabled',
            inverted: false,
            icon: 'eye',
            titleKey: 'avatarMenu.quick.screenWatch', title: '看屏幕',
            tipKey: 'avatarMenu.quick.screenWatchHint'
        });
        rows.appendChild(proactiveVisionRow);
        const volumeRow = buildVolumeRow();
        rows.appendChild(volumeRow);
        root.appendChild(rows);

        const divider = el('div', 'nk-divider');
        divider.appendChild(el('i', 'nk-star'));
        root.appendChild(divider);

        // 磁贴：去别的地方。角色、外观在「设置」里面
        const tiles = el('div', 'nk-quick__tiles');
        tiles.appendChild(buildTile(prefix, 'memory', 'book', 'avatarMenu.quick.tiles.memory', '记忆',
            () => openMenuTarget(manager, MENU_TARGETS.memory)));
        tiles.appendChild(buildTile(prefix, 'api-keys', 'signal', 'avatarMenu.quick.tiles.aiService', 'AI 服务',
            () => openMenuTarget(manager, MENU_TARGETS.apiKeys)));
        tiles.appendChild(buildTile(prefix, 'all-settings', 'gear', 'avatarMenu.quick.tiles.settings', '设置',
            () => openSettings(manager, prefix, 'chat')));
        root.appendChild(tiles);
        // Optional rehearsal, independent of both the three tiles and guide resets.
        if (window.NekoTutorialEncounter) {
            const preview = textNode('button', 'nk-btn nk-btn--secondary nk-btn--sm nk-quick__encounter',
                'tutorialEncounter.entry', '教程小剧场 · 雨还没停？');
            preview.type = 'button';
            onActivate(preview, () => {
                manager?.closePopupById?.('settings');
                window.NekoTutorialEncounter.open();
            });
            root.appendChild(preview);
        }

        // 顶边一对猫耳。它伸在面板外面，所以面板自己不再裁切：窗口太矮装不下时，滚动的是里面这一层
        popup.appendChild(window.NekoUI.createEars());
        popup.appendChild(root);
        // 装不下时，底部提示下面还有
        window.NekoUI.attachScrollHint(root);

        // 每次打开面板前按实际值刷新（名字、昼夜、开关、音量可能在别处变了）
        popup._nkQuickSync = () => {
            nameText.textContent = getCharacterName();
            themeButton._nkSync();
            proactiveChatRow._nkSync();
            proactiveVisionRow._nkSync();
            volumeRow._nkSync();
        };
        return root;
    }

    window.addEventListener('neko-avatar-popup-opening', (event) => {
        const detail = event && event.detail;
        if (!detail || detail.buttonId !== 'settings' || !detail.popupId) return;
        const popup = document.getElementById(detail.popupId);
        if (popup && typeof popup._nkQuickSync === 'function') popup._nkQuickSync();
    });

    // ── 「设置」窗口的各个分区 ──────────────────────────────

    const PROACTIVE_FREQUENCY = { low: 60, high: 10 };

    function defaultProactiveInterval() {
        const value = window.appConst && Number(window.appConst.DEFAULT_PROACTIVE_CHAT_INTERVAL);
        return Number.isFinite(value) && value > 0 ? value : 15;
    }

    // 她可以聊的话题：读写层里的键、名字。她所在的页面里用的是旧的话题勾选项（window.CHAT_MODE_CONFIG），这份只在没有它时用
    const TOPICS = [
        ['proactiveVisionChatEnabled', 'settings.toggles.proactiveVisionChat', '屏幕分享'],
        ['proactiveNewsChatEnabled', 'settings.toggles.proactiveNewsChat', '新闻网站'],
        ['proactiveCommunityChatEnabled', 'settings.toggles.proactiveCommunityChat', '喵宇宙'],
        ['proactiveVideoChatEnabled', 'settings.toggles.proactiveVideoChat', '视频网站'],
        ['proactivePersonalChatEnabled', 'settings.toggles.proactivePersonalChat', '个人动态'],
        ['proactiveMusicEnabled', 'settings.toggles.proactiveMusicChat', '音乐推荐'],
        ['proactiveMemeEnabled', 'settings.toggles.proactiveMemeChat', '表情包分享'],
        ['proactiveTheaterInviteEnabled', 'settings.toggles.proactiveTheaterInviteChat', '小剧场']
    ];

    function secondsText(value) {
        return tr('avatarMenu.settings.seconds', '{{count}} 秒', { count: value });
    }

    function buildChatSection(manager, prefix, pane) {
        // 第一组：主动搭话。总开关就是卡头；下面两项只在它开着时起作用，关着时变淡（仍然能调，方便先配好再开）
        const proactive = groupCard();
        const syncProactive = () => {
            proactive.setAttribute('data-nk-off', sdisplay('proactiveChatEnabled') === true ? 'false' : 'true');
        };
        const master = switchRow({
            prefix, legacyId: 'proactive-chat',
            key: 'proactiveChatEnabled',
            titleKey: 'settings.toggles.proactiveChat', title: '主动搭话',
            hintKey: 'avatarMenu.settings.chat.proactiveHint', hint: '你不说话的时候，她会自己找话题',
            after: syncProactive
        });
        // 别处把它开了、关了（快捷面板、别的窗口、她自己），这张卡跟着变淡变亮
        const masterSync = master._nkSync;
        master._nkSync = () => { masterSync(); syncProactive(); };
        master.classList.add('nk-setrow--head');
        proactive.appendChild(master);
        syncProactive();
        pane.appendChild(proactive);
        const middle = defaultProactiveInterval();
        proactive.appendChild(trackRow({
            titleKey: 'avatarMenu.settings.chat.frequency', title: '搭话频率',
            hintKey: 'avatarMenu.settings.chat.frequencyHint', hint: '她隔多久来找你一次',
            options: [
                { value: PROACTIVE_FREQUENCY.low, labelKey: 'avatarMenu.settings.chat.freqLow', label: '少' },
                { value: middle, labelKey: 'avatarMenu.settings.chat.freqMid', label: '适中' },
                { value: PROACTIVE_FREQUENCY.high, labelKey: 'avatarMenu.settings.chat.freqHigh', label: '多' }
            ],
            key: 'proactiveChatInterval',
            describeCustom: (value) => (Number.isFinite(value) ? secondsText(value) : '')
        }));

        // 话题：几列文字，开着的前面是一个肉垫。旧的勾选项只换外观，读写还是它自己的
        const topicsRow = rowShell('nk-setrow nk-setrow--stack', {
            titleKey: 'avatarMenu.settings.chat.topics', title: '她可以聊这些',
            hintKey: 'avatarMenu.settings.chat.topicsHint', hint: '也可以直接跟她说「别聊新闻了」'
        });
        const topics = el('div', 'nk-setrow__ctl nk-topics');
        if (Array.isArray(window.CHAT_MODE_CONFIG) && typeof window.createChatModeToggle === 'function') {
            window.CHAT_MODE_CONFIG.forEach((config) => {
                const chip = window.createChatModeToggle({
                    checkboxId: `${prefix}-proactive-${config.mode}-chat`,
                    labelKey: config.labelKey,
                    tooltipKey: config.tooltipKey,
                    globalVarName: config.globalVarName
                });
                chip.classList.add('nk-topic');
                const mark = chip.querySelector('.chat-mode-indicator');
                if (mark) mark.classList.add('nk-pawmark');
                // 「小剧场」自带一个「进入」；「个人动态」要先连接账号才聊得起来，入口就跟在它后面（原来单独占一行）
                const enter = chip.querySelector('.theater-market-enter');
                if (enter) {
                    enter.classList.add('nk-topic__link');
                    // 它的文字由多语言模块管，样式里把字藏起来只留箭头；说明放进悬停提示
                    enter.title = tr('theater.marketEnter', enter.textContent || '');
                    enter.setAttribute('data-i18n-title', 'theater.marketEnter');
                    // 箭头是登记表的 chev-right。多语言模块刷新时会整个改写带 data-i18n 那个元素的文字，
                    // 所以把字挪进里面一个 span（键跟着挪过去），图标放在它旁边，刷新时不会被冲掉
                    if (enter.hasAttribute('data-i18n')) {
                        const words = el('span', 'nk-topic__words', enter.textContent);
                        words.setAttribute('data-i18n', enter.getAttribute('data-i18n'));
                        enter.removeAttribute('data-i18n');
                        enter.textContent = '';
                        enter.appendChild(words);
                    }
                    enter.appendChild(icon('chev-right', 'nk-topic__glyph nk-icon--xs'));
                }
                if (config.mode === 'personal') {
                    chip.appendChild(topicLink(
                        'avatarMenu.settings.chat.credentialsLink', '连接账号',
                        'avatarMenu.settings.chat.credentialsHint', '连接你在各平台的账号，她才能聊你的个人动态。',
                        () => {
                            if (typeof window.openOrFocusWindow === 'function') {
                                window.openOrFocusWindow('/api/auth/page', 'neko_auth-page');
                            } else {
                                window.open('/api/auth/page', 'neko_auth-page');
                            }
                        }
                    ));
                }
                topics.appendChild(chip);
            });
        } else {
            // 独立的设置窗口里没有旧的话题勾选项：按读写层里的键各建一格
            topics.classList.add('nk-checks');
            TOPICS.forEach(([key, labelKey, label]) => {
                const cell = checkCell({ key, titleKey: labelKey, title: label });
                // 「个人动态」要先连接账号才聊得起来。独立窗口不许自己开页面，入口改成请壳去开
                if (key === 'proactivePersonalChatEnabled' && scanRun('openPage')) {
                    cell.appendChild(topicLink(
                        'avatarMenu.settings.chat.credentialsLink', '连接账号',
                        'avatarMenu.settings.chat.credentialsHint', '连接你在各平台的账号，她才能聊你的个人动态。',
                        () => { void srun('openPage', 'auth'); }
                    ));
                }
                topics.appendChild(cell);
            });
        }
        topicsRow.appendChild(topics);
        proactive.appendChild(topicsRow);

        const reply = groupCard('avatarMenu.settings.chat.replyGroup', '回复');
        pane.appendChild(reply);
        // 「回复长度」其实是文字回复的护栏上限，在「进阶」里；这里只留两个日常会动的小开关
        const replyChecks = checkGrid(reply);
        replyChecks.appendChild(checkCell({
            prefix, legacyId: 'focus-mode',
            key: 'allowInterrupt',
            inverted: true,
            titleKey: 'settings.toggles.allowInterrupt', title: '允许打断',
            hintKey: 'avatarMenu.settings.chat.interruptHint', hint: '你一开口，她就停下来听'
        }));
        replyChecks.appendChild(checkCell({
            prefix, legacyId: 'merge-messages',
            key: 'mergeMessagesEnabled',
            titleKey: 'settings.toggles.mergeMessages', title: '合并消息',
            hintKey: 'avatarMenu.settings.advanced.mergeHint', hint: '连着说的几句并成一个气泡'
        }));

        buildChatWindowCard(pane);
    }

    // 聊天窗口（桌面端）：那个窗口是壳的，形态和「回车后收起」存在壳里，只有通过壳读写时才有这张卡
    function buildChatWindowCard(pane) {
        const hasMode = savailable('chatSurfaceMode');
        const hasCollapse = savailable('chatAutoCollapseOnEnter');
        if (!hasMode && !hasCollapse) return;
        const card = groupCard('avatarMenu.settings.chat.windowGroup', '聊天窗口');
        pane.appendChild(card);
        if (hasCollapse) {
            checkGrid(card).appendChild(checkCell({
                key: 'chatAutoCollapseOnEnter',
                titleKey: 'avatarMenu.settings.chat.collapseOnEnter', title: '回车发送后自动收起',
                hintKey: 'avatarMenu.settings.chat.collapseOnEnterHint', hint: '消息发出去以后，聊天窗口自己收起来'
            }));
        }
        if (hasMode) {
            card.appendChild(trackRow({
                key: 'chatSurfaceMode', ordered: false,
                titleKey: 'avatarMenu.settings.chat.surfaceMode', title: '聊天窗口形态',
                hintKey: 'avatarMenu.settings.chat.surfaceModeHint', hint: '紧凑是一条聊天条，完整是整个聊天窗口',
                options: [
                    { value: 'compact', labelKey: 'avatarMenu.settings.chat.surfaceCompact', label: '紧凑' },
                    { value: 'full', labelKey: 'avatarMenu.settings.chat.surfaceFull', label: '完整' }
                ]
            }));
        }
    }

    // 文字回复的长度上限（护栏）：几档里选一档；值不在这几档里时把实际的数写在线的左边
    function replyLimitRow() {
        return trackRow({
            titleKey: 'settings.toggles.textGuardMaxLength', title: '回复长度上限',
            hintKey: 'settings.toggles.textGuardNote', hint: '仅对文本回复有效，不影响语音对话',
            options: [
                { value: 200, labelKey: 'avatarMenu.settings.chat.lenShort', label: '简短' },
                { value: 300, labelKey: 'avatarMenu.settings.chat.lenMid', label: '适中' },
                { value: 600, labelKey: 'avatarMenu.settings.chat.lenLong', label: '详细' },
                { value: 0, labelKey: 'settings.toggles.unlimited', label: '无限制' }
            ],
            key: 'textGuardMaxLength',
            describeCustom: (value) => (Number.isFinite(value) ? `${value} ${tr('settings.toggles.tokens', 'tokens')}` : '')
        });
    }

    // ── 「语音」分区 ────────────────────────────────────────
    // 和她身边语音面板里的是同一份设置：读写都走页面上现成的入口（桌面端的设置页用的也是这几个），
    // 两边谁改了，另一边下次打开时就是新的值。
    //   这些都收在读写层里了（设备、音量、空间音频、降噪、独立语音识别这几项各一个键）；
    //   两条音量的滑块另外接在 window.appVolume 上，拖动途中的预览、静音都由它管

    // listKey：读写层里的设备名单（[{ id, label }]）。桌面端独立的设置窗口里，设备是她所在的页面查到的那一份，
    // 壳一起带过来；这个窗口自己去查，得到的是它自己权限下的结果，和她实际能用的对不上。没有这份名单才现查
    function listAudioDevices(kind, listKey, defaultKey, defaultLabel, labelKey, labelFallback) {
        const items = [{ value: '', labelKey: defaultKey, label: defaultLabel }];
        let index = 0;
        const add = (id, label) => {
            // 系统自己的「默认」「通讯」那两条和上面的「系统默认」是一回事，不重复列
            if (!id || id === 'default' || id === 'communications') return;
            index += 1;
            // 没给过麦克风权限时浏览器不给设备名：用「麦克风 1」这样的编号顶上
            items.push({ value: id, label: label || tr(labelKey, labelFallback, { index }) });
        };
        if (savailable(listKey)) {
            const known = sget(listKey);
            (Array.isArray(known) ? known : []).forEach((device) => { if (device) add(device.id, device.label); });
            return Promise.resolve(items);
        }
        const media = navigator.mediaDevices;
        if (!media || typeof media.enumerateDevices !== 'function') return Promise.resolve(items);
        return media.enumerateDevices().then((devices) => {
            devices.forEach((device) => {
                if (device && device.kind === kind) add(device.deviceId, device.label);
            });
            return items;
        }).catch(() => items);
    }

    // 独立语音识别那张卡要看的几样状态（读写层里的只读项）。没查到的按能用处理
    function asrState() { return sget('asrState') || {}; }
    // 免费线路自带识别，用不上这几项。明确是 false 才算「不能用」
    function independentAsrUnavailable() { return asrState().supported === false; }

    // 通话（桌面端）：开语音时要不要顺手把屏幕共享给她。这一项存在壳里，只有通过壳读写时才有这张卡
    function buildVoiceCallCard(pane) {
        if (!savailable('voiceAutoScreen')) return;
        const card = groupCard('avatarMenu.settings.voice.callGroup', '通话');
        pane.appendChild(card);
        checkGrid(card).appendChild(checkCell({
            key: 'voiceAutoScreen',
            titleKey: 'avatarMenu.settings.voice.autoScreen', title: '语音时自动共享屏幕',
            hintKey: 'avatarMenu.settings.voice.autoScreenHint', hint: '开始语音后，自动把当前屏幕共享给她'
        }));
    }

    // ── 试麦 ────────────────────────────────────────────────
    // 只在桌面端独立的设置窗口里有：麦克风在她的页面里，这里是请壳让她的页面采样，再把音量一拍一拍取回来。
    // 一轮 15 秒，到时自己停。节奏和各种结束的情形照壳原来那页（lanlan_frd 的 settings.js）：
    //   - 开始以后立刻取一次，之后每 80 毫秒一次；上一次还没回来就不再发
    //   - failed（她的页面重建采样失败）：按失败结束，并告诉壳停
    //   - noSession（她那边这一轮已经不在了）：正常结束，不用再告诉壳停
    //   - unavailable（一时没答复）：先显示「正在重试」，连着 1.5 秒没有有效的采样就按失败结束
    //   - 换到别的分区、关掉窗口：告诉壳停
    const MIC_TEST_MS = 15000;
    const MIC_TEST_TICK_MS = 80;
    const MIC_TEST_STALE_MS = 1500;
    const MIC_TEST_TONES = ['waiting', 'normal', 'low', 'high', 'clipping'];
    const MIC_TEST_HINTS = {
        idle: ['avatarMenu.settings.voice.micTestHint', '说几句话，看音量条动不动；15 秒后自己停'],
        waiting: ['avatarMenu.settings.voice.micTestListening', '正在听，说几句话试试'],
        normal: ['avatarMenu.settings.voice.micTestNormal', '音量正常'],
        low: ['avatarMenu.settings.voice.micTestLow', '声音偏小，可以把麦克风增益调高一点'],
        high: ['avatarMenu.settings.voice.micTestHigh', '声音偏大，可以把麦克风增益调低一点'],
        clipping: ['avatarMenu.settings.voice.micTestClipping', '声音太大，已经破音了，请把麦克风增益调低'],
        retrying: ['avatarMenu.settings.voice.micTestRetrying', '暂时读不到音量，正在重试'],
        failed: ['avatarMenu.settings.voice.micTestFailed', '没能打开麦克风，检查一下设备和权限']
    };

    function micTestRow() {
        // 「怎么试」那句话平时放在鼠标提示里：同一张卡里别的行（她的音量、麦克风增益）都没有说明，这一行不单独多出一句。
        // 说明那个位置留给测的时候的状态（正在听、偏小、偏大、失败），没在测、上一轮也没失败时藏起来
        const row = rowShell('nk-setrow nk-setrow--mictest', {
            titleKey: 'avatarMenu.settings.voice.micTest', title: '试麦',
            hintKey: MIC_TEST_HINTS.idle[0], hint: MIC_TEST_HINTS.idle[1],
            tipKey: MIC_TEST_HINTS.idle[0], tip: MIC_TEST_HINTS.idle[1]
        });
        const hint = row.querySelector('.nk-setrow__hint');
        hint.hidden = true;
        hint.setAttribute('aria-live', 'polite');
        const ctl = el('div', 'nk-setrow__ctl');
        const meter = window.NekoUI.createMeter({
            ariaLabelKey: 'avatarMenu.settings.voice.micTestMeter', ariaLabel: '麦克风音量'
        });
        const button = window.NekoUI.createButton({
            variant: 'secondary', size: 'sm',
            labelKey: 'avatarMenu.settings.voice.micTestStart', label: '开始'
        });
        ctl.appendChild(meter.element);
        ctl.appendChild(button);
        row.appendChild(ctl);

        let generation = 0;     // 每结束或重开一轮加一：还在路上的答复回来时对不上号就丢掉
        let endsAt = 0;         // 这一轮测到什么时候；0 是没在测
        let starting = false;   // 已经请壳开始、还没答复（开麦克风可能要好几秒）
        let inFlight = false;   // 有一次取音量还没回来
        let timer = null;
        let lastSampleAt = 0;   // 上一次拿到有效采样的时刻
        let failed = false;     // 上一轮是失败结束的：说明那一行留着失败的提示，直到下一次开始

        const active = () => endsAt > 0 || starting;
        const stale = () => Date.now() - lastSampleAt >= MIC_TEST_STALE_MS;
        const say = (name) => {
            const [key, fallback] = MIC_TEST_HINTS[name];
            hint.textContent = tr(key, fallback);
            hint.setAttribute('data-i18n', key);
            hint.classList.toggle('nk-invalid-note', name === 'failed' || name === 'clipping');
            hint.hidden = name === 'idle';
        };
        // sample 为空是「没在测」的样子；{ tone: 'unavailable' } 是一时读不到
        const paint = (sample) => {
            const tone = sample && MIC_TEST_TONES.indexOf(sample.tone) !== -1 ? sample.tone : null;
            if (tone) {
                meter.set(sample.percent, tone);
                say(tone);
                return;
            }
            // 读不到的时候不停在上一次的音量上，也不显示「说几句话试试」：这时没有人在采样
            meter.set(0, 'idle');
            if (sample && sample.tone === 'unavailable') say('retrying');
            else say(failed ? 'failed' : 'idle');
        };
        const refresh = () => {
            const key = active() ? 'avatarMenu.settings.voice.micTestStop' : 'avatarMenu.settings.voice.micTestStart';
            const text = button.querySelector('span');
            if (text) {
                text.textContent = tr(key, active() ? '停止' : '开始');
                text.setAttribute('data-i18n', key);
            }
            // 她的页面够不着了就开始不了；正在测的随时能停
            button.disabled = !active() && !scanRun('micTest.start');
            row.setAttribute('data-nk-testing', active() ? 'true' : 'false');
        };
        const clearTimer = () => {
            if (timer) { clearInterval(timer); timer = null; }
            inFlight = false;
        };

        // 结束一轮的唯一出口。release：告诉壳停（她的页面里还挂着采样）
        const end = (options) => {
            const opts = options || {};
            generation += 1;
            endsAt = 0;
            starting = false;
            if (opts.failed) failed = true;
            clearTimer();
            paint(null);
            refresh();
            if (opts.release) void srun('micTest.stop');
        };

        const tick = () => {
            // 这一行已经不在页面上了（分区被重建）：收尾，不再听窗口的事件
            if (!row.isConnected) { end({ release: true }); detach(); return; }
            // 到时了。到时还一直拿不到有效的采样（她的页面卡住了）算失败
            if (endsAt <= Date.now()) { end({ failed: stale(), release: true }); return; }
            if (inFlight) {
                if (stale()) paint({ tone: 'unavailable' });
                return;
            }
            inFlight = true;
            const mine = generation;
            srun('micTest.sample').then((sample) => sample, () => null).then((sample) => {
                // 这次取音量发出去以后已经停了或重新开始了：晚到的答复不要了（否则晚到的 failed 会把新的一轮停掉）
                if (mine !== generation) return;
                inFlight = false;
                if (!sample || sample.ok === false || sample.failed === true) { end({ failed: true, release: true }); return; }
                if (sample.noSession === true) { end(); return; }
                if (sample.unavailable === true) {
                    if (stale()) end({ failed: true, release: true });
                    else paint({ tone: 'unavailable' });
                    return;
                }
                lastSampleAt = Date.now();
                paint(sample);
            });
        };

        const begin = () => {
            if (starting || !scanRun('micTest.start')) return;
            const mine = ++generation;
            clearTimer();
            endsAt = 0;
            starting = true;
            failed = false;
            paint(null);
            refresh();
            srun('micTest.start').then((started) => started, () => null).then((started) => {
                // 等答复的时候已经停了：停的那一下已经告诉过壳，这里不能再发，否则会把后来新开的一轮停掉
                if (mine !== generation) return;
                starting = false;
                if (!row.isConnected) { end({ release: true }); detach(); return; }
                if (!started || started.ok === false) { end({ failed: true }); return; }
                endsAt = Date.now() + MIC_TEST_MS;
                lastSampleAt = Date.now();
                refresh();
                tick();
                // 第一拍就结束了（她的页面说这一轮已经不在）就不用再排
                if (endsAt > 0) timer = setInterval(tick, MIC_TEST_TICK_MS);
            });
        };

        const stop = () => { if (active()) end({ release: true }); };
        onActivate(button, () => {
            if (button.disabled) return;
            if (active()) stop();
            else begin();
        });

        // 换到别的分区、关掉窗口都要停。分区的容器是隐藏而不是摘掉，所以看它是不是藏起来了
        const onSection = () => {
            if (!row.isConnected) { stop(); detach(); return; }
            const section = row.closest('.nk-set__section');
            if (section && section.hidden) stop();
        };
        const onClosed = () => { stop(); detach(); };
        function detach() {
            window.removeEventListener('neko-settings-section-changed', onSection);
            window.removeEventListener('neko-settings-window-closed', onClosed);
        }
        window.addEventListener('neko-settings-section-changed', onSection);
        window.addEventListener('neko-settings-window-closed', onClosed);

        row._nkSync = refresh;
        refresh();
        follow(row, ['petAvailable']);
        return row;
    }

    function buildVoiceSection(manager, prefix, pane) {

        const devices = groupCard('avatarMenu.settings.voice.deviceGroup', '设备');
        pane.appendChild(devices);
        devices.appendChild(selectRow({
            section: pane,
            titleKey: 'avatarMenu.settings.voice.micRow', title: '麦克风',
            load: () => listAudioDevices('audioinput', 'microphoneDevices', 'microphone.defaultDevice', '系统默认麦克风', 'microphone.deviceLabel', '麦克风 {{index}}'),
            key: 'selectedMicrophoneId', watch: ['microphoneDevices']
        }));
        devices.appendChild(selectRow({
            section: pane,
            titleKey: 'avatarMenu.settings.voice.speakerRow', title: '播放设备',
            load: () => listAudioDevices('audiooutput', 'speakerDevices', 'speaker.defaultDevice', '系统默认播放设备', 'speaker.deviceLabel', '播放设备 {{index}}'),
            key: 'selectedSpeakerId', watch: ['speakerDevices'],
            // 老版本的壳把「系统默认」记成 'default'，页面上记的是空串：都算上面那条「系统默认」
            get: () => { const id = sget('selectedSpeakerId'); return id === 'default' ? '' : id; }
        }));

        const sound = groupCard('avatarMenu.settings.voice.soundGroup', '声音');
        pane.appendChild(sound);
        const soundChecks = checkGrid(sound);
        soundChecks.appendChild(checkCell({
            key: 'spatialAudioEnabled',
            titleKey: 'speaker.spatialAudioLabel', title: '空间音频',
            hintKey: 'speaker.spatialAudioHint', hint: '声音跟着她在屏幕上的位置走'
        }));
        soundChecks.appendChild(checkCell({
            key: 'noiseReductionEnabled',
            titleKey: 'microphone.noiseReduction', title: '降噪',
            hintKey: 'microphone.noiseReductionHint', hint: '让输入语音更加清晰'
        }));
        // 两条对称的音量：她说话的声音，和系统音效（猫猫叫声、掉券音效、互动道具的音效）。各有各的静音
        sound.appendChild(volumeRow({
            titleKey: 'speaker.volumeLabel', title: '她的音量',
            source: volumeSource('voice')
        }));
        // 系统音效：她的页面里读写口在播放模块，独立的设置窗口里走读写层的键。两样都没有（老版本的壳带不过来这个键）
        // 就不显示这一行：一条拖了不起作用的滑块比没有更糟
        if ((window.appVolume && window.appVolume.sfx) || savailable('sfxVolume')) {
            sound.appendChild(volumeRow({
                titleKey: 'speaker.sfxVolumeLabel', title: '系统音效',
                source: volumeSource('sfx')
            }));
        }
        const constants = window.appConst || {};
        const gainText = (value) => (typeof window.formatGainDisplay === 'function' ? window.formatGainDisplay(value) : `${value}dB`);
        sound.appendChild(sliderRow({
            titleKey: 'microphone.gainLabel', title: '麦克风增益',
            min: Number.isFinite(constants.MIN_MIC_GAIN_DB) ? constants.MIN_MIC_GAIN_DB : -5,
            max: Number.isFinite(constants.MAX_MIC_GAIN_DB) ? constants.MAX_MIC_GAIN_DB : 25,
            step: 1, format: gainText,
            // 松手才生效并保存（每写一次存一次，拖动途中不写）
            key: 'microphoneGainDb'
        }));
        // 试麦紧跟在增益下面：音量偏小、偏大时提示的就是去调上面那一行
        if (scanRun('micTest.start')) sound.appendChild(micTestRow());

        buildVoiceCallCard(pane);

        // 独立语音识别：总开关是卡头；下面两项只在它开着、而且这条线路用得上时才能点。
        // 这几项只在这里有，语音面板里不放。这张卡管的事：
        //   - 免费线路自带识别，用不上：三项都点不了，卡头下面写明原因（值保持原样，换回别的线路时还是用户原来选的）
        //   - AI 服务里单独指定了语音识别：总开关和本地识别不起作用（点不了），智能资源优化照常能调
        //   - 通话进行中改的，要到下一次通话才生效：卡头下面写一句
        //   - 改完先存本地、把同步到服务器的那一步挂出来，开语音会话前会等它（window.persistVoiceSettingChange）
        const asr = groupCard();
        pane.appendChild(asr);
        let optimization = null;
        let localAsr = null;
        const slotActive = () => asrState().slotActive === true;
        const slotUnavailable = () => asrState().slotUnavailable === true;
        const asrOn = () => !independentAsrUnavailable() && sget('independentAsrEnabled') === true;
        const localAsrChosen = () => sget('independentAsrProviderPreference') === 'faster_whisper';
        // 卡头下面那一行写当前的状态（状态优先于说明）；没有要说的就不显示
        const asrStatus = () => {
            if (slotUnavailable()) return ['avatarMenu.settings.voice.asrSlotUnavailable', 'AI 服务里单独指定的语音识别还不能用，开语音时会报错'];
            if (slotActive()) return ['avatarMenu.settings.voice.asrSlotActive', '语音识别已在 AI 服务里单独指定，这里的开关不影响它'];
            if (independentAsrUnavailable()) return ['microphone.voiceRecognitionNativeCoreHint', '免费线路用不上这几项'];
            if (asrState().pendingNextCall === true) {
                return ['avatarMenu.settings.voice.asrPending', '下次语音通话生效'];
            }
            if (asrOn() && asrState().blockedThisCall === true) return ['avatarMenu.settings.voice.asrBlocked', '这次通话里独立语音识别已停止，不会自动换成别的识别'];
            return null;
        };
        const optimizationOn = () => (!independentAsrUnavailable() || slotActive()) && sget('voiceInputResourceOptimizationEnabled') !== false;
        // 下面两项什么时候露出来：其中有一项能点就露出来，和两项各自的 isDisabled 对得上——
        // 总开关开着；AI 服务里单独指定了识别（智能资源优化照常能调）；已经选了本地识别（随时能取消）。
        // 都点不了（总开关关着、或者这条线路用不上）就整块收起，卡里只剩卡头
        const subsOffered = () => asrOn() || slotActive() || localAsrChosen();
        const syncAsr = () => {
            asr.setAttribute('data-nk-off', asrOn() || slotActive() ? 'false' : 'true');
            revealBlock(asrChecks, subsOffered(), syncAsr);
            master._nkSync();
            const hint = master.querySelector('.nk-setrow__hint');
            const status = asrStatus();
            if (hint) {
                hint.hidden = !status;
                if (status) {
                    hint.textContent = tr(status[0], status[1]);
                    hint.setAttribute('data-i18n', status[0]);
                }
            }
            if (optimization) {
                optimization._nkSync();
                // 说明跟着开关换：开着说省什么，关着说费什么
                const optHint = optimization.querySelector('[data-i18n^="microphone.voiceResourceOptimizationHint"]');
                if (optHint) {
                    const hint = optimizationOn()
                        ? ['microphone.voiceResourceOptimizationHintOn', '空闲时减少连接和音频上传']
                        : ['microphone.voiceResourceOptimizationHintOff', '一直连着识别，更费流量和资源'];
                    optHint.textContent = tr(hint[0], hint[1]);
                    optHint.setAttribute('data-i18n', hint[0]);
                }
            }
            ensureLocalAsr();
            if (localAsr) localAsr._nkSync();
        };
        const master = switchRow({
            titleKey: 'microphone.independentAsr', title: '独立语音识别',
            hintKey: 'microphone.voiceRecognitionNativeCoreHint', hint: '免费线路用不上这几项',
            // 通话进行中改的要到下一次通话才生效，记账和保存都在读写层里
            key: 'independentAsrEnabled',
            get: asrOn,
            isDisabled: () => independentAsrUnavailable() || slotActive(),
            after: () => syncAsr()
        });
        master.classList.add('nk-setrow--head');
        asr.appendChild(master);
        const asrChecks = checkGrid(asr);
        asrChecks.classList.add('nk-setreveal');
        optimization = checkCell({
            titleKey: 'microphone.voiceResourceOptimization', title: '智能资源优化',
            hintKey: 'microphone.voiceResourceOptimizationHintOn', hint: '空闲时减少连接和音频上传',
            key: 'voiceInputResourceOptimizationEnabled',
            get: optimizationOn,
            isDisabled: () => !asrOn() && !slotActive(),
            after: () => syncAsr()
        });
        asrChecks.appendChild(optimization);
        // 本地识别要另装组件：装了，或者以前选过，才出现这一项。能不能用是后查到的，所以每次同步都重新决定它在不在
        function ensureLocalAsr() {
            const offered = asrState().localAsrAvailable === true || localAsrChosen();
            if (!offered) {
                if (localAsr) { localAsr.remove(); localAsr = null; }
                return;
            }
            if (localAsr) return;
            localAsr = checkCell({
                titleKey: 'microphone.localAsr', title: '本地语音识别',
                hintKey: 'microphone.localAsrHint', hint: '在这台电脑上识别，需另装组件',
                tipKey: 'microphone.localAsrDetail',
                get: localAsrChosen,
                // 已经选了本地识别的，什么时候都能取消；要新选上，得独立语音识别开着、而且没有被 AI 服务里的指定盖过
                isDisabled: () => (slotActive() || !asrOn()) && !localAsrChosen(),
                set: (enabled) => {
                    if (enabled && (slotActive() || !asrOn())) return undefined;
                    return sset('independentAsrProviderPreference', enabled ? 'faster_whisper' : 'auto');
                },
                after: () => syncAsr()
            });
            asrChecks.appendChild(localAsr);
            if (window.NekoUI && typeof window.NekoUI.fitChecks === 'function') window.NekoUI.fitChecks(asrChecks);
        }
        syncAsr();
        // 线路能不能用独立识别、通话状态、别的窗口改了偏好，都可能在窗口开着的时候变：跟着重画。窗口关了就不再听
        const ASR_EVENTS = ['voice-input-lifecycle-changed', 'neko:voice-session-started', 'neko:core-api-capability-changed', 'neko:conversation-settings-hydrated', 'neko:voice-settings-pending-changed'];
        // 独立设置窗里这些值由壳异步写回、整份推快照：读写层的通知也要跟着重画（本地识别那一项在不在也靠这里）
        const ASR_KEYS = ['asrState', 'independentAsrEnabled', 'independentAsrProviderPreference', 'voiceInputResourceOptimizationEnabled'];
        let offAsrStore = null;
        const onAsrEvent = () => {
            if (!asr.isConnected) {
                ASR_EVENTS.forEach((type) => window.removeEventListener(type, onAsrEvent));
                if (offAsrStore) { offAsrStore(); offAsrStore = null; }
                return;
            }
            syncAsr();
        };
        ASR_EVENTS.forEach((type) => window.addEventListener(type, onAsrEvent));
        if (store() && typeof store().subscribe === 'function') {
            // 卡片是先建好、紧接着才放进页面的；过了这一拍还不在页面上，就是窗口已经关了
            let placed = false;
            setTimeout(() => { placed = true; }, 0);
            offAsrStore = store().subscribe((detail) => {
                if (!asr.isConnected) {
                    if (placed) onAsrEvent();
                    return;
                }
                if (!detail || !detail.key || ASR_KEYS.includes(detail.key)) syncAsr();
            });
        }
        // 这条线路用不用得上独立识别，以后端现在的回答为准（页面缓存可能还没查到）：让读写层去问一次
        onFirstShow(pane, () => {
            if (!store()) return;
            store().read().then(() => { if (asr.isConnected) syncAsr(); }).catch(() => {});
        });
    }

    function buildAvatarSection(manager, prefix, pane) {
        const expression = groupCard('avatarMenu.settings.avatar.expressionGroup', '神态');
        pane.appendChild(expression);
        const expressionChecks = checkGrid(expression);
        expressionChecks.appendChild(checkCell({
            prefix, legacyId: 'avatar-reaction-bubble',
            key: 'avatarReactionBubbleEnabled',
            titleKey: 'settings.toggles.avatarReactionBubble', title: '表情气泡',
            hintKey: 'avatarMenu.settings.avatar.bubbleHint', hint: '她头顶冒出来的思考和情绪小气泡'
        }));
        expressionChecks.appendChild(checkCell({
            prefix,
            key: 'avatarBubbleTextEnabled',
            titleKey: 'settings.toggles.avatarBubbleText', title: '气泡文字',
            hintKey: 'avatarMenu.settings.avatar.bubbleTextHint', hint: '聊天收成毛线球时，她说的话写在头边的气泡里'
        }));

        const trackingOn = () => sdisplay('mouseTrackingEnabled') !== false;
        let modeRow = null;
        expressionChecks.appendChild(checkCell({
            prefix, legacyId: 'mouse-tracking-toggle',
            // 通知各形象、写全局变量、保存，都在读写层里（设置窗口打开时已经把当前形象的管理器交给它）
            key: 'mouseTrackingEnabled',
            titleKey: 'settings.toggles.mouseTracking', title: '跟踪鼠标',
            hintKey: 'avatarMenu.settings.avatar.trackingHint', hint: '她的视线跟着你的鼠标走',
            get: trackingOn,
            after: () => { if (modeRow) modeRow._nkSync(); }
        }));
        // 哪种形象先问读写层（独立设置窗里前缀只是 settings，只能靠它），问不到再看前缀
        const kind = savailable('avatarKind') ? sget('avatarKind') : prefix;
        if (kind === 'live2d') {
            modeRow = checkCell({
                key: 'live2dFullscreenTrackingEnabled', watch: ['mouseTrackingEnabled'],
                titleKey: 'settings.toggles.fullscreenTracking', title: '全屏跟踪',
                hintKey: 'avatarMenu.settings.avatar.fullscreenHint', hint: '她会看着鼠标，即使离得很远',
                isDisabled: () => !trackingOn()
            });
        } else if (kind === 'vrm' || kind === 'mmd') {
            modeRow = checkCell({
                key: 'humanoidLocalTrackingEnabled', watch: ['mouseTrackingEnabled'],
                titleKey: 'settings.toggles.localTracking', title: '局部跟踪',
                hintKey: 'avatarMenu.settings.avatar.localTrackingHint', hint: '只在鼠标靠近她时才看过去',
                isDisabled: () => !trackingOn()
            });
        }
        if (modeRow) expressionChecks.appendChild(modeRow);

        // 独立设置窗从主窗的偏好快照判断可用性，自身不加载 Live2D。
        const presenceAvailable = () => sget('avatarKind') === 'live2d' && savailable('live2dPresenceEnabled');
        expressionChecks.appendChild(checkCell({
            key: 'live2dPresenceEnabled', watch: ['avatarKind'],
            titleKey: 'avatarMenu.settings.avatar.presence', title: '靠近与让位',
            hintKey: 'avatarMenu.settings.avatar.presenceHint', hint: '聊天或轻点她时，她偶尔会凑近或让开',
            get: () => sdisplay('live2dPresenceEnabled') !== false,
            isDisabled: () => !presenceAvailable() || spending('live2dPresenceEnabled'),
            onSync: (cell) => { cell.style.display = presenceAvailable() ? '' : 'none'; }
        }));

        const cat = groupCard('avatarMenu.settings.avatar.catGroup', '变猫');
        pane.appendChild(cat);
        const catChecks = checkGrid(cat);
        catChecks.appendChild(checkCell({
            prefix, legacyId: 'auto-cat',
            key: 'autoCatEnabled',
            titleKey: 'settings.toggles.autoCat', title: '自动变猫',
            hintKey: 'settings.toggles.autoCatTooltip'
        }));
        catChecks.appendChild(checkCell({
            prefix, legacyId: 'cat-audio',
            key: 'catAudioEnabled',
            titleKey: 'settings.toggles.catAudio', title: '猫猫音效',
            hintKey: 'settings.toggles.catAudioTooltip'
        }));
        catChecks.appendChild(checkCell({
            prefix, legacyId: 'gravity-cat',
            key: 'gravityCatEnabled',
            titleKey: 'settings.toggles.gravityCat', title: '重力猫猫',
            hintKey: 'settings.toggles.gravityCatTooltip'
        }));
        appendFormRows(cat);

        buildEdgePeekCard(pane);

        const render = groupCard('avatarMenu.settings.avatar.renderGroup', '画面');
        pane.appendChild(render);
        render.appendChild(trackRow({
            // 连续切换只重载一次模型（防抖在读写层里）
            key: 'renderQuality',
            titleKey: 'settings.toggles.renderQuality', title: '画质',
            options: [
                { value: 'low', labelKey: 'settings.toggles.renderQualityLow', label: '低' },
                { value: 'medium', labelKey: 'settings.toggles.renderQualityMedium', label: '中' },
                { value: 'high', labelKey: 'settings.toggles.renderQualityHigh', label: '高' }
            ]
        }));
        render.appendChild(trackRow({
            titleKey: 'settings.toggles.frameRate', title: '帧率',
            options: [
                { value: 30, labelKey: 'settings.toggles.frameRateLow', label: '30fps' },
                { value: 45, labelKey: 'settings.toggles.frameRateMedium', label: '45fps' },
                { value: 60, labelKey: 'settings.toggles.frameRateHigh', label: '60fps' },
                { value: 0, labelKey: 'settings.toggles.frameRateUnlimited', label: 'VSync' }
            ],
            key: 'targetFrameRate',
            // 存着的值不一定正好是这几档：归到最近的一档显示
            get: () => {
                const stored = sget('targetFrameRate');
                const fps = typeof stored === 'number' ? stored : 60;
                return fps === 0 ? 0 : fps >= 60 ? 60 : fps >= 45 ? 45 : 30;
            }
        }));

        buildResetModelCard(pane);
    }

    // 她以什么样子出现（桌面端，存在壳里）：启动后默认形态、离开后形态。和「自动变猫」是一回事，放在「变猫」那张卡里。
    // catResourceGroup（猫形象）当前背后仍为占位资源，按产品决策不在设置页露出（与桌面壳旧设置页可见性保持一致，保留读写层与运行态契约）
    const hasFormRows = () => savailable('startupDefaultForm') || savailable('goodbyeIdleAppearance');

    function appendFormRows(card) {
        if (savailable('startupDefaultForm')) {
            card.appendChild(trackRow({
                key: 'startupDefaultForm', ordered: false,
                titleKey: 'avatarMenu.settings.avatar.startupForm', title: '启动后默认形态',
                hintKey: 'avatarMenu.settings.avatar.startupFormHint', hint: '打开 N.E.K.O 时，她先以什么样子出现',
                options: [
                    { value: 'model', labelKey: 'avatarMenu.settings.avatar.formModel', label: '模型' },
                    { value: 'cat', labelKey: 'avatarMenu.settings.avatar.formCat', label: '猫咪' }
                ]
            }));
        }
        if (savailable('goodbyeIdleAppearance')) {
            // 启动形态选了猫咪时，壳会把这一项定成猫咪（选呼吸球它不收）：整行停用，说明换成原因
            const lockedByCat = () => sget('startupDefaultForm') === 'cat';
            const row = trackRow({
                key: 'goodbyeIdleAppearance', watch: ['startupDefaultForm'], ordered: false,
                titleKey: 'avatarMenu.settings.avatar.goodbyeForm', title: '离开后形态',
                hintKey: 'avatarMenu.settings.avatar.goodbyeFormHint', hint: '她离开以后，桌面上留下的样子',
                isDisabled: lockedByCat,
                options: [
                    { value: 'cat', labelKey: 'avatarMenu.settings.avatar.formCat', label: '猫咪' },
                    { value: 'ball', labelKey: 'avatarMenu.settings.avatar.formBall', label: '呼吸球' }
                ]
            });
            const hint = row.querySelector('.nk-setrow__hint');
            const rowSync = row._nkSync;
            row._nkSync = () => {
                rowSync();
                const locked = lockedByCat();
                const key = locked ? 'avatarMenu.settings.avatar.goodbyeFormLocked' : 'avatarMenu.settings.avatar.goodbyeFormHint';
                hint.textContent = tr(key, locked ? '启动形态是猫咪时，离开后也是猫咪' : '她离开以后，桌面上留下的样子');
                hint.setAttribute('data-i18n', key);
            };
            row._nkSync();
            card.appendChild(row);
        }
    }

    // 贴边探身：平时贴在屏幕边缘，互动时再探出身子。放在「形象」分区。
    // 总开关是卡头；下面的小开关只在它开着时能用。状态存在后端，和桌面端设置页改的是同一份：
    // 她所在的页面里，读写层读的是 app-widget-mode.js 缓存的值，点了以后等它发「状态变了」的事件再对齐（别处改了也会发）；
    // 桌面端独立的设置窗口里，这几项直接问壳，壳推来新的值时各行自己跟着重画
    function buildEdgePeekCard(pane) {
        if (!savailable('edgePeekEnabled')) return;
        const peekOn = () => sget('edgePeekEnabled') === true;
        const peek = groupCard();
        pane.appendChild(peek);
        const syncCard = () => peek.setAttribute('data-nk-off', peekOn() ? 'false' : 'true');
        const peekMaster = switchRow({
            key: 'edgePeekEnabled',
            titleKey: 'avatarMenu.settings.avatar.edgePeek', title: '贴边探身',
            hintKey: 'avatarMenu.settings.avatar.edgePeekHint', hint: '平时贴在屏幕边缘，互动时再探出身子'
        });
        // 总开关在别处变了（壳推来的、别的窗口改的），这张卡跟着变淡变亮
        const masterSync = peekMaster._nkSync;
        peekMaster._nkSync = () => { masterSync(); syncCard(); };
        peekMaster.classList.add('nk-setrow--head');
        peek.appendChild(peekMaster);
        const checks = checkGrid(peek);
        const stealth = checkCell({
            key: 'edgePeekStealthEnabled', watch: ['edgePeekEnabled'],
            titleKey: 'avatarMenu.settings.avatar.stealth', title: '隐身模式',
            hintKey: 'avatarMenu.settings.avatar.stealthHint', hint: '只在你和她互动时才探身',
            isDisabled: () => !peekOn()
        });
        checks.appendChild(stealth);
        // 锁定并悬停虚化：她探在边上时固定住拖不走，鼠标在旁边停一会儿她变淡。这个值存在壳里，只有通过壳读写时才有这一格。
        // 它管的是探身时「锁不锁」；「进阶」里的「锁定悬停淡化」管的是锁住的模型鼠标移上去淡不淡，是另一回事
        let lock = null;
        if (savailable('edgePeekLockEnabled')) {
            lock = checkCell({
                key: 'edgePeekLockEnabled', watch: ['edgePeekEnabled'],
                titleKey: 'avatarMenu.settings.avatar.edgePeekLock', title: '锁定并悬停虚化',
                hintKey: 'avatarMenu.settings.avatar.edgePeekLockHint', hint: '探身时拖不走；鼠标停在旁边，她会变淡',
                isDisabled: () => !peekOn()
            });
            checks.appendChild(lock);
        }
        const syncPeek = () => {
            // 窗口已经关了（这张卡不在页面上了）：不再听
            if (!peek.isConnected) {
                window.removeEventListener('neko:widget-mode-state-changed', syncPeek);
                return;
            }
            peekMaster._nkSync();
            stealth._nkSync();
            if (lock) lock._nkSync();
        };
        window.addEventListener('neko:widget-mode-state-changed', syncPeek);
        syncCard();
        // 打开窗口时向后端要一次最新的值（可能刚在桌面端设置页里改过）
        const widget = window.nekoWidgetMode;
        if (widget && typeof widget.refreshState === 'function') onFirstShow(pane, () => widget.refreshState());
    }

    // 恢复默认模型（桌面端）：把她现在的模型换回默认的那一个。动的是她的模型，所以放在形象最底下单独一张卡；
    // 不可逆，按钮用警示的样子，确认框由壳弹（页面不弹）
    function buildResetModelCard(pane) {
        if (!scanRun('resetToDefaultModel')) return;
        const card = groupCard();
        pane.appendChild(card);
        card.appendChild(actionRow({
            titleKey: 'avatarMenu.settings.avatar.resetModel', title: '恢复默认模型',
            hintKey: 'avatarMenu.settings.avatar.resetModelHint', hint: '把她现在的模型换回默认的那一个，不能撤销',
            buttonKey: 'avatarMenu.settings.avatar.resetModelButton', button: '恢复',
            variant: 'danger',
            onClick: () => srun('resetToDefaultModel')
        }));
    }

    // 她的页面够不着时（见 herSection），「形象」里还能改的是存在壳里的这几项
    function buildAvatarSectionAway(manager, prefix, pane) {
        if (hasFormRows()) {
            const cat = groupCard('avatarMenu.settings.avatar.catGroup', '变猫');
            pane.appendChild(cat);
            appendFormRows(cat);
        }
        buildEdgePeekCard(pane);
    }

    // 无 avatar-ui-popup.js 场景下的跨窗 screenshotLocalSave 模块级单例对账器（与 avatar-ui-popup.js 结构对偶）：
    // 每页最多 1 个 storage 监听 + 按 page store 去重的 1 个订阅，覆盖自点击、在途关窗/切页签/重开隐私页、
    // 以及外部直接调用 NekoSettingsStore.set('screenshotLocalSave', ...) 等全部路径，写落定后仅补发 1 次 GET 并同步挂载控件。
    let standaloneScreenshotStorageBound = false;
    let standaloneScreenshotPendingRefresh = false;
    let subscribedStandaloneScreenshotStore = null;
    let unsubscribeStandaloneScreenshotStore = null;

    function getStandalonePageScreenshotStore() {
        if (typeof window === 'undefined' || window.nekoScreenshotLocalSaveSettings) return null;
        const current = store();
        if (!current || current.provider !== 'page' || typeof current.refreshScreenshotLocalSave !== 'function') {
            return null;
        }
        return current;
    }

    function syncMountedScreenshotLocalSaveEntries() {
        if (typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') return;
        const grids = new Set();
        document.querySelectorAll('[data-neko-screenshot-local-save-entry]').forEach((entry) => {
            if (!entry || !entry.isConnected) return;
            if (typeof entry._nkSync === 'function') entry._nkSync();
            if (entry.parentElement && entry.parentElement.classList && entry.parentElement.classList.contains('nk-checks')) {
                grids.add(entry.parentElement);
            }
        });
        if (window.NekoUI && typeof window.NekoUI.fitChecks === 'function') {
            grids.forEach((grid) => window.NekoUI.fitChecks(grid));
        }
    }

    function refreshScreenshotLocalSaveEntryStore(targetStore) {
        const activeStore = targetStore || store();
        if (!activeStore || activeStore.provider !== 'page' || typeof activeStore.refreshScreenshotLocalSave !== 'function') {
            return;
        }
        void Promise.resolve(activeStore.refreshScreenshotLocalSave()).then(() => {
            if (store() !== activeStore) return;
            syncMountedScreenshotLocalSaveEntries();
        }, () => {});
    }

    function ensureStandaloneScreenshotReconciler() {
        const current = getStandalonePageScreenshotStore();
        if (!current) return;
        if (subscribedStandaloneScreenshotStore !== current) {
            if (typeof unsubscribeStandaloneScreenshotStore === 'function') {
                try { unsubscribeStandaloneScreenshotStore(); } catch (_) {}
            }
            subscribedStandaloneScreenshotStore = current;
            standaloneScreenshotPendingRefresh = false;
            unsubscribeStandaloneScreenshotStore = typeof current.subscribe === 'function'
                ? current.subscribe((detail) => {
                    if (detail && detail.key && detail.key !== 'screenshotLocalSave') return;
                    if (getStandalonePageScreenshotStore() !== current) {
                        standaloneScreenshotPendingRefresh = false;
                        return;
                    }
                    const isStillPending = typeof current.isPending === 'function'
                        && current.isPending('screenshotLocalSave') === true;
                    if (standaloneScreenshotPendingRefresh && !isStillPending) {
                        standaloneScreenshotPendingRefresh = false;
                        refreshScreenshotLocalSaveEntryStore(current);
                    }
                })
                : null;
        }
        if (!standaloneScreenshotStorageBound && typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
            standaloneScreenshotStorageBound = true;
            window.addEventListener('storage', (event) => {
                if (!event || event.key !== 'nekoScreenshotLocalSaveSync') return;
                const active = getStandalonePageScreenshotStore();
                if (!active) {
                    standaloneScreenshotPendingRefresh = false;
                    return;
                }
                if (typeof active.isPending === 'function' && active.isPending('screenshotLocalSave') === true) {
                    ensureStandaloneScreenshotReconciler();
                    standaloneScreenshotPendingRefresh = true;
                }
            });
        }
    }

    function buildPrivacySection(manager, prefix, pane) {
        const screen = groupCard('avatarMenu.settings.privacy.screenGroup', '屏幕');
        pane.appendChild(screen);
        screen.appendChild(switchRow({
            prefix, legacyId: 'proactive-vision',
            key: 'proactiveVisionEnabled',
            inverted: false,
            titleKey: 'avatarMenu.quick.screenWatch', title: '看屏幕',
            hintKey: 'avatarMenu.settings.privacy.screenWatchHint', hint: '她能看到你的屏幕，知道你在用哪个窗口',
            // 完整的说明（和主动搭话、话题的关系，关掉以后还能做什么）放在鼠标移上去的提示里
            tipKey: 'avatarMenu.quick.screenWatchHint'
        }));
        const screenChecks = checkGrid(screen);
        screenChecks.appendChild(checkCell({
            prefix, legacyId: 'capture-self-ui-mask',
            key: 'captureSelfUiMaskEnabled',
            titleKey: 'settings.toggles.captureSelfUiMask', title: '截图遮住聊天记录',
            hintKey: 'avatarMenu.settings.privacy.maskHint', hint: '尽量涂掉聊天记录再发给模型，涂不上就原样发出，输入框不涂',
            tipKey: 'settings.toggles.captureSelfUiMaskTooltip'
        }));
        // 「保存截图到本地」：仅在后端确认本机直连（/api/screenshot/available）时显示，
        // 远端 / 代理部署与独立设置窗不可用时保持隐藏；读写与串行写队列全部由 NekoSettingsStore 托管。
        const currentStore = store();
        const localSave = checkCell({
            prefix, legacyId: 'screenshot-local-save',
            key: 'screenshotLocalSave',
            titleKey: 'settings.toggles.screenshotLocalSave', title: '保存截图到本地',
            hintKey: 'avatarMenu.settings.privacy.localSaveHint', hint: '手动截的图同时存一份到图片文件夹',
            tipKey: 'settings.toggles.screenshotLocalSaveTooltip',
            isDisabled: () => !savailable('screenshotLocalSave') || spending('screenshotLocalSave'),
            onSync: (cell) => {
                cell.style.display = savailable('screenshotLocalSave') ? '' : 'none';
            },
            onSettled: (result) => {
                if (result && result.ok === false && result.stale !== true && typeof window.showStatusToast === 'function') {
                    window.showStatusToast(
                        tr('settings.toggles.screenshotLocalSaveFailed', '保存截图到本地设置更新失败，请稍后重试'),
                        3000
                    );
                }
                // 最小化 mock store（无 subscribe）的兜底消费；正常 store 已由模块级订阅率先清零，不重复发 GET。
                if (standaloneScreenshotPendingRefresh && !spending('screenshotLocalSave')) {
                    const active = getStandalonePageScreenshotStore();
                    standaloneScreenshotPendingRefresh = false;
                    if (active) refreshScreenshotLocalSaveEntryStore(active);
                }
            }
        });
        localSave.setAttribute('data-neko-screenshot-local-save-entry', '');
        screenChecks.appendChild(localSave);
        ensureStandaloneScreenshotReconciler();
        if (currentStore && currentStore.provider === 'page') {
            if (
                window.nekoScreenshotLocalSaveSettings
                && typeof window.nekoScreenshotLocalSaveSettings.refresh === 'function'
            ) {
                // 有弹窗模块时统一走其 refresh 入口：非 pending 立即探测并同步旧版 getState() 快照；
                // 若当前有在途写入，则登记 pendingRefreshAfterSave 待写入落定后补查一次。
                void Promise.resolve(window.nekoScreenshotLocalSaveSettings.refresh({ force: true })).then(() => {
                    syncMountedScreenshotLocalSaveEntries();
                }, () => {});
            } else if (spending('screenshotLocalSave')) {
                if (getStandalonePageScreenshotStore()) {
                    standaloneScreenshotPendingRefresh = true;
                }
            } else {
                refreshScreenshotLocalSaveEntryStore(currentStore);
            }
        }
        const parts = window.NekoAvatarPopupParts;

        // 声纹和屏幕无关，单独一张没有卡头的卡（这一项被关掉时整张卡跟着不显示，样式里处理）
        const identity = groupCard();
        pane.appendChild(identity);
        const voiceIdentity = linkRow({
            titleKey: 'settings.menu.voiceIdentity', title: '声纹身份',
            hintKey: 'avatarMenu.settings.privacy.voiceIdentityHint', hint: '让她认得出你的声音',
            onClick: () => openMenuTarget(manager, MENU_TARGETS.voiceIdentity)
        });
        if (parts && typeof parts.hideVoiceIdentityEntryWhenDisabled === 'function') {
            parts.hideVoiceIdentityEntryWhenDisabled(voiceIdentity);
        }
        identity.appendChild(voiceIdentity);
    }

    const CHARACTER_CARD_META = {
        general: { icon: 'user', titleKey: 'avatarMenu.settings.character.card', title: '角色卡', hintKey: 'avatarMenu.settings.character.cardHint', hint: '名字、性格、背景故事' },
        manage: { icon: 'cat', hintKey: 'avatarMenu.settings.character.modelHint', hint: '换模型，调位置和大小' },
        'voice-clone': { icon: 'mic', hintKey: 'avatarMenu.settings.character.voiceHint', hint: '给她换一副嗓音' },
        'emote-maker': { icon: 'sticker', hintKey: 'avatarMenu.settings.character.emoteHint', hint: '做她的专属表情包' }
    };

    // 没有管理器时的入口卡：[上面那张表里的键, 壳那边的页面名, 卡名的文案键, 卡名]
    const CHARACTER_PAGES = [
        ['general', 'character', 'settings.menu.general', '通用设置'],
        ['manage', 'modelManager', 'settings.menu.modelSettings', '模型管理'],
        ['voice-clone', 'voiceClone', 'settings.menu.voiceClone', '声音克隆'],
        ['emote-maker', 'emoteMaker', 'settings.menu.emoteMaker', '表情包制作']
    ];

    function buildCard(iconName, titleKey, title, hintKey, hint, onClick) {
        const card = el('button', 'nk-card nk-set__card');
        card.type = 'button';
        card.appendChild(icon(iconName, '', true));
        card.appendChild(textNode('span', 'nk-set__card-title', titleKey, title));
        card.appendChild(textNode('span', 'nk-set__card-hint', hintKey, hint));
        card.appendChild(icon('external'));
        onActivate(card, onClick);
        return card;
    }

    function buildCharacterSection(manager, prefix, pane) {
        pane.appendChild(textNode('p', 'nk-set__lead', 'avatarMenu.settings.character.lead', '她的资料、样子和声音，都在这几处改'));
        const cards = el('div', 'nk-set__cards');
        // 角色卡 → 外形 → 声音 → 表情包；没见过的条目排在后面
        const order = ['general', 'manage', 'voice-clone', 'emote-maker'];
        const cardKey = (item) => (/-manage$/.test(item.id) ? 'manage' : item.id);
        const rank = (item) => { const index = order.indexOf(cardKey(item)); return index === -1 ? order.length : index; };
        ((manager && manager._characterMenuItems) || []).slice().sort((a, b) => rank(a) - rank(b)).forEach((item) => {
            const metaKey = cardKey(item);
            const meta = CHARACTER_CARD_META[metaKey] || { icon: 'gear' };
            cards.appendChild(buildCard(
                meta.icon,
                meta.titleKey || item.labelKey, meta.title || item.label,
                meta.hintKey || '', meta.hint || '',
                () => openCharacterTarget(manager, item)
            ));
        });
        // 桌面端独立的设置窗口里没有她的管理器，上面那几张卡建不出来：按名字请壳在她的页面那边打开
        if (!(manager && manager._characterMenuItems) && scanRun('openPage')) {
            CHARACTER_PAGES.forEach(([metaKey, page, titleKey, title]) => {
                const meta = CHARACTER_CARD_META[metaKey];
                cards.appendChild(buildCard(
                    meta.icon,
                    meta.titleKey || titleKey, meta.title || title,
                    meta.hintKey || '', meta.hint || '',
                    () => { void srun('openPage', page); }
                ));
            });
        }
        cards.appendChild(buildCard('book', 'avatarMenu.quick.tiles.memory', '记忆',
            'avatarMenu.settings.character.memoryHint', '看看她记得什么',
            () => openMenuTarget(manager, MENU_TARGETS.memory)));
        cards.appendChild(buildCard('signal', 'avatarMenu.quick.tiles.aiService', 'AI 服务',
            'avatarMenu.settings.character.aiHint', '她用哪条线路思考和说话',
            () => openMenuTarget(manager, MENU_TARGETS.apiKeys)));
        pane.appendChild(cards);
    }

    // 「主题」这一行列的是配色：晴窗、星辉……名单来自登记表（static/theme-manager.js，经读写层的 paletteOptions），
    // 放出一套这里就多一项，不用改这个函数。三项以内是档位线；再多档位线摆不下，换成下拉。
    // 有壳时最后多一项「跟随系统」（这一档是壳管的，键是 appearanceMode：壳跟着系统在日夜之间换）。
    const SYSTEM_CHOICE = 'system';
    function themeChoices() {
        const list = sget('paletteOptions');
        const choices = (Array.isArray(list) ? list : []).map((entry) => ({ value: entry.id, labelKey: entry.labelKey, label: entry.label || entry.id }));
        // 来源还不认识配色（老的来源）：退回只说日夜的那个键，名字照样是晴窗、星辉
        if (!choices.length) {
            choices.push({ value: 'light', labelKey: 'avatarMenu.settings.appearance.palette.qingchuang', label: '晴窗' });
            choices.push({ value: 'dark', labelKey: 'avatarMenu.settings.appearance.palette.xinghui', label: '星辉' });
        }
        if (savailable('appearanceMode')) {
            choices.push({ value: SYSTEM_CHOICE, labelKey: 'avatarMenu.settings.appearance.system', label: '跟随系统' });
        }
        return choices;
    }

    function themeRow() {
        const key = () => (savailable('palette') && Array.isArray(sget('paletteOptions')) && sget('paletteOptions').length ? 'palette' : 'theme');
        const followsSystem = () => savailable('appearanceMode') && sget('appearanceMode') === SYSTEM_CHOICE;
        const signature = (choices) => choices.map((choice) => choice.value).join('|');
        const build = () => {
            const choices = themeChoices();
            const shared = {
                titleKey: 'avatarMenu.settings.appearance.theme', title: '主题',
                tipKey: 'avatarMenu.settings.appearance.themeTip', tip: '晴窗是日间的样子，星辉是夜间的样子',
                get: () => (followsSystem() ? SYSTEM_CHOICE : sget(key())),
                set: (value) => (value === SYSTEM_CHOICE ? sset('appearanceMode', SYSTEM_CHOICE) : sset(key(), value)),
                settlesLater: !!store() && store().settlesLater(key())
            };
            const row = choices.length > 3
                ? selectRow(Object.assign({ load: () => choices }, shared))
                : trackRow(Object.assign({ ordered: false, options: choices }, shared));
            applyTip(row, shared);
            row.setAttribute('data-nk-row', 'theme');
            const built = signature(choices);
            const redraw = row._nkSync;
            row._nkSync = () => {
                // 名单变了（放出了一套、壳来了又走了）：这一行重建，档位线和下拉之间也可能要换
                if (signature(themeChoices()) !== built) {
                    const card = row.closest('.nk-groupcard');
                    row.replaceWith(build());
                    if (card && window.NekoUI && typeof window.NekoUI.fitTracks === 'function') window.NekoUI.fitTracks(card);
                } else {
                    redraw();
                }
            };
            return follow(row, ['palette', 'paletteOptions', 'theme', 'appearanceMode']);
        };
        return build();
    }

    // 存在壳里的两项（桌面端）：聊天框字体、界面语言
    const hasAppearanceDesktopRows = () => savailable('chatFontPreset') || savailable('interfaceLanguage');

    function appendAppearanceDesktopRows(card) {
        if (savailable('chatFontPreset')) {
            card.appendChild(trackRow({
                key: 'chatFontPreset', ordered: false,
                titleKey: 'avatarMenu.settings.appearance.chatFont', title: '聊天框字体',
                options: [
                    { value: 'system', labelKey: 'avatarMenu.settings.appearance.chatFontDefault', label: '默认' },
                    { value: 'handwritten', labelKey: 'avatarMenu.settings.appearance.chatFontHandwritten', label: '手写' }
                ]
            }));
        }
        if (savailable('interfaceLanguage')) {
            // 语言的名字用它自己的写法（壳给的名单），不跟着界面语言变。换语言前壳会再问一次，取消了下拉框画回原来的
            card.appendChild(selectRow({
                key: 'interfaceLanguage', watch: ['interfaceLanguageOptions'],
                titleKey: 'avatarMenu.settings.appearance.language', title: '界面语言',
                // 同一张卡里别的行（主题、聊天框字体）都没有说明，这一句放在鼠标提示里
                tipKey: 'avatarMenu.settings.appearance.languageHint', tip: '换了以后，她说话的语言也跟着换',
                load: () => {
                    const items = sget('interfaceLanguageOptions');
                    return Array.isArray(items) ? items : [];
                }
            }));
        }
    }

    // 她的页面够不着时（见 herSection），「外观」里还能改的是存在壳里的这几项
    function buildAppearanceSectionAway(manager, prefix, pane) {
        const followsSystem = savailable('appearanceMode');
        if (!followsSystem && !hasAppearanceDesktopRows()) return;
        const card = groupCard();
        pane.appendChild(card);
        if (followsSystem) card.appendChild(themeRow());
        appendAppearanceDesktopRows(card);
    }

    function buildAppearanceSection(manager, prefix, pane) {
        const card = groupCard();
        pane.appendChild(card);
        card.appendChild(themeRow());
        const percent = (value) => `${value}%`;
        if (savailable('menuOpacity')) {
            card.appendChild(sliderRow({
                key: 'menuOpacity', preview: true,
                titleKey: 'avatarMenu.settings.appearance.menuOpacity', title: '菜单不透明度',
                min: 0, max: 100, step: 5, format: percent
            }));
        }
        if (savailable('chatOpacity')) {
            card.appendChild(sliderRow({
                key: 'chatOpacity', preview: true,
                titleKey: 'avatarMenu.settings.appearance.chatOpacity', title: '聊天条不透明度',
                min: 0, max: 100, step: 5, format: percent
            }));
        }
        appendAppearanceDesktopRows(card);
        if (document.getElementById('neko-theme-package')) {
            card.appendChild(linkRow({
                titleKey: 'themePackages.title', title: '主题包',
                onClick: () => openMenuTarget(manager, MENU_TARGETS.themePackages)
            }));
        }
    }

    // 账号（桌面端）：壳登录的就是喵宇宙的那个账号（后端的 /api/card-drop/oauth/*，社区统一账号），所以放在这里。
    // 登录是壳去打开浏览器；退出前壳会再问一次。登录状态由壳推过来，这一行跟着重画
    function buildAccountCard(pane) {
        if (!savailable('desktopAccount')) return;
        const account = () => sget('desktopAccount') || {};
        const card = groupCard();
        pane.appendChild(card);
        const row = actionRow({
            titleKey: 'avatarMenu.settings.social.account', title: '喵宇宙账号',
            hintKey: 'avatarMenu.settings.social.accountSignedOut', hint: '还没有登录',
            buttonKey: 'avatarMenu.settings.social.accountLogin', button: '登录',
            watch: ['desktopAccount'],
            isDisabled: () => account().busy === true,
            onClick: () => srun(account().loggedIn === true ? 'accountLogout' : 'accountLogin')
        });
        row.classList.add('nk-setrow--account');
        const avatar = el('span', 'nk-set__avatar');
        avatar.setAttribute('aria-hidden', 'true');
        row.insertBefore(avatar, row.firstChild);
        const title = row.querySelector('.nk-setrow__title');
        const hint = row.querySelector('.nk-setrow__hint');
        // plain：账号自己的名字、邮箱。它不是文案，不能带文案键（多语言模块会按键把它刷掉）
        const say = (node, key, fallback, plain) => {
            node.textContent = plain !== undefined ? plain : tr(key, fallback);
            if (plain === undefined && key) node.setAttribute('data-i18n', key);
            else node.removeAttribute('data-i18n');
        };
        const rowSync = row._nkSync;
        let profileReady = false;
        row._nkSync = () => {
            rowSync();
            const current = account();
            const signedIn = current.loggedIn === true;
            row._nkSetButton(
                signedIn ? 'avatarMenu.settings.social.accountLogout' : 'avatarMenu.settings.social.accountLogin',
                signedIn ? '退出登录' : '登录'
            );
            // 搜索只需要按钮文案。首次进入喵宇宙前，壳推送账号变化也不加载头像。
            if (!profileReady) return;
            const contact = String(current.email || current.phone || '');
            const name = signedIn ? String(current.displayName || contact) : '';
            if (signedIn && name) say(title, '', '', name);
            else say(title, 'avatarMenu.settings.social.account', '喵宇宙账号');
            if (!signedIn) say(hint, 'avatarMenu.settings.social.accountSignedOut', '还没有登录');
            else if (contact && contact !== name) say(hint, '', '', contact);
            else say(hint, 'avatarMenu.settings.social.accountSignedIn', '已登录');
            // 头像：有图用图；壳给的是一个色相（'hue:数字'）就用那个颜色垫底；都没有就是名字的第一个字
            const image = signedIn && typeof current.avatarUrl === 'string' ? current.avatarUrl : '';
            const initial = (name.trim().slice(0, 1) || 'N').toUpperCase();
            const stamp = JSON.stringify([initial, image]);
            if (avatar.getAttribute('data-nk-avatar') === stamp) return;
            avatar.setAttribute('data-nk-avatar', stamp);
            avatar.textContent = initial;
            avatar.style.removeProperty('background-color');
            avatar.style.removeProperty('color');
            if (/^hue:\d{1,3}$/.test(image) && Number(image.slice(4)) <= 360) {
                const hue = Number(image.slice(4));
                avatar.style.backgroundColor = `hsl(${hue} 65% 85%)`;
                avatar.style.color = `hsl(${hue} 45% 28%)`;
            } else if (/^https?:\/\//i.test(image)) {
                const picture = document.createElement('img');
                picture.alt = '';
                picture.referrerPolicy = 'no-referrer';
                picture.addEventListener('error', () => picture.remove(), { once: true });
                picture.src = image;
                avatar.appendChild(picture);
            }
        };
        onFirstShow(pane, () => {
            profileReady = true;
            row._nkSync();
        });
        if (!profileReady) row._nkSync();
        card.appendChild(row);
    }

    function buildSocialSection(manager, prefix, pane) {
        buildAccountCard(pane);
        const entry = groupCard();
        pane.appendChild(entry);
        const entryChecks = checkGrid(entry);
        if (savailable('communityEntryHidden')) {
            entryChecks.appendChild(checkCell({
                key: 'communityEntryHidden',
                titleKey: 'settings.toggles.hideCommunityEntry', title: '隐藏喵宇宙入口',
                hintKey: 'avatarMenu.settings.social.hideEntryHint', hint: '只收起她身边那颗圆钮'
            }));
        }
        // 掉券是喵宇宙的东西，放在喵宇宙分区
        entryChecks.appendChild(checkCell({
            key: 'forgeDropEffectsEnabled',
            titleKey: 'settings.toggles.forgeDropEffects', title: '掉券动画与音效',
            hintKey: 'avatarMenu.settings.social.forgeDropHint', hint: '掉落喵宇宙锻造券时的动画和提示音'
        }));
        // 串门：发布总闸开着才显示。显不显示看读写层（串门开关可用 = 总闸开着）：她页面里由串门模块探到，
        // 独立设置窗里由壳从她页面读来；总闸探完会通知读写层，这张卡跟着显隐。整组是一张卡，「串门」这个开关就是卡头
        const visit = window.nekoVisitSettings;
        const entryAttr = (visit && visit.ENTRY_ATTR) || 'data-neko-visit-settings-entry';
        const visitCard = groupCard();
        visitCard.setAttribute(entryAttr, '');
        visitCard._nkSync = () => { visitCard.style.display = savailable('visitEnabled') ? '' : 'none'; };
        visitCard._nkSync();
        follow(visitCard, ['visitEnabled']);
        pane.appendChild(visitCard);
        const visitEnabled = switchRow({
            prefix, legacyId: 'visit-enabled',
            key: 'visitEnabled',
            titleKey: 'visit.settings.groupTitle', title: '串门',
            hintKey: 'avatarMenu.settings.social.visitHint', hint: '她可以去别人家串门，也能接待来访',
            tipKey: 'visit.settings.enabledTooltip'
        });
        visitEnabled.classList.add('nk-setrow--head');
        visitCard.appendChild(visitEnabled);
        const visitVoice = checkCell({
            prefix, legacyId: 'visit-voice',
            key: 'visitVoiceEnabled',
            titleKey: 'visit.settings.voice', title: '串门时出声',
            hintKey: 'avatarMenu.settings.social.visitVoiceHint', hint: '她在别人家说的话，你在家也听得见',
            tipKey: 'visit.settings.voiceTooltip'
        });
        checkGrid(visitCard).appendChild(visitVoice);
        // 出镜构图、画质、自我介绍：读写还是串门模块自己的，这里只按统一的行来摆（原来是它塞进来的一块旧控件，右边对不齐）
        if (savailable('visitCrop')) {
            visitCard.appendChild(trackRow({
                key: 'visitCrop',
                titleKey: 'visit.settings.crop', title: '构图',
                ordered: false,
                options: [
                    { value: 'upper', labelKey: 'visit.settings.cropUpper', label: '上半身' },
                    { value: 'full', labelKey: 'visit.settings.cropFull', label: '全身' }
                ]
            }));
        }
        const tierRow = rowShell('nk-setrow', { titleKey: 'visit.settings.tier', title: '画质' });
        const tierCtl = el('div', 'nk-setrow__ctl');
        const tierValue = el('span', 'nk-setrow__value', '—');
        tierValue.setAttribute('data-neko-visit-tier', '');   // 串门模块探到档位后按这个属性填值
        tierCtl.appendChild(tierValue);
        tierRow.appendChild(tierCtl);
        visitCard.appendChild(tierRow);
        if (visit && typeof visit.appendPanelExtras === 'function') {
            // 「串门自我介绍」的入口只有串门模块自己会建：建在页面外面，这里放一行链接去点它
            const holder = el('div');
            visit.appendPanelExtras(holder, manager);
            const persona = holder.querySelector('[data-neko-visit-persona-button]');
            if (persona) {
                visitCard.appendChild(linkRow({
                    titleKey: 'visit.settings.persona', title: '串门自我介绍',
                    external: false,
                    onClick: () => persona.click()
                }));
            }
        }
        if (visit && typeof visit.revealEntries === 'function') void visit.revealEntries();
    }

    function buildAdvancedSection(manager, prefix, pane) {
        pane.appendChild(textNode('p', 'nk-set__lead', 'avatarMenu.settings.advanced.lead', '这些一般不用动'));

        const chat = groupCard('avatarMenu.settings.nav.chat', '对话');
        pane.appendChild(chat);
        const chatChecks = checkGrid(chat);
        chat.appendChild(replyLimitRow());
        chat.appendChild(sliderRow({
            titleKey: 'settings.interval.chatIntervalBase', title: '最低间隔',
            hintKey: 'avatarMenu.settings.advanced.chatIntervalHint', hint: '两次主动搭话之间至少隔多久',
            min: 10, max: 120, step: 5, format: secondsText,
            key: 'proactiveChatInterval'
        }));
        chat.appendChild(sliderRow({
            titleKey: 'settings.interval.visionInterval', title: '感知间隔',
            hintKey: 'avatarMenu.settings.advanced.visionIntervalHint', hint: '「看屏幕」开着时，她隔多久看一眼',
            min: 5, max: 120, step: 5, format: secondsText,
            key: 'proactiveVisionInterval'
        }));
        chatChecks.appendChild(checkCell({
            titleKey: 'settings.toggles.activityContextPrompt', title: '屏幕分享情境提示',
            hintKey: 'avatarMenu.settings.advanced.activityPromptHint', hint: '进入工作或娱乐状态时，问你要不要调整',
            tipKey: 'settings.toggles.activityContextPromptTooltip',
            key: 'activityContextPromptEnabled'
        }));
        // 凝神模式、自动想起记忆、自然表达：默认都开着，一般不用动。留在这里，是给以前关过的人一个找得到的地方
        // 完整的说明放在鼠标移上去的提示里
        chatChecks.appendChild(checkCell({
            key: 'focusCognitionEnabled',
            titleKey: 'settings.toggles.focusCognition', title: '凝神模式',
            hintKey: 'avatarMenu.settings.advanced.focusCognitionHint', hint: '聊到沉重或复杂的话题时，她会想得更深',
            tipKey: 'settings.toggles.focusCognitionTooltip'
        }));
        chatChecks.appendChild(checkCell({
            key: 'autoMemoryRecallEnabled',
            titleKey: 'settings.toggles.autoMemoryRecall', title: '自动想起记忆',
            hintKey: 'avatarMenu.settings.advanced.autoMemoryRecallHint', hint: '回复前先想起和这句话有关的往事',
            tipKey: 'settings.toggles.autoMemoryRecallTooltip'
        }));
        chatChecks.appendChild(checkCell({
            key: 'slopFilterEnabled',
            titleKey: 'settings.toggles.slopFilter', title: '自然表达',
            hintKey: 'avatarMenu.settings.advanced.slopFilterHint', hint: '少一些重复和套路化的说法',
            tipKey: 'settings.toggles.slopFilterTooltip'
        }));


        const avatar = groupCard('avatarMenu.settings.nav.avatar', '形象');
        pane.appendChild(avatar);
        const avatarChecks = checkGrid(avatar);
        avatarChecks.appendChild(checkCell({
            titleKey: 'settings.toggles.lockedHoverFade', title: '锁定悬停淡化',
            hintKey: 'avatarMenu.settings.advanced.hoverFadeHint', hint: '锁定后鼠标移上去，她变成半透明',
            key: 'lockedHoverFadeEnabled'
        }));
        avatarChecks.appendChild(checkCell({
            key: 'modelClickShakeEnabled',
            titleKey: 'settings.toggles.modelClickShake', title: '点击颤动反馈',
            hintKey: 'avatarMenu.settings.advanced.clickShakeHint', hint: '点她一下，她会抖一抖'
        }));
        if (savailable('yarnMass')) {
            avatar.appendChild(sliderRow({
                key: 'yarnMass', preview: true,
                titleKey: 'settings.toggles.yarnMass', title: '毛线球重量',
                hintKey: 'avatarMenu.settings.advanced.yarnMassHint', hint: '仅在重力猫猫模式下生效',
                min: 0.2, max: 5, step: 0.05, format: (value) => Number(value).toFixed(2)
            }));
        }

        // 喵能力自己的设置在它的控制台里；这里只管她身边那块面板上出不出它那一行
        if (savailable('powerEntryHidden')) {
            const power = groupCard('buttons.agentTools', '喵能力');
            pane.appendChild(power);
            checkGrid(power).appendChild(checkCell({
                key: 'powerEntryHidden',
                titleKey: 'settings.toggles.hidePowerEntry', title: '隐藏喵能力入口',
                hintKey: 'avatarMenu.settings.advanced.hidePowerEntryHint', hint: '只收起面板里那一行，开着的照常跑',
                tipKey: 'avatarMenu.settings.advanced.hidePowerEntryTip'
            }));
        }

        buildSubtitleCard(pane);
    }

    // 字幕翻译成哪种语言。语言的名字用它自己的写法，不跟着界面语言变
    const SUBTITLE_LANGUAGES = [
        { value: 'zh', label: '中文' },
        { value: 'en', label: 'English' },
        { value: 'ja', label: '日本語' },
        { value: 'ko', label: '한국어' },
        { value: 'ru', label: 'Русский' },
        { value: 'es', label: 'Español' },
        { value: 'pt', label: 'Português' }
    ];
    const SUBTITLE_FONT_SIZES = [
        { value: 16, labelKey: 'subtitle.settings.fontSizeSmall', label: '小号' },
        { value: 21, labelKey: 'subtitle.settings.fontSizeSmaller', label: '较小' },
        { value: 26, labelKey: 'subtitle.settings.fontSizeDefault', label: '默认' },
        { value: 34, labelKey: 'subtitle.settings.fontSizeLarger', label: '较大' },
        { value: 44, labelKey: 'subtitle.settings.fontSizeLarge', label: '大号' }
    ];
    const SUBTITLE_COLORS = [
        { value: 'default', labelKey: 'subtitle.settings.colorSchemeDefault', label: '默认' },
        { value: 'red', labelKey: 'subtitle.settings.colorSchemeRed', label: '红' },
        { value: 'orange', labelKey: 'subtitle.settings.colorSchemeOrange', label: '橙' },
        { value: 'yellow', labelKey: 'subtitle.settings.colorSchemeYellow', label: '黄' },
        { value: 'green', labelKey: 'subtitle.settings.colorSchemeGreen', label: '绿' },
        { value: 'blue', labelKey: 'subtitle.settings.colorSchemeBlue', label: '蓝' },
        { value: 'indigo', labelKey: 'subtitle.settings.colorSchemeIndigo', label: '靛' },
        { value: 'violet', labelKey: 'subtitle.settings.colorSchemeViolet', label: '紫' }
    ];

    // 字幕：把她说的话翻译成字幕。字幕条自己的小面板里也能调，这里在「进阶」里再放一份。
    // 总开关是卡头；下面几项只在它开着时起作用，关着时变淡（仍然能调，方便先配好再开）
    function buildSubtitleCard(pane) {
        const card = groupCard();
        pane.appendChild(card);
        const syncCard = () => card.setAttribute('data-nk-off', sget('subtitleEnabled') === true ? 'false' : 'true');
        const master = switchRow({
            key: 'subtitleEnabled',
            titleKey: 'subtitle.enable', title: '字幕翻译',
            hintKey: 'avatarMenu.settings.advanced.subtitleHint', hint: '把她说的话翻译成字幕',
            after: syncCard
        });
        const masterSync = master._nkSync;
        master._nkSync = () => { masterSync(); syncCard(); };
        master.classList.add('nk-setrow--head');
        card.appendChild(master);
        syncCard();
        // 字号、配色、不透明度、弹幕模式是字幕条自己保管的：页面上没有字幕模块时不显示
        const looks = savailable('subtitleFontSize');
        if (looks) {
            checkGrid(card).appendChild(checkCell({
                key: 'subtitleDanmakuMode',
                titleKey: 'subtitle.settings.danmakuMode', title: '弹幕模式'
            }));
        }
        card.appendChild(selectRow({
            key: 'userLanguage',
            titleKey: 'avatarMenu.settings.advanced.subtitleLanguage', title: '字幕语言',
            load: () => SUBTITLE_LANGUAGES
        }));
        if (!looks) return;
        card.appendChild(trackRow({
            key: 'subtitleFontSize',
            titleKey: 'avatarMenu.settings.advanced.subtitleFontSize', title: '字号',
            options: SUBTITLE_FONT_SIZES
        }));
        card.appendChild(selectRow({
            key: 'subtitleColorScheme',
            titleKey: 'subtitle.settings.colorScheme', title: '配色',
            load: () => SUBTITLE_COLORS
        }));
        card.appendChild(sliderRow({
            key: 'subtitleOpacity',
            titleKey: 'subtitle.settings.opacity', title: '不透明度',
            min: 0, max: 100, step: 5, format: (value) => `${value}%`
        }));
    }

    // ── 她不在桌面上的时候 ──────────────────────────────────
    // 桌面端独立的设置窗口里，她的那一组设置其实存在她所在的页面里，壳是去那边读写的。
    // 她的页面够不着时（服务器模式下她被收起来了，或者页面还没加载完），这些行读到的只是默认值、写也写不进去：
    // 不建它们，换成一句说明；存在壳自己那里的几项（聊天窗口、启动形态、界面语言、账号……）照常能改。
    // 浏览器里、她自己的页面里没有 petAvailable 这个键，永远不算「不在」
    const petAway = () => savailable('petAvailable') && sget('petAvailable') !== true;

    // build：平时这一区怎么建；buildAway：她不在时还能改的那几项（没有就只有一句说明）
    function herSection(build, buildAway) {
        return (manager, prefix, container) => {
            let away = petAway();
            const render = () => {
                // 分区的大标题留着，其余按现在的情况重建
                if (container._nkFirstShow) container._nkFirstShow.length = 0;
                Array.from(container.children).forEach((child) => {
                    if (!child.classList.contains('nk-set__title')) child.remove();
                });
                if (away) {
                    const note = textNode('p', 'nk-set__lead', 'avatarMenu.settings.petAway', '她现在不在桌面上，这些设置要等她回来才能改');
                    container.appendChild(note);
                    if (typeof buildAway === 'function') buildAway(manager, prefix, container);
                    // 下面还留着几项能改的（存在壳里的）：说明换成「其余的」，不然和下面的行对不上
                    if (container.lastElementChild !== note) {
                        note.textContent = tr('avatarMenu.settings.petAwaySome', '她现在不在桌面上，其余的设置要等她回来才能改');
                        note.setAttribute('data-i18n', 'avatarMenu.settings.petAwaySome');
                    }
                } else {
                    build(manager, prefix, container);
                }
                if (window.NekoUI) {
                    if (typeof window.NekoUI.fitChecks === 'function') window.NekoUI.fitChecks(container);
                    if (typeof window.NekoUI.fitTracks === 'function') window.NekoUI.fitTracks(container);
                }
            };
            render();
            if (!savailable('petAvailable')) return;
            // 她回来了、又走了：这一区整个重建。分区是先建好、紧接着才放进页面的；过了这一拍还不在页面上，就是窗口已经关了
            let placed = false;
            setTimeout(() => { placed = true; }, 0);
            const off = store().subscribe(() => {
                if (!container.isConnected) {
                    if (placed) off();
                    return;
                }
                const next = petAway();
                if (next === away) return;
                away = next;
                render();
            });
        };
    }

    const SECTIONS = [
        { id: 'chat', icon: 'chat', titleKey: 'avatarMenu.settings.nav.chat', title: '对话', build: herSection(buildChatSection, (manager, prefix, pane) => buildChatWindowCard(pane)) },
        { id: 'voice', icon: 'mic', titleKey: 'avatarMenu.settings.nav.voice', title: '语音', build: herSection(buildVoiceSection, (manager, prefix, pane) => buildVoiceCallCard(pane)) },
        { id: 'avatar', icon: 'cat', titleKey: 'avatarMenu.settings.nav.avatar', title: '形象', build: herSection(buildAvatarSection, buildAvatarSectionAway) },
        { id: 'privacy', icon: 'shield', titleKey: 'avatarMenu.settings.nav.privacy', title: '隐私', build: herSection(buildPrivacySection) },
        { id: 'character', icon: 'user', titleKey: 'avatarMenu.quick.tiles.character', title: '角色', build: herSection(buildCharacterSection) },
        { id: 'appearance', icon: 'palette', titleKey: 'avatarMenu.quick.tiles.appearance', title: '外观', build: herSection(buildAppearanceSection, buildAppearanceSectionAway) },
        { id: 'social', icon: 'planet', titleKey: 'buttons.social', title: '喵宇宙', build: herSection(buildSocialSection, (manager, prefix, pane) => buildAccountCard(pane)) },
        { id: 'advanced', icon: 'sliders', titleKey: 'avatarMenu.settings.nav.advanced', title: '进阶', build: herSection(buildAdvancedSection) }
    ];

    // 另外登记进来的分区（「桌面」「快捷键」「关于」在 avatar-ui-menu-app.js 里）。
    // group: 'app' 的排在导航的细线下面：上面一组是她的设置，下面一组是这台电脑上这个程序的设置。
    // available 返回 false 的分区这一次打开时不出现（快捷键只有桌面端有）
    function registerSection(section) {
        if (!section || !section.id || typeof section.build !== 'function') return;
        const at = SECTIONS.findIndex((candidate) => candidate.id === section.id);
        if (at >= 0) { SECTIONS[at] = section; return; }
        // after：排在哪个分区后面（「快捷键」要排在「桌面」和「关于」中间，而它的文件是最后加载的）
        const anchor = section.after ? SECTIONS.findIndex((candidate) => candidate.id === section.after) : -1;
        if (anchor >= 0) SECTIONS.splice(anchor + 1, 0, section);
        else SECTIONS.push(section);
    }

    function visibleSections() {
        const usable = SECTIONS.filter((section) => {
            if (typeof section.available !== 'function') return true;
            try { return section.available() === true; } catch (_) { return false; }
        });
        // 她的设置在前，程序的设置在后；各组里按登记的先后
        return usable.filter((section) => section.group !== 'app').concat(usable.filter((section) => section.group === 'app'));
    }

    // ── 设置搜索 ────────────────────────────────────────────

    // 只取设置名称和说明。控件的值（设备名、域名等）以及账号的个人资料不参与搜索。
    const searchText = (text) => text.normalize('NFKC').toLowerCase().trim();
    function searchSettings(sections, ensureSection, query) {
        const terms = query.split(/\s+/);
        const matches = [];
        for (const section of sections) {
            const container = ensureSection(section, true);
            const category = tr(section.titleKey, section.title);
            for (const target of container.querySelectorAll('.nk-setrow, .nk-check, .nk-topic, .nk-set__card, .nk-disclosure__head')) {
                // 折叠组可以在跳转时展开。涉及功能开关、平台或权限而隐藏的项则跳过。
                if (target.closest('[hidden]:not(.nk-set__section, .nk-disclosure__body), [style*="display: none"]')) continue;
                const account = target.classList.contains('nk-setrow--account');
                const title = account ? tr('avatarMenu.settings.social.account', '喵宇宙账号')
                    : target.querySelector('.nk-setrow__title, .nk-check__title, .nk-topic > label, .nk-set__card-title, .nk-disclosure__title')?.textContent;
                if (!title) continue;
                const hint = account ? target.querySelector('.nk-btn')?.textContent
                    : target.querySelector('.nk-setrow__hint:not([hidden]), .nk-check__hint, .nk-set__card-hint, .nk-disclosure__hint')?.textContent;
                const name = searchText(title);
                const text = searchText([title, hint, target.title].join(' '));
                if (!terms.every((term) => text.includes(term))) continue;
                const rank = name === query ? 0 : name.includes(query) ? 1 : 2;
                matches.push({ target, section, category, title, hint: hint || target.title, rank });
            }
        }
        return matches.sort((a, b) => a.rank - b.rank);
    }

    function buildSettingsSearch(box, pane, sections, ensureSection, show) {
        const key = 'avatarMenu.settings.search.';
        const field = window.NekoUI.createField({
            className: 'nk-set__search', placeholderKey: key + 'placeholder', placeholder: '搜索全部设置',
            ariaLabelKey: key + 'placeholder', ariaLabel: '搜索全部设置'
        });
        const input = field.input;
        input.type = 'search';
        field.element.insertBefore(icon('search'), input);
        const platform = navigator.userAgentData?.platform || navigator.platform || '';
        const shortcut = el('kbd', '', /mac/i.test(platform) ? '⌘ + F' : 'Ctrl + F');
        shortcut.setAttribute('aria-hidden', 'true');
        field.element.appendChild(shortcut);
        box.appendChild(field.element);
        const list = el('div', 'nk-set__results');
        list.id = SETTINGS_ROOT_ID + '-results';
        list.hidden = true;
        list.setAttribute('role', 'listbox');
        list.setAttribute('aria-label', tr(key + 'placeholder', '搜索全部设置'));
        list.setAttribute('data-i18n-aria', key + 'placeholder');
        input.setAttribute('role', 'combobox');
        input.setAttribute('aria-autocomplete', 'list');
        input.setAttribute('aria-expanded', 'false');
        input.setAttribute('aria-controls', list.id);
        input.setAttribute('aria-keyshortcuts', 'Control+f Meta+f');
        box.appendChild(list);

        let matches = [];
        let active = -1;
        let jumpedByEnter = false;
        let highlighted = null;
        let timer;
        const clearHighlight = () => {
            clearTimeout(timer);
            if (highlighted) highlighted.classList.remove('nk-set__match');
            highlighted = null;
        };
        const reset = (clear = true) => {
            if (observer) observer.disconnect();
            list.hidden = true;
            list.replaceChildren();
            matches = [];
            active = -1;
            if (clear) input.value = '';
            input.setAttribute('aria-expanded', 'false');
            input.removeAttribute('aria-activedescendant');
        };
        const jump = (item, byKeyboard) => {
            if (!item || !item.target.isConnected) return;
            const { target, section } = item;
            show(section.id);
            // 自定义服务地址等设置嵌在多层折叠组里。先打开外层，内层才能按实际宽度排版。
            const folds = [];
            for (let parent = target.parentElement; parent && parent !== pane; parent = parent.parentElement) {
                if (parent.matches('.nk-disclosure__body[hidden]')) folds.push(parent);
            }
            for (const fold of folds.reverse()) fold.previousElementSibling.click();
            target.scrollIntoView({ block: 'center', inline: 'nearest' });
            // 档位线聚焦当前档，音量跳过静音按钮聚焦滑块。登录、重置等操作先定位到行，按 Tab 再选中按钮。
            const control = target.matches('button, [tabindex="0"]') ? target
                : target.querySelector(':is(input, button, [tabindex="0"])'
                    + ':not(.nk-btn, .nk-mutebtn, :disabled, [hidden], [type="hidden"], [tabindex="-1"], [inert], [inert] *)');
            if (!control) target.tabIndex = -1;
            const focus = control || target;
            // 鼠标点结果时不要继承搜索框的键盘焦点框。键盘跳转则把定位条留到焦点移走。
            focus.focus({ preventScroll: true, focusVisible: byKeyboard && !!control });
            if (control && control.matches(':focus-visible')) target.classList.add('nk-set__match-focus');
            focus.addEventListener('blur', () => target.classList.remove('nk-set__match', 'nk-set__match-focus'), { once: true });
            highlighted = target;
            target.classList.add('nk-set__match');
            timer = setTimeout(clearHighlight, 2000);
        };
        const select = (index) => {
            if (active >= 0) list.children[active].setAttribute('aria-selected', 'false');
            active = index;
            const option = list.children[index];
            option.setAttribute('aria-selected', 'true');
            input.setAttribute('aria-activedescendant', option.id);
            option.scrollIntoView({ block: 'nearest' });
        };
        const render = (preserveSelection = false) => {
            const query = searchText(input.value);
            if (!query) { reset(false); return; }
            const next = searchSettings(sections, ensureSection, query);
            if (preserveSelection && !list.hidden && next.length === matches.length && next.every((item, i) =>
                item.target === matches[i].target && item.title === matches[i].title
                && item.hint === matches[i].hint && item.category === matches[i].category)) return;
            const selected = preserveSelection ? matches[active]?.target : null;
            matches = next;
            active = -1;
            input.removeAttribute('aria-activedescendant');
            list.replaceChildren();
            matches.forEach((item, i) => {
                const option = el('div', 'nk-set__result');
                option.id = list.id + '-' + i;
                option.setAttribute('role', 'option');
                option.appendChild(el('span', 'nk-set__result-title', item.title));
                option.appendChild(el('span', 'nk-set__result-category', item.category));
                if (item.hint) option.appendChild(el('span', 'nk-set__result-hint', item.hint));
                option.addEventListener('click', (event) => jump(item, event.detail === 0));
                list.appendChild(option);
            });
            if (!matches.length) {
                const empty = textNode('div', 'nk-set__empty', key + 'empty', '没有找到相关设置');
                empty.setAttribute('role', 'status');
                list.appendChild(empty);
            }
            list.hidden = false;
            input.setAttribute('aria-expanded', 'true');
            list.scrollTop = 0;
            if (matches.length) select(Math.max(0, matches.findIndex((item) => item.target === selected)));
        };
        // 异步更新可用性或说明时跟住选中的设置，用户改搜索词时从第一项开始。
        const observer = typeof MutationObserver === 'function' ? new MutationObserver(() => render(true)) : null;
        input.addEventListener('input', () => {
            const opening = list.hidden;
            render();
            if (opening && observer && !list.hidden) {
                observer.observe(pane, { subtree: true, childList: true, attributes: true, attributeFilter: ['hidden', 'style'] });
            }
        });
        list.addEventListener('mousedown', (event) => event.preventDefault());
        input.addEventListener('blur', () => reset());
        const handleKey = (event) => {
            // 跳转后焦点已经移到控件上，拦住同一次按键的连发，避免切换开关或点击按钮。
            if (event.key === 'Enter') {
                if (event.repeat && jumpedByEnter) return true;
                jumpedByEnter = false;
            }
            if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey
                && (event.key === 'f' || event.key === 'F'
                    || (event.code === 'KeyF' && !/^\p{Script=Latin}$/u.test(event.key)))) {
                pane.querySelector('.nk-select[aria-expanded="true"]')?.click();
                input.focus();
                input.select();
            } else if (event.key === 'Escape' && !list.hidden) {
                reset();
            } else if (event.target === input && matches.length && event.key === 'Enter') {
                jumpedByEnter = true;
                jump(matches[active], true);
            } else if (event.target === input && matches.length && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
                select((active + (event.key === 'ArrowDown' ? 1 : -1) + matches.length) % matches.length);
            } else return false;
            return true;
        };
        return { handleKey, clear: () => { reset(); clearHighlight(); } };
    }

    // ── 「设置」窗口本体 ────────────────────────────────────

    let activeWindow = null;
    // 正在播收起动效、还没从页面上摘掉的那个窗口
    let leavingRoot = null;

    function dropLeavingRoot() {
        if (!leavingRoot) return;
        const root = leavingRoot;
        leavingRoot = null;
        root.remove();
    }

    // immediate：不播收起动效，马上摘掉。换模型、她离开时用（窗口里的旧开关项马上要被重建）
    function closeSettings(immediate) {
        if (!activeWindow) {
            if (immediate === true) dropLeavingRoot();
            return false;
        }
        const current = activeWindow;
        activeWindow = null;
        document.removeEventListener('keydown', current.onKeydown, true);
        if (typeof current.cleanup === 'function') current.cleanup();
        dropLeavingRoot();
        const root = current.root;
        if (immediate === true) {
            root.remove();
        } else {
            // 从这一刻起它已经不算「开着」：id 让出来，不接鼠标，只是把收起动效播完
            root.removeAttribute('id');
            root.setAttribute('aria-hidden', 'true');
            leavingRoot = root;
            window.NekoUI.playLeave(root, () => {
                if (leavingRoot === root) leavingRoot = null;
                root.remove();
            }, { className: 'is-leaving' });
        }
        if (current.returnFocus && typeof current.returnFocus.focus === 'function' && current.returnFocus.isConnected) {
            try { current.returnFocus.focus({ preventScroll: true }); } catch (_) {}
        }
        window.dispatchEvent(new CustomEvent('neko-settings-window-closed'));
        return true;
    }

    // 桌面端：设置是壳的一个独立窗口（能拖、能放到别的显示器），她身边的入口只负责请壳把它打开。
    // 新手教程要指着页内的设置项讲，教程进行中留在页内；壳没开出来、打不开，也留在页内
    function openDesktopSettingsWindow(sectionId) {
        const host = window.nekoDesktopSettingsWindow;
        if (!host || typeof host.open !== 'function' || window.isInTutorial === true) return null;
        try { return Promise.resolve(host.open(sectionId || 'chat')).then((opened) => opened === true, () => false); } catch (_) { return null; }
    }

    function openSettings(manager, prefix, sectionId) {
        const handedOver = manager ? openDesktopSettingsWindow(sectionId) : null;
        if (handedOver) {
            if (typeof manager.closePopupById === 'function') manager.closePopupById('settings');
            handedOver.then((opened) => { if (!opened) openSettingsHere(manager, prefix, sectionId); });
            return null;
        }
        return openSettingsHere(manager, prefix, sectionId);
    }

    function openSettingsHere(manager, prefix, sectionId) {
        // 旧开关项的 id 全页只能有一份：上一个窗口不管是开着还是正在收起，都先摘干净
        closeSettings(true);
        // 快捷面板先收起来，免得和窗口叠在一起（教程进行中它不让关，那就留着）
        if (manager && typeof manager.closePopupById === 'function') manager.closePopupById('settings');

        // neko-dialog-overlay：桌面端透明窗口靠这个类名判断「整窗可点」，否则点击会穿到桌面
        // 画质、跟踪鼠标这两项写的时候要通知当前形象
        if (store()) store().bindManager(manager || null);

        const root = el('div', 'nk nk-set-scrim neko-dialog-overlay');
        root.id = SETTINGS_ROOT_ID;
        root.setAttribute('data-nk-owner', prefix);
        // 下拉列表挂在这一层里：跟着窗口一起摘掉，桌面端的透明窗口也认它是能点的区域
        root.setAttribute('data-nk-menu-host', '');

        const panel = el('section', 'nk-panel nk-panel--solid nk-set');
        panel.setAttribute('role', 'dialog');
        panel.setAttribute('aria-modal', 'true');
        panel.setAttribute('aria-label', tr('avatarMenu.quick.tiles.settings', '设置'));

        const bar = el('header', 'nk-titlebar');
        const title = el('div', 'nk-titlebar__title');
        title.appendChild(el('i', 'nk-star'));
        title.appendChild(textNode('span', '', 'avatarMenu.quick.tiles.settings', '设置'));
        bar.appendChild(title);
        const searchBox = el('div', 'nk-set__searchbox');
        bar.appendChild(searchBox);
        const barCtl = el('div', 'nk-titlebar__ctl');
        const closeButton = el('button', 'nk-winbtn nk-winbtn--close');
        closeButton.type = 'button';
        closeButton.setAttribute('aria-label', tr('common.close', '关闭'));
        closeButton.setAttribute('data-i18n-aria', 'common.close');
        closeButton.appendChild(icon('x'));
        onActivate(closeButton, () => closeSettings());
        barCtl.appendChild(closeButton);
        bar.appendChild(barCtl);
        panel.appendChild(bar);

        const body = el('div', 'nk-set__body');
        const nav = el('nav', 'nk-set__nav');
        nav.setAttribute('aria-label', tr('avatarMenu.quick.tiles.settings', '设置'));
        const pane = el('div', 'nk-set__pane');
        body.appendChild(nav);
        body.appendChild(pane);
        panel.appendChild(body);
        // 窗口自己要裁切圆角，猫耳伸在它外面：外面套一层只管尺寸的框，耳朵和窗口都放在里面
        const frame = el('div', 'nk-set__frame');
        frame.appendChild(window.NekoUI.createEars());
        frame.appendChild(panel);
        root.appendChild(frame);

        // 分区第一次点到或搜索时才建。搜索和导航共用原件，旧开关项的 id 全页只能有一份。
        const built = Object.create(null);
        const navButtons = Object.create(null);
        const sections = visibleSections();
        let shown = null;
        const ensureSection = (section, forSearch = false) => {
            if (!built[section.id]) {
                const container = el('div', 'nk-set__section');
                container.setAttribute('data-nk-section', section.id);
                if (forSearch) {
                    container.hidden = true;
                    container._nkFirstShow = [];
                }
                // 内容区顶上的大标题：这一屏唯一的大字（细的宋体，30px），和 15px 的设置名拉开落差
                container.appendChild(textNode('h2', 'nk-set__title', section.titleKey, section.title));
                section.build(manager, prefix, container);
                pane.appendChild(container);
                built[section.id] = container;
            }
            return built[section.id];
        };
        const show = (id) => {
            const section = sections.find((candidate) => candidate.id === id) || sections[0];
            search.clear();
            const current = ensureSection(section);
            sections.forEach((candidate) => {
                if (built[candidate.id]) built[candidate.id].hidden = candidate.id !== section.id;
                navButtons[candidate.id].toggleAttribute('aria-current', false);
                navButtons[candidate.id].classList.remove('nk-starcorner');
                const glyph = navButtons[candidate.id].querySelector(':scope > .nk-icon');
                if (glyph) glyph.classList.toggle('nk-icon--mono', candidate.id === section.id);   // 点亮的那一项：入口图标收成一个颜色（亮起认的是 aria-current，样式库认不出）
            });
            if (current._nkFirstShow) {
                const loads = current._nkFirstShow;
                delete current._nkFirstShow;
                loads.forEach((load) => load());
            }
            navButtons[section.id].setAttribute('aria-current', 'page');
            // 当前所在的那一项带星角（样式库的通用件）
            navButtons[section.id].classList.add('nk-starcorner');
            // 导航这一列放不下时，把当前这一项滚进来（只滚这一列，不带动外面）
            const navRect = nav.getBoundingClientRect();
            const currentRect = navButtons[section.id].getBoundingClientRect();
            if (currentRect.bottom > navRect.bottom - 24) nav.scrollTop += currentRect.bottom - navRect.bottom + 24;
            else if (currentRect.top < navRect.top + 12) nav.scrollTop -= navRect.top + 12 - currentRect.top;
            // 窄窗口里导航横排，搜索跳转也要把选中的分类带进视野。
            if (currentRect.right > navRect.right - 12) nav.scrollLeft += currentRect.right - navRect.right + 12;
            else if (currentRect.left < navRect.left + 12) nav.scrollLeft -= navRect.left + 12 - currentRect.left;
            // 勾选格的说明和档位线的步距跟着语言变长变短：每次显示前重新对齐
            window.NekoUI.fitChecks(built[section.id]);
            if (typeof window.NekoUI.fitTracks === 'function') window.NekoUI.fitTracks(built[section.id]);
            pane.scrollTop = 0;
            // 换了分区，内容高度变了：重新判断下面还有没有
            if (typeof pane._nekoScrollHintUpdate === 'function') pane._nekoScrollHintUpdate();
            // 独立设置窗要告诉壳现在停在哪个分区（快捷键分区开着时壳得暂停全局键）
            if (shown !== section.id) {
                const previous = shown;
                shown = section.id;
                // 切到这一项的那一刻扫一道光（总纲「动效」一节）。刚打开窗口时停在哪一项上不算「刚被点亮」
                if (previous && typeof window.NekoUI.flash === 'function') window.NekoUI.flash(navButtons[section.id]);
                window.dispatchEvent(new CustomEvent('neko-settings-section-changed', { detail: { section: section.id, previous } }));
            }
        };
        const search = buildSettingsSearch(searchBox, pane, sections, ensureSection, show);
        let separated = false;
        sections.forEach((section) => {
            if (section.group === 'app' && !separated) {
                separated = true;
                const separator = el('div', 'nk-set__navsep');
                separator.setAttribute('role', 'separator');
                nav.appendChild(separator);
            }
            const button = el('button', 'nk-set__navbtn');
            button.type = 'button';
            button.setAttribute('data-nk-nav', section.id);
            button.appendChild(icon(section.icon, '', true));
            button.appendChild(textNode('span', '', section.titleKey, section.title));
            onActivate(button, () => show(section.id));
            nav.appendChild(button);
            navButtons[section.id] = button;
        });

        // 窗口里的鼠标事件不往下传（下面是她的模型，会被当成拖动、点击）；拖动模型期间不拦，否则拖动结束不了
        const stop = (event) => {
            if (document.body.classList.contains('neko-model-dragging')) return;
            event.stopPropagation();
        };
        POINTER_EVENTS.forEach((type) => root.addEventListener(type, stop));
        root.addEventListener('click', (event) => {
            event.stopPropagation();
            if (event.target === root && activeWindow && activeWindow.root === root) closeSettings();
        });

        const onKeydown = (event) => {
            if (event.isComposing || event.keyCode === 229) return;
            if (search.handleKey(event)) {
                event.preventDefault();
                event.stopPropagation();
                return;
            }
            if (event.key !== 'Escape') return;
            // 窗口里有下拉列表开着：这一下 Esc 是收列表的（下拉框自己会处理），不关窗口
            if (root.querySelector('.nk-select__menu')) return;
            event.stopPropagation();
            closeSettings();
        };
        document.addEventListener('keydown', onKeydown, true);

        const refitCurrent = () => {
            if (!activeWindow || activeWindow.root !== root) return;
            const currentSection = shown && built[shown];
            if (!currentSection) return;
            window.NekoUI.fitChecks(currentSection);
            if (typeof window.NekoUI.fitTracks === 'function') window.NekoUI.fitTracks(currentSection);
        };
        const onLocaleChange = () => {
            refitCurrent();
            if (typeof requestAnimationFrame === 'function') requestAnimationFrame(refitCurrent);
        };
        window.addEventListener('localechange', onLocaleChange);
        const resizeObserver = typeof ResizeObserver === 'function' ? new ResizeObserver(refitCurrent) : null;
        if (resizeObserver) resizeObserver.observe(pane);
        if (document.fonts && document.fonts.ready && typeof document.fonts.ready.then === 'function') {
            document.fonts.ready.then(refitCurrent, () => {});
        }
        const cleanup = () => {
            search.clear();
            window.removeEventListener('localechange', onLocaleChange);
            if (resizeObserver) resizeObserver.disconnect();
        };

        activeWindow = { root, onKeydown, cleanup, returnFocus: document.activeElement };
        document.body.appendChild(root);
        window.NekoUI.attachScrollHint(pane);
        window.NekoUI.attachScrollHint(nav);
        show(sectionId || 'chat');
        // 焦点移进窗口（Esc、Tab 从这里开始），落在面板本身，不给哪个按钮画焦点框
        panel.tabIndex = -1;
        try { panel.focus({ preventScroll: true }); } catch (_) {}
        window.dispatchEvent(new CustomEvent('neko-settings-window-opened', { detail: { prefix, section: sectionId || 'chat' } }));
        return root;
    }

    // 换模型、她离开时，形象侧圆钮和弹窗会被拆掉重建：顺手关掉页内设置窗
    window.addEventListener('live2d-goodbye-click', () => closeSettings(true));

    window.NekoAvatarMenu = {
        buildQuickPanel,
        openSettings,
        closeSettings: () => closeSettings(),
        isSettingsOpen: () => !!activeWindow,
        registerSection,
        // 给另外的分区文件用的零件：和这个文件里各分区用的是同一套，行的样子、读写、跟着重画都在里面
        kit: {
            tr, el, textNode, icon, onActivate,
            store, sget, sdisplay, sset, spreview, savailable, scanRun, srun, bound, follow, put,
            groupCard, checkGrid, checkCell, rowShell, applyTip, onFirstShow,
            pillRow, switchRow, trackRow, sliderRow, selectRow, linkRow, actionRow, buildCard
        }
    };
})();
