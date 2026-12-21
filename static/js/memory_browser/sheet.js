/* Shared visit and repetition panels, paging, image loading and focus preservation. */
(function (root) {
    'use strict';

    function createMemoryBrowserSheet({
        window = root, document = window.document, getMemoryAuxiliaryPanel,
    }) {
        // ── 两个大窗（串门记忆、重复表达）共用的小零件 ──────────────────────────────────────
        // 大窗就是五个浮动面板里的两个：开关、遮罩、关闭键、Tab 循环和焦点归还都归面板共用的那一套。
        // 这里只管窗里面：左栏目录换页、重画时留住焦点、左栏底下浮起来的小张、她的小圆像、空着时的样子。
        // 「口癖压制」「已放行」两页的内容在 memory_habitual_phrases.js，经 window.nekoMemorySheet 用同一套。
        const MEMORY_SHEET_NARROW_QUERY = '(max-width: 1079px)';
        function memorySheetElement(tag, className, text) {
            const el = document.createElement(tag);
            if (className) el.className = className;
            if (text !== undefined && text !== null) el.textContent = String(text);
            return el;
        }

        // 这一页的图标都从图标登记表（static/avatar/avatar-ui-icons.js）拿。登记表还没加载时先放一个占位，
        // 登记表加载完会自己填（NekoIcons.hydrate）
        function memoryIcon(name, className) {
            if (window.NekoIcons && typeof window.NekoIcons.create === 'function') {
                return window.NekoIcons.create(name, className ? { className: className } : undefined);
            }
            const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
            svg.setAttribute('viewBox', '0 0 24 24');
            svg.setAttribute('class', 'nk-icon' + (className ? ' ' + className : ''));
            svg.setAttribute('aria-hidden', 'true');
            svg.setAttribute('data-nk-icon', name);
            return svg;
        }

        function memorySheetIcon(name) {
            return memoryIcon(name, 'nk-icon--sm');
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
                const img = new window.Image();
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

        return {
            memoryIcon, memorySheetElement, memorySheetIcon, memorySheetButton, formatMemorySheetTime,
            focusMemorySheet, repaintMemorySheet, fillMemorySheetBlank, initMemorySheet,
        };
    }

    root.createMemoryBrowserSheet = createMemoryBrowserSheet;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createMemoryBrowserSheet };
    }
})(typeof window !== 'undefined' ? window : globalThis);
