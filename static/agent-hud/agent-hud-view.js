/* =====================================================================
   任务悬浮窗（喵能力，agent HUD）的样子和动效
   ---------------------------------------------------------------------
   设计定稿是 docs/design/ui-overhaul/experiments/agent-hud/ 那个体验页（2026-12-09），这里照它搬进产品。
   只管画和动：差事（视图里的一件事，形状见下）从 common-ui-hud.js 的 AgentHUD 交过来，
   回答、停下、去详文这些真正要发请求的事都交回给它（options 里的回调）。
     window.NekoHudView.create(host, options) → hud
       host：页面上的 #agent-task-hud（position: fixed 的外框；它自己的盒子随时包住看得见的全部零件，
             桌面壳的几条按矩形认可点区域的路子只看它）
       hud.setTasks(list, { instant })  换一批差事（平滑地接起来；instant 直接换）
       hud.open(instant) / hud.close(instant) / hud.toggle()
       hud.setPresence(on)   没有差事也露出来（教程第 6 天要指着它）
       hud.setContentMode(on) 插件内容那一页选中时，差事列表让位给插件内容
       hud.slots             { tabs, content }：插件页签、插件内容挂进来的两个常驻位置
       hud.tick()            每秒刷新一次已用时间
       hud.relayout()        外框刚从不显示变成显示、窗口变了时重排
       hud.isSaying(id, text) / hud.isHeld()：那句话此刻正露着吗（收起着看气泡，展开着看列表里画出来的那一行）、鼠标停在悬浮窗上吗
       hud.answerStart(key, button, input) / hud.answerEnd(key, ok)：问话那一块点了回答、请求有了结果
   一件差事：
     { id, kind: 'familiar' | 'plugin' | 'none', role, who, title, status, startTime, endedAt (结束的时刻，毫秒), doing, note, noteTone,
       steps: [当前, 共几步], progress (0–1), level, detail (能不能去详文), ask: { qid, ... }, subs: [...], openSub }
     status：running / ask / queued / done / failed / blocked / cancelled
   还有一种不是差事：只给悬浮窗的一句话（插件推的、程序自己的提醒，调用方见 common-ui-hud.js 的 showNotice）：
     { id, kind: 'notice', status: 'note', source（plugin / system）, who, title（就是那句话）, icon, when（不写就是「刚刚」）, speaking }
     它和差事坐一排、占一行；speaking 的那一句在收起时自己冒出气泡，什么时候收走由调用方定（setTasks 里不再带它）。
     只有它、没有差事时：悬浮窗按收起的样子出来说一句，不管用户平时是不是展开着（st.peek），来了差事再照用户选的样子
   规矩（体验页第三轮定下的）：一切从窗台出发，回到窗台；两个主题方向一致，只是光和节奏不同。
   - 只有一个壳：收起时它是窗台那一条，展开时它是面板，过渡就是它的范围和圆角连续地变（登记过的数字变量 + clip-path + SVG 描边）。
   - 差事行按要紧程度从窗台往外排；猫到位、字出现、金线亮起都是离窗台近的先、远的后，收起时远的先走。
   - 全场只有一个气泡，它挪过去，不关了再开；展开和收起时它和问答卡互相变过去。
   - 只动 transform、opacity、clip-path、filter、box-shadow 和登记过的数字变量；全部用 Web Animations，不写逐帧循环。
     例外（总纲允许的那一种）：壳的投影、气泡的框和投影是没有子内容的装饰层，直接按数字变量摆位置和大小。
   - 时长、缓动全从 CSS 变量读（agent-task-hud.css 第 0 节）；「减少动效」下不播，状态直接到位。
   ===================================================================== */
(function () {
    'use strict';
    if (window.NekoHudView) return;

    // 正式使魔：用产品的配准算法预先合成的静止小图（frontend/plugin-manager/scripts/build-hud-familiar-sprites.cjs），
    // 一种职业一种姿态一张。后端不告诉悬浮窗哪只是分身，所以没有分身的图；不认识的职业（自定义模板）画成打工猫
    const ROLES = ['boss', 'worker', 'scout', 'inspector', 'planner', 'general', 'messenger'];
    const ART_BASE = '/static/assets/familiars/hud/';
    // 差事的状态 → 小猫的姿态。卡住：画成等着的样子，靠头顶的黄色暂停记号和「卡住了」区分
    const POSE_OF = { running: 'working', queued: 'sleeping', done: 'success', failed: 'unlanded', blocked: 'waiting', cancelled: 'idle' };
    // 头顶记号里的图标：登记表（static/avatar/avatar-ui-icons.js）里的名字。底色和圈是样式表画的（agent-task-hud.css 的 .nkh-mark）。
    // 毛线球头顶的记号（app-shell 的 minimize-and-idle-dock）和这里是同一套名字。
    // 问号、感叹号用不带圈的字形（question、exclaim），有底色的小记号里线要粗，加 nk-icon--bold；暂停是实心的两根条，不加
    const MARK_ICONS = { ask: 'question', failed: 'exclaim', blocked: 'media-pause' };
    const MARK_BOLD = { ask: true, failed: true };
    // 文案没有翻译时的兜底（简体中文）。翻译由调用方的 options.words 给
    const FALLBACK = {
        panelTitle: '喵能力',
        summaryRunning: '{{count}} 件在办', summaryWaiting: '{{count}} 件等你', summaryQueued: '{{count}} 件在排队',
        summaryJoiner: '，', summaryAllDone: '都结束了',
        lineWaiting: '等你回话', lineDone: '办完了', lineFailed: '没办成', lineBlocked: '卡住了',
        lineUnassigned: '还没有小猫接手', lineQueued: '还在排队', lineCancelled: '已取消',
        levelReached: '升到 Lv.{{level}}', stepOf: '第 {{step}} 步，共 {{total}} 步',
        openPower: '打开喵能力', stopAll: '全部停下', stopOne: '停下这件事', dismissOne: '知道了，收走',
        expand: '展开', collapse: '收起', moreTasks: '还有 {{count}} 件', resizeHint: '拖动改宽度，双击还原',
        pluginFallback: '插件', justNow: '刚刚'
    };

    // 几何：都以星的中心为原点
    const CAT = 44;            // 一只猫（一个座位）多大
    const SEAT = 36;           // 挨着坐：座位间距，互相压住一点边
    const SEAT0 = 34;          // 第一只猫的中心离星多远
    const SILL_PAD = 8;        // 最后一只猫后面线再伸出去多少
    const STAR_IN = 30;        // 面板左边在星左边多远（让开 28px 的圆角）
    const CORNER = 28;         // 面板的圆角（--nk-r-popup）
    const MARGIN = 12;         // 离窗口边缘至少留多少
    const W_MIN = 280, W_MAX = 480, W_DEF = 320;
    const LOOSE_MAX = 50;      // 晴窗收起时，猫先按这个间距冒出来，再挤一挤
    const TAG_TOP = 58;        // 收起态头顶记号的上沿离窗台多高（记号底边 42 + 16），气泡要让开它
    const SILL_H = 6;          // 窗台条多高（收起时的壳）
    const DIFFS_MAX = 150, DIFFS_MIN = 56;   // 问话里「改前改后」那一块平时最多多高（和样式表第 7 节一致）、气泡收短时最少留多少
    const GRIP = 6;            // 改宽度的那一条伸出面板多少

    function h(tag, cls, text) {
        const n = document.createElement(tag);
        if (cls) n.className = cls;
        if (text !== undefined && text !== null) n.textContent = text;
        return n;
    }
    function icon(name) {
        const el = window.NekoUI && typeof window.NekoUI.icon === 'function' ? window.NekoUI.icon(name) : h('span');
        if (el.classList) el.classList.add('nkh-ico');
        return el;
    }
    const roleOf = (role) => (ROLES.indexOf(role) >= 0 ? role : 'general');
    // ── 一只小猫怎么画：一张预先合成好的小图。以后换做法只改这一个函数 ──
    function drawCat(role, { pose = 'idle' } = {}) {
        const box = h('span', 'nkh-cat');
        box.dataset.role = roleOf(role); box.dataset.pose = pose;
        const i = document.createElement('img');
        i.className = 'nkh-cat__sprite'; i.alt = ''; i.draggable = false;
        i.decoding = 'async';
        i.src = ART_BASE + roleOf(role) + '-' + pose + '.webp';
        box.appendChild(i);
        return box;
    }

    const isAsk = (t) => t.status === 'ask' || !!(t.subs && t.subs.length);
    const isNote = (t) => t.kind === 'notice';
    const onlyNotes = (list) => list.length > 0 && list.every(isNote);
    function poseFor(t) {
        if (isAsk(t)) return 'waiting';
        return POSE_OF[t.status] || 'idle';
    }
    // 一件差事眼下在问的那一句：自己问的，或者手下那只展开着的小猫问的（子问话）。key 认的是「这一句」，不是差事
    function askEntry(t) {
        if (!t) return null;
        if (t.status === 'ask' && t.ask) return { key: t.id, qid: t.ask.qid, ask: t.ask, who: t.who, title: t.title, task: t, sub: null };
        if (t.subs && t.subs.length) {
            const s = t.subs[Math.min(Math.max(0, t.openSub || 0), t.subs.length - 1)];
            if (s && s.ask) return { key: t.id + '/' + s.id, qid: s.ask.qid, ask: s.ask, who: s.who, title: s.title, task: t, sub: s };
        }
        return null;
    }
    function markFor(t) {
        if (isAsk(t)) return 'ask';
        if (t.status === 'done') return t.level ? 'level' : 'done';
        if (t.status === 'failed') return 'failed';
        if (t.status === 'blocked') return 'blocked';
        return null;
    }
    function mark(type) {
        if (!type) return null;
        const m = h('span', `nkh-mark nkh-mark--${type}`);
        if (MARK_ICONS[type] && window.NekoIcons) {
            m.appendChild(window.NekoIcons.create(MARK_ICONS[type], MARK_BOLD[type] ? { className: 'nk-icon--bold' } : undefined));
        }
        return m;
    }
    // 要紧的程度：等你回话 > 没办成或卡住 > 在办的猫 > 一句话 > 插件 > 办完 > 排队、已取消
    function rank(t) {
        if (isNote(t)) return 2.5;
        if (isAsk(t)) return 0;
        if (t.status === 'failed' || t.status === 'blocked') return 1;
        if (t.status === 'running') return t.kind === 'plugin' ? 3 : 2;
        if (t.status === 'done') return 4;
        return 5;
    }
    function fmtElapsed(start) {
        const t0 = Date.parse(start || '');
        if (!Number.isFinite(t0)) return '';
        const s = Math.max(0, Math.floor((Date.now() - t0) / 1000));
        const hh = Math.floor(s / 3600), mm = Math.floor((s % 3600) / 60), ss = s % 60;
        return hh ? `${hh}:${String(mm).padStart(2, '0')}:${String(ss).padStart(2, '0')}` : `${mm}:${String(ss).padStart(2, '0')}`;
    }
    // 把一个节点挪到别处：浏览器支持 moveBefore 时用它（焦点、选区、输入框里的字都不丢），不支持就搬过去再把焦点还回去
    function relocate(node, parent) {
        if (!node || !parent || node.parentNode === parent) return;
        if (typeof parent.moveBefore === 'function' && node.isConnected && parent.isConnected) {
            try { parent.moveBefore(node, null); return; } catch (_) {}
        }
        const had = document.activeElement && node.contains(document.activeElement) ? document.activeElement : null;
        parent.appendChild(node);
        if (had) try { had.focus({ preventScroll: true }); } catch (_) {}
    }
    function moveInto(parent, node, before) {
        if (typeof parent.moveBefore === 'function' && node.isConnected && parent.isConnected) {
            try { parent.moveBefore(node, before || null); return; } catch (_) {}
        }
        parent.insertBefore(node, before || null);
    }

    // ── 小工具 ──
    function ms(v) {
        const s = String(v || '').trim();
        const n = parseFloat(s);
        if (!Number.isFinite(n)) return 0;
        return /ms$/.test(s) ? n : n * 1000;
    }
    const clamp = (v, a, b) => Math.min(Math.max(v, a), b);
    // 缓动曲线：按「走了多远」反查「过了多久」（壳长到某一行要多久，猫和字要等它）
    function bezier(str) {
        const m = /cubic-bezier\(([^)]+)\)/.exec(str || '');
        const [x1, y1, x2, y2] = m ? m[1].split(',').map(Number) : [.25, .1, .25, 1];
        const bx = (s) => 3 * x1 * s * (1 - s) ** 2 + 3 * x2 * s * s * (1 - s) + s ** 3;
        const by = (s) => 3 * y1 * s * (1 - s) ** 2 + 3 * y2 * s * s * (1 - s) + s ** 3;
        return {
            timeAt(dist) {
                dist = clamp(dist, 0, 1);
                let lo = 0, hi = 1;
                for (let i = 0; i < 30; i++) { const mid = (lo + hi) / 2; if (by(mid) < dist) lo = mid; else hi = mid; }
                return bx((lo + hi) / 2);
            }
        };
    }
    const reduceQuery = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : { matches: false };
    // 身上正在播的动画（不认 Web Animations 的环境里当作没有）
    const animsOf = (el, opts) => (el && typeof el.getAnimations === 'function' ? el.getAnimations(opts) : []);
    function inTri(p, a, b, c) {
        const s = (p1, p2, p3) => (p1.x - p3.x) * (p2.y - p3.y) - (p2.x - p3.x) * (p1.y - p3.y);
        const d1 = s(p, a, b), d2 = s(p, b, c), d3 = s(p, c, a);
        return !((d1 < 0 || d2 < 0 || d3 < 0) && (d1 > 0 || d2 > 0 || d3 > 0));
    }

    // =====================================================================
    function create(host, options = {}) {
        const W = (key, vars) => {
            let text = '';
            if (typeof options.words === 'function') { try { text = options.words(key, vars) || ''; } catch (_) { text = ''; } }
            if (!text) text = FALLBACK[key] || '';
            if (vars) text = text.replace(/\{\{(\w+)\}\}/g, (m, k) => (Object.prototype.hasOwnProperty.call(vars, k) ? String(vars[k]) : m));
            return text;
        };
        const standalone = !!options.standalone;
        const saved = (() => { try { return (options.storage && options.storage.load()) || {}; } catch (_) { return {}; } })();
        const st = {
            tasks: [], open: standalone || !!options.startOpen, dir: 'down', jump: true, flow: true, speed: 1,
            // 用户自己选的开合（点星、调用方叫它展开 / 收起）。最后一件差事走了自动收起只是退场的一步：不改它、不存，下一批来时照它出现
            wantOpen: standalone || !!options.startOpen,
            w: clamp(saved.w || W_DEF, W_MIN, W_MAX), x: saved.x, y: saved.y,
            pl: -STAR_IN, H: 0, pending: null, held: null, forceReduce: false,
            // 气泡：钉住的猫、鼠标指着的猫、刚办完要说一句的猫（都记差事 id，换一批差事后照样认得）
            pinnedKey: null, hoverKey: null, say: null, sayTimer: 0,
            inZone: false, enterTimer: 0, leaveTimer: 0, lastP: null, anchor: null, anchorT: 0,
            // quiet：在气泡里刚回答完，鼠标还在窗台这一带——等它离开这一带再回来，才恢复悬停出气泡
            // overPanel：鼠标在展开的面板里（这时差事行不换位置，等它离开再平滑地挪）；bye：最后一件差事也没了，收起后整个退场
            quiet: false, overPanel: false, bye: false,
            present: false, contentMode: false, gone: true, keep: [],
            // peek：只是出来说一句（见开头「只给悬浮窗的一句话」）；arriving：整个刚露出来、猫还没坐稳，那一句等它坐稳再说
            peek: false, arriving: false
        };
        let built = false;
        let tr = null;   // 进行中的过渡：{ target, all, core, decor, gen, tk, ... }
        let gen = 0;
        let destroyed = false;

        const root = h('div', 'nkm');
        root.dataset.state = st.open ? 'open' : 'closed';
        root.dataset.dir = 'down';
        if (standalone) root.dataset.standalone = 'true';
        root.hidden = true;
        const bubbles = h('div', 'nkm-bubbles');
        const sill = h('div', 'nkm-sill');
        const wrap = h('div', 'nkm-panelwrap');
        const shade = h('div', 'nkm-shade');
        const panel = h('section', 'nkh nkh-panel nkh-shell nk-glass--sky nkm-panel');
        panel.setAttribute('aria-label', W('panelTitle'));
        const svgNS = 'http://www.w3.org/2000/svg';
        const edge = document.createElementNS(svgNS, 'svg');
        edge.setAttribute('class', 'nkm-edge');
        edge.setAttribute('aria-hidden', 'true');
        const edgeBase = document.createElementNS(svgNS, 'rect');
        edgeBase.setAttribute('class', 'nkm-edge__base');
        const edgeGold = document.createElementNS(svgNS, 'rect');
        edgeGold.setAttribute('class', 'nkm-edge__gold');
        edge.append(edgeBase, edgeGold);
        const frontB = h('div', 'nkm-front nkm-front--b');
        const frontR = h('div', 'nkm-front nkm-front--r');
        const frontL = h('div', 'nkm-front nkm-front--l');
        const gripL = h('div', 'nkm-grip nkm-grip--l');
        const gripR = h('div', 'nkm-grip nkm-grip--r');
        wrap.append(shade, panel, edge, gripL, gripR);
        const star = h('button', 'nkm-star');
        star.type = 'button';
        const fly = h('div', 'nkm-fly');
        // 气泡：全场只有一个
        const bub = h('div', 'nkh nkm-bub');
        bub.dataset.shown = 'false';
        bub.dataset.place = 'above';
        const bShade = h('div', 'nkm-bub__shade');
        const bGlass = h('div', 'nkm-bub__glass nk-glass--sky');
        const bCard = h('div', 'nkm-bub__card');
        const bTail = h('div', 'nkm-bub__tail');
        bub.append(bShade, bGlass, bCard, bTail);
        bubbles.appendChild(bub);
        root.append(sill, wrap, star, fly, bubbles);
        host.appendChild(root);

        // 面板里常驻的几样：列表（#agent-task-list，别处按 id 找它）、插件页签和插件内容的两个位置。换一批差事时它们不重建
        const list = h('div', 'nkh-list');
        list.id = 'agent-task-list';
        const tabsSlot = h('div', 'nkh-tabs-slot');
        const contentSlot = h('div', 'nkh-content-slot');
        contentSlot.hidden = true;
        panel.append(tabsSlot, list, contentSlot, frontB, frontR, frontL);
        if (window.NekoUI && typeof window.NekoUI.attachScrollHint === 'function') window.NekoUI.attachScrollHint(list);   // 「下面还有」：只在展开播完后显示（样式第 4 节）
        list.addEventListener('scroll', moreUp, { passive: true });

        let head = null, foot = null, seats = [], rows = [];   // rows（按要紧程度，离窗台近的在前）: [{ task, item, row, ava, perch, fade: [..], seat, card }]
        const askNodes = new Map();   // 问话的 key → 问话那一块（换一批差事也留着同一个节点）
        const cards = new Map();      // 问话的 key → 面板里的问答卡

        // ── 文字 ──
        function line2(t) {
            const l = h('div', 'nkh-l2');
            const tx = h('span', 'nkh-l2__text');
            const say = { running: t.doing, ask: W('lineWaiting'), done: W('lineDone'), failed: W('lineFailed'), blocked: W('lineBlocked') }[t.status];
            if (t.status === 'queued' && t.kind !== 'plugin' && !t.who) tx.textContent = W('lineUnassigned');
            else if (t.status === 'cancelled') tx.textContent = W('lineCancelled');
            else {
                const whoEl = h('span', 'nkh-who', t.who || '');
                if (t.kind === 'plugin') whoEl.dataset.kind = 'plugin';   // 插件名长短没数，样式里只给它限宽
                if (t.whoFull && t.whoFull !== t.who) whoEl.title = t.whoFull;
                tx.appendChild(whoEl);
                let rest = say;
                if (t.kind === 'plugin' && t.status === 'running' && t.steps) rest = W('stepOf', { step: t.steps[0], total: t.steps[1] });
                if (t.status === 'queued') rest = W('lineQueued');
                if (isNote(t)) rest = t.when || W('justNow');
                if (rest) tx.appendChild(h('span', 'nkh-l2__rest', ` · ${rest}`));   // 单独一段：换字时只有这一段交叉淡变，前面的名字不动
            }
            l.appendChild(tx);
            if (t.level && t.status === 'done') l.appendChild(h('span', 'nk-chip', W('levelReached', { level: t.level })));
            return l;
        }
        function barWidth(t) {
            if (t.steps && t.steps[1] > 0) return clamp(t.steps[0] / t.steps[1], 0, 1);
            if (typeof t.progress === 'number' && t.progress >= 0) return clamp(t.progress, 0, 1);
            return null;
        }
        function rowMain(t) {
            const main = h('div', 'nkh-main');
            const l1 = h('div', 'nkh-l1');
            const title = h('span', 'nkh-title', t.title);
            if (t.title) title.title = t.title;
            l1.appendChild(title);
            const slot = h('span', 'nkh-slot');
            if (t.startTime && t.status === 'running') {
                const tm = h('span', 'nkh-time', fmtElapsed(t.startTime));
                tm.dataset.start = t.startTime;
                slot.appendChild(tm);
            }
            const stop = h('button', 'nk-winbtn nkh-stop');
            stop.type = 'button';
            const label = ['done', 'failed', 'blocked', 'cancelled', 'note'].includes(t.status) ? W('dismissOne') : W('stopOne');
            stop.title = label;
            stop.setAttribute('aria-label', label);
            stop.appendChild(window.NekoUI.icon('x'));
            slot.appendChild(stop);
            l1.appendChild(slot);
            main.appendChild(l1);
            main.appendChild(line2(t));
            const bw = t.kind === 'plugin' && t.status === 'running' ? barWidth(t) : null;
            if (bw !== null) {
                const bar = h('div', 'nkh-bar');
                bar.setAttribute('role', 'progressbar');
                bar.setAttribute('aria-valuemin', '0');
                bar.setAttribute('aria-valuemax', '100');
                bar.setAttribute('aria-valuenow', String(Math.round(bw * 100)));
                const fill = h('i');
                fill.style.width = `${Math.round(bw * 100)}%`;
                bar.appendChild(fill);
                main.appendChild(bar);
            } else if (t.note) {
                const l3 = h('div', 'nkh-l3');
                if (t.noteTone) l3.dataset.tone = t.noteTone;
                if (t.status === 'running' && !t.noteTone) l3.appendChild(icon('flag'));
                const sp = h('span', '', t.note);
                sp.title = t.noteTitle || t.note;
                l3.appendChild(sp);
                main.appendChild(l3);
            }
            return main;
        }
        function statusLine(all) {
            const tasks = all.filter((t) => !isNote(t));
            const run = tasks.filter((t) => t.status === 'running' && !isAsk(t)).length;
            const ask = tasks.filter(isAsk).length;
            const queued = tasks.filter((t) => t.status === 'queued').length;
            const parts = [];
            if (run) parts.push(W('summaryRunning', { count: run }));
            if (ask) parts.push(W('summaryWaiting', { count: ask }));
            if (queued) parts.push(W('summaryQueued', { count: queued }));
            if (parts.length) return parts.join(W('summaryJoiner'));
            return tasks.length ? W('summaryAllDone') : '';
        }

        // 一个座位上的东西：窗台上和面板行首共用（同一只、同样大、同样的画法）
        function perch(t, { count = 0, markType } = {}) {
            let p;
            if (t.kind === 'plugin' || isNote(t)) {
                p = h('span', 'nkh-perch nkh-perch--plugin');
                p.appendChild(icon((isNote(t) && t.icon) || 'puzzle'));
                if (count > 1) p.appendChild(h('span', 'nkh-count', String(count)));
            } else {
                p = h('span', 'nkh-perch');
                if (t.status === 'queued') p.dataset.sleep = 'true';
                p.dataset.pose = poseFor(t);
                p.appendChild(drawCat(t.role || 'general', { pose: poseFor(t) }));
            }
            const m = mark(markType !== undefined ? markType : markFor(t));
            if (m) p.appendChild(m);
            return p;
        }
        // 座位旁边几样只在星辉里亮一下的东西：到位时的金光、小星点，消失时留下的那一点星光
        function fxLayers(hostEl) {
            hostEl.appendChild(h('span', 'nkm-flare'));
            hostEl.appendChild(h('span', 'nkm-sparks'));
            hostEl.appendChild(h('span', 'nkm-glint'));
        }

        // ── 搭节点 ──
        const unitKey = (u) => (u.kind === 'plugins' ? 'plugins' : 'one:' + u.tasks[0].id);
        // hold：照着这个先后排（鼠标还在面板里、窗台这一带时，已经在的那几件不换位置；新来的照常排到它该在的地方）
        function units(tasks, hold) {
            const fam = tasks.filter((t) => t.kind !== 'plugin');
            const plug = tasks.filter((t) => t.kind === 'plugin');
            const us = fam.map((t) => ({ kind: 'one', tasks: [t], rank: rank(t), idx: tasks.indexOf(t) }));
            if (plug.length) {
                const sorted = plug.map((t, i) => [t, i]).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map((x) => x[0]);
                us.push({ kind: 'plugins', tasks: sorted, rank: rank(sorted[0]), idx: tasks.indexOf(plug[0]) });
            }
            us.sort((a, b) => a.rank - b.rank || a.idx - b.idx);
            if (hold && hold.length) {
                const at = (u) => hold.indexOf(unitKey(u));
                const slots = [], held = [];
                us.forEach((u, i) => { if (at(u) >= 0) { slots.push(i); held.push(u); } });
                held.sort((a, b) => at(a) - at(b));
                slots.forEach((i, k) => { us[i] = held[k]; });
            }
            return us;
        }
        // 现在面板（和窗台）上是什么先后
        function orderNow() {
            const out = [];
            rows.forEach((r) => { const k = r.task.kind === 'plugin' ? 'plugins' : 'one:' + r.task.id; if (!out.includes(k)) out.push(k); });
            return out;
        }
        const holdOn = () => (st.open ? st.overPanel : st.inZone);
        // 鼠标离开以后：要是先后该变了，平滑地挪过去
        function maybeReorder() {
            if (tr || !built || holdOn() || pend) return;
            const want = units(st.tasks).map(unitKey).join('|');
            if (want !== orderNow().join('|')) setTasks(st.tasks);
        }
        // 收起时最多坐几个座位：窗台最长到面板上边线的直段，宽度变了跟着变
        const capacity = () => Math.max(2, Math.floor((st.w - STAR_IN - CORNER - SEAT0 - CAT / 2 - SILL_PAD) / SEAT) + 1);
        const seatX = (i) => SEAT0 + SEAT * i;
        const sillEnd = () => (seats.length ? seatX(seats.length - 1) + CAT / 2 + SILL_PAD : SEAT0);
        const seatKeyOf = (s) => (s && s.unit ? 't:' + s.unit.tasks[0].id : 'more');
        const seatByKey = (k) => seats.find((s) => seatKeyOf(s) === k) || null;
        const askOf = (s) => (s && s.unit && s.unit.kind === 'one' ? askEntry(s.unit.tasks[0]) : null);
        function askByKey(key) {
            for (const t of st.tasks) { const e = askEntry(t); if (e && e.key === key) return e; }
            return null;
        }

        // 问话那一块不在卡片里时（被气泡拿着），卡片里放一块一样高的空位，面板的高度不变
        function fillCard(id) {
            const c = cards.get(id), n = askNodes.get(id);
            if (!c) return;
            let ph = c.querySelector(':scope > .nkh-askhold');
            if (n && n.parentNode === c) { if (ph) ph.remove(); return; }
            if (!ph) { ph = h('div', 'nkh-askhold'); c.appendChild(ph); }
            const hh = n && n.isConnected ? n.offsetHeight : 0;
            if (hh) ph.style.height = hh + 'px';
        }
        let askSerial = 0;
        // 按钮先停一下（免得鼠标没动、接着点到新冒出来的那一问上）：同一处换了一问，或者展开的那只小猫答完走了、下一只顶上来。
        // 比的是上次真正画出来的样子（key → 那一问、差事 → 展开的那只），不是调用方算好的：差事列表在等回答结果、
        // 开合、差事变化的动画里会先暂存，暂存期间又来一份就把前一份顶掉，调用方「算一次就记下」的那一下就丢了
        const drawnQid = new Map(), drawnOpenSub = new Map();
        function askNodeFor(e) {
            let n = askNodes.get(e.key);
            const answering = !!(pend && pend.key === e.key);
            const qid = String(e.qid);
            let settleIt = drawnQid.has(e.key) && drawnQid.get(e.key) !== qid;
            drawnQid.set(e.key, qid);
            if (e.sub && e.task) {
                const prevOpen = drawnOpenSub.get(e.task.id);
                drawnOpenSub.set(e.task.id, e.key);
                if (prevOpen && prevOpen !== e.key && !(e.task.subs || []).some((s) => e.task.id + '/' + s.id === prevOpen)) settleIt = true;
            }
            // 答过的那一块不再拿出来用（同一件差事又问了一句，是新的一问）；正在等回答结果的那一块照旧
            if (n && n.dataset.qid === qid && (n.dataset.answered !== 'true' || answering)) {
                // 收起来过、里面可能有打到一半的字的那一块，又展开了（上面那只答完、它顶上来）：不重画，让它自己的按钮停一下
                if (settleIt && !answering && typeof n.settle === 'function') n.settle();
                return n;
            }
            n = typeof options.makeAsk === 'function' ? options.makeAsk(e) : null;
            if (!n) n = h('div');
            n.classList.add('nkh-askbox');
            n.dataset.qid = qid;
            n.dataset.task = e.key;
            n.dataset.serial = String(++askSerial);
            askNodes.set(e.key, n);
            if (settleIt && typeof n.settle === 'function') n.settle();
            return n;
        }

        // o.smooth：差事变了（回答、停下、外面来的变化），由 rebuild() 接着把前后两个样子平滑地接起来；o.keep：面板里留着不摘的那一层（旧节点暂存处）
        function build(o = {}) {
            if (M) M.end(true);
            const us = units(st.tasks, built && holdOn() ? orderNow() : null);
            const cap = capacity();
            let shown = us, rest = [];
            if (us.length > cap) {
                // 一句话总有座位：它只待几秒，收进「还有几件」里就看不到了
                const asks = us.filter((u) => u.rank === 0), notes = us.filter((u) => isNote(u.tasks[0]));
                const others = us.filter((u) => u.rank !== 0 && !isNote(u.tasks[0]));
                const left = Math.max(0, cap - 1 - asks.length - notes.length);
                // 它占掉座位时，刚办完的先坐（越晚办完的越先，早办完的那句已经说过了）：结果只说一次，没有座位就说不出来了
                const doneAt = (u) => Math.max(0, ...u.tasks.map((t) => (t.status === 'done' ? t.endedAt || 1 : 0)));
                const said = notes.length ? others.filter(doneAt).sort((a, b) => doneAt(b) - doneAt(a)) : [];
                const seated = new Set(said.concat(others.filter((u) => !said.includes(u))).slice(0, left));
                shown = asks.concat(others.filter((u) => seated.has(u)), notes);
                rest = others.filter((u) => !seated.has(u));
            }
            // 窗台。键盘选中的那只猫：整排重建后按它是哪只重新选中（差事推送频繁时焦点不掉回页面）。
            // 按 unitKey 认：插件那只猫是一组插件，排头那件办完换了别的排头，还是同一只
            const focusKeyOf = (s) => (s && s.unit ? unitKey(s.unit) : 'more');
            const had = document.activeElement;
            const hadSeat = had && sill.contains(had) && had.closest ? had.closest('.nkm-seat') : null;
            const focusKey = hadSeat ? focusKeyOf(seats[Number(hadSeat.dataset.seat)]) : null;
            sill.replaceChildren();
            seats = shown.map((u, i) => {
                const first = u.tasks[0];
                const el = h('span', 'nkm-seat');
                el.setAttribute('role', 'button');
                el.setAttribute('aria-label', [first.who, first.title].filter(Boolean).join(' · '));
                // 窗台上的猫不带记号和件数：它们放到头顶那一层（.nkm-tag），不压邻座
                const p = perch(first, { markType: null });
                el.appendChild(p);
                fxLayers(el);
                el.style.left = seatX(i) + 'px';
                el.style.zIndex = String(100 - i);   // 左边的压在右边的上面
                el.dataset.seat = String(i);
                el.tabIndex = 0;
                sill.appendChild(el);
                let tag = null;
                const m = mark(markFor(first));
                const n = u.kind === 'plugins' ? u.tasks.length : 0;
                if (m || n > 1) {
                    tag = h('span', 'nkm-tag');
                    if (m) tag.appendChild(m);
                    if (n > 1) tag.appendChild(h('span', 'nkh-count', String(n)));
                    tag.style.left = seatX(i) + 'px';
                    tag.dataset.seat = String(i);
                    sill.appendChild(tag);
                }
                return { el, tag, perch: p, unit: u, i };
            });
            if (rest.length) {
                const i = seats.length;
                const el = h('span', 'nkm-seat');
                const n = rest.reduce((s, u) => s + u.tasks.length, 0);
                const p = h('span', 'nkh-perch nkh-perch--more', `+${n}`);
                el.appendChild(p);
                el.style.left = seatX(i) + 'px';
                el.style.zIndex = String(100 - i);
                el.dataset.seat = String(i);
                el.title = W('moreTasks', { count: n });
                el.setAttribute('role', 'button');
                el.tabIndex = 0;
                el.setAttribute('aria-label', el.title);
                sill.appendChild(el);
                seats.push({ el, perch: p, unit: null, more: rest, i });
            }
            if (focusKey) {
                const again = seats.find((s) => focusKeyOf(s) === focusKey);
                if (again) { try { again.el.focus({ preventScroll: true }); } catch (_) { again.el.focus(); } }
            }
            buildPanel(us, o.keep);
            const wasHidden = root.hidden;
            root.hidden = !st.tasks.length && !st.present && !st.bye;   // 没有差事时整个都不出现（最后一件刚没的那一下除外：先收起、再退场）
            layout(!!o.smooth);
            built = true;
            if (wasHidden !== root.hidden) st.arriving = !root.hidden;
            syncBubble(!o.smooth);
            if (wasHidden !== root.hidden) {
                presence();
                if (st.arriving && !byeAnims.length) { st.arriving = false; syncBubble(true); }   // 没有露出来那一下可播
            }
        }
        // 面板：标题、差事行、最下面一行。往上开时差事行倒过来排（最要紧的紧挨窗台，在最下面）；标题和最下面一行位置不变
        function buildPanel(us, keep) {
            us = us || units(st.tasks, built && holdOn() ? orderNow() : null);
            // 问话那一块（里面可能有打到一半的字、键盘焦点）先挪到一边，旧的行拆掉时不跟着离开页面；
            // 挪过去用 moveBefore（焦点、输入法都留得住），不认它的浏览器里搬完再把焦点和选区还回去
            const active = document.activeElement;
            const focused = active && panel.contains(active) && active.closest && active.closest('.nkh-askbox')
                ? { el: active, from: active.selectionStart, to: active.selectionEnd } : null;
            const park = h('div', 'nkm-hold');
            panel.appendChild(park);
            askNodes.forEach((n) => { if (n.isConnected && panel.contains(n) && !(keep && keep.contains(n))) moveInto(park, n); });
            [...panel.children].forEach((c) => {
                if (c === keep || c === park || c === list || c === tabsSlot || c === contentSlot || c === frontB || c === frontR || c === frontL) return;
                c.remove();
            });
            [...list.children].forEach((c) => { if (c.dataset && c.dataset.mk) c.remove(); });
            cards.clear();
            head = h('header', 'nkh-head');
            head.dataset.mk = 'head';
            const text = h('div', 'nkh-head__text');
            text.appendChild(h('span', 'nkh-head__title', W('panelTitle')));
            const sl = h('span', 'nkh-head__status', st.contentMode ? '' : statusLine(st.tasks));
            sl.setAttribute('aria-live', 'polite');
            if (sl.textContent) sl.title = sl.textContent;   // 字长的语言一行放不下，尾巴是省略号，悬停看全
            text.appendChild(sl);
            head.appendChild(text);
            if (!standalone) {
                const fold = h('button', 'nk-winbtn nkh-fold'); fold.type = 'button';
                fold.title = W('collapse'); fold.setAttribute('aria-label', fold.title);
                fold.appendChild(window.NekoUI.icon('chev-right'));
                fold.addEventListener('click', () => { if (st.open || tr) toggle(); });
                head.appendChild(fold);
            }
            rows = [];
            const seatOf = new Map();
            seats.forEach((s) => { if (s.unit) s.unit.tasks.forEach((t) => seatOf.set(t.id, s.i)); });
            const moreSeat = seats.find((s) => s.more);
            const moves = [];   // 问话那一块挪进卡片：等面板接上页面再挪（moveBefore 要两头都在页面上，焦点和打了一半的字才留得住）
            const mkCard = (en) => {
                const c = h('div', 'nk-card nkh-ask');
                c.dataset.mk = 'card:' + en.key;
                const node = askNodeFor(en);
                if (!node.closest('.nkm-bub')) moves.push([node, c]);   // 气泡正拿着它时不抢
                cards.set(en.key, c);
                return c;
            };
            us.forEach((u) => u.tasks.forEach((t) => {
                const item = h('div', 'nkh-item');
                item.dataset.mk = 'item:' + t.id;
                item.dataset.taskId = t.id;
                const r = h('div', 'nkh-row');
                r.dataset.mk = 'row:' + t.id;   // 问答卡收掉时，它要放回这一行后面
                r.dataset.status = t.status;
                if (isNote(t)) { r.dataset.kind = 'notice'; r.dataset.long = String(t.title.length > 26); }
                r.dataset.link = t.detail ? 'true' : 'false';
                if (t.detail) {
                    r.tabIndex = 0;
                    r.setAttribute('role', 'button');
                    const go = () => { if (typeof options.onOpenDetail === 'function') options.onOpenDetail(t); };
                    r.addEventListener('click', go);
                    r.addEventListener('keydown', (ev) => { if ((ev.key === 'Enter' || ev.key === ' ') && ev.target === r) { ev.preventDefault(); go(); } });
                }
                const ava = h('span', 'nkm-ava');
                const p = perch(t);
                ava.appendChild(p);
                fxLayers(ava);
                r.appendChild(ava);
                const main = rowMain(t);
                r.appendChild(main);
                item.appendChild(r);
                const stopBtn = main.querySelector('.nkh-stop');
                if (stopBtn) stopBtn.addEventListener('click', (ev) => { ev.stopPropagation(); stopTask(t, stopBtn); });
                const fade = [main];
                let card = null;
                const e = askEntry(t);
                if (e && !e.sub) { card = mkCard(e); item.appendChild(card); }
                if (t.subs && t.subs.length) {
                    // 手下的小猫问话：一只一行，展开着的那一只下面挂它的问答卡；答完一只，下一只接着展开
                    const sb = h('div', 'nkh-subs');
                    sb.dataset.mk = 'subs:' + t.id;
                    t.subs.forEach((s, k) => {
                        const sr = h('div', 'nkh-sub');
                        sr.dataset.mk = 'sub:' + t.id + '/' + s.id;
                        const isOpen = !!(e && e.sub === s);
                        sr.dataset.open = String(isOpen);
                        sr.setAttribute('role', 'button');
                        sr.setAttribute('aria-expanded', String(isOpen));
                        if (!isOpen) {
                            sr.tabIndex = 0;
                            const pick = () => { if (typeof options.onOpenSub === 'function') options.onOpenSub(t, s, k); };
                            sr.addEventListener('click', (ev) => { ev.stopPropagation(); pick(); });
                            sr.addEventListener('keydown', (ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); pick(); } });
                        }
                        const av = h('span', 'nkh-sub__ava');
                        av.appendChild(drawCat(s.role || 'general', { pose: 'waiting' }));
                        sr.appendChild(av);
                        const tx = h('span', 'nkh-sub__text');
                        tx.appendChild(h('span', 'nkh-who', s.who || ''));
                        if (s.title) tx.appendChild(document.createTextNode(` · ${s.title}`));
                        tx.title = [s.who, s.title].filter(Boolean).join(' · ');
                        sr.appendChild(tx);
                        sr.appendChild(window.NekoUI.icon('chev-right'));
                        sb.appendChild(sr);
                        fade.push(sr);
                        if (isOpen) { card = mkCard(e); sb.appendChild(card); }
                    });
                    item.appendChild(sb);
                }
                const seatI = seatOf.has(t.id) ? seatOf.get(t.id) : (moreSeat ? moreSeat.i : -1);
                rows.push({ task: t, item, row: r, ava, perch: p, fade, card, seat: seatI, viaMore: !seatOf.has(t.id) });
            }));
            // 问话已经答掉的节点不再留着；手下的小猫还在问、只是收起来了的那几块留着（里面可能有打到一半的字）
            const live = new Set();
            st.tasks.forEach((t) => {
                if (t.status === 'ask' && t.ask) live.add(t.id);
                (t.subs || []).forEach((s) => { if (s.ask) live.add(t.id + '/' + s.id); });
            });
            [...askNodes.keys()].forEach((id) => {
                if (cards.has(id) || live.has(id)) return;
                const n = askNodes.get(id);
                if (!n.closest('.nkm-bub') && !(pend && pend.key === id)) askNodes.delete(id);
            });
            // 画过的问话记录：差事还在就留着（两问之间它可能先回到在办），差事没了才删
            const taskIds = st.tasks.map((t) => String(t.id));
            const stillThere = (k) => taskIds.some((id) => k === id || k.startsWith(id + '/'));
            [...drawnQid.keys()].forEach((k) => { if (!stillThere(k)) drawnQid.delete(k); });
            [...drawnOpenSub.keys()].forEach((k) => { if (!stillThere(k)) drawnOpenSub.delete(k); });
            const hint = list._nekoScrollHint && list._nekoScrollHint.parentNode === list ? list._nekoScrollHint : null;
            (st.dir === 'up' ? rows.slice().reverse() : rows).forEach((r) => list.insertBefore(r.item, hint));
            foot = h('footer', 'nkh-foot');
            foot.dataset.mk = 'foot';
            const open = h('button', 'nkh-open');
            open.type = 'button';
            open.appendChild(h('span', '', W('openPower')));
            open.title = W('openPower');
            open.appendChild(window.NekoUI.icon('chev-right'));
            open.addEventListener('click', (ev) => { ev.stopPropagation(); if (typeof options.onOpenPower === 'function') options.onOpenPower(); });
            foot.appendChild(open);
            if (!st.contentMode && st.tasks.some((t) => ['running', 'ask', 'queued'].includes(t.status) || isAsk(t))) {
                const all = window.NekoUI.createButton({ label: W('stopAll'), variant: 'ghost', size: 'sm' });
                all.classList.add('nkh-stopall');
                all.addEventListener('click', (ev) => { ev.stopPropagation(); stopAll(all); });
                foot.appendChild(all);
            }
            panel.insertBefore(head, tabsSlot);
            panel.insertBefore(foot, contentSlot.nextSibling);
            if (keep && keep.parentNode !== panel) panel.appendChild(keep);   // 已经在面板里就别再挪（挪一下里面正在播的动画就断了）
            moves.forEach(([node, c]) => relocate(node, c));
            park.remove();
            if (focused && focused.el.isConnected && document.activeElement !== focused.el) {
                try { focused.el.focus({ preventScroll: true }); } catch (_) {}
                try { if (typeof focused.from === 'number') focused.el.setSelectionRange(focused.from, focused.to); } catch (_) {}
            }
            cards.forEach((c, k) => fillCard(k));
            panel.dataset.dir = st.dir;
            list.hidden = st.contentMode;
            contentSlot.hidden = !st.contentMode;
            if (window.NekoUI && typeof window.NekoUI.attachScrollHint === 'function') window.NekoUI.attachScrollHint(list);
        }
        // 往上开时列表滚在最底下（最要紧的那几行紧挨窗台）；上面还有东西时上沿淡出
        function moreUp() { list.dataset.nkmMoreUp = list.scrollTop > 12 ? 'true' : 'false'; }
        function scrollHome() {
            list.scrollTop = st.dir === 'up' ? list.scrollHeight : 0;
            moreUp();
        }

        // ── 位置和宽度：都是窗口里的坐标，星在 (st.x, st.y) ──
        function deskSize() { return { W: Math.max(1, window.innerWidth || 1), H: Math.max(1, window.innerHeight || 1) }; }
        function defaultPlace() {
            const d = deskSize();
            // 默认位置照原来的悬浮窗：右侧、竖直居中、离右边 20px（按展开的面板算）
            return { x: d.W - 20 - st.w + STAR_IN, y: Math.round((d.H - (st.H || 400)) / 2) + SILL_H / 2 };
        }
        // 面板的左边相对星在哪：平时在星左边 30px；贴着右边放不下时往左让，星还是不动
        function panelLeftFor(x) {
            const d = deskSize();
            let pl = -STAR_IN;
            if (x + pl + st.w > d.W - MARGIN) pl = d.W - MARGIN - st.w - x;
            if (x + pl < MARGIN) pl = MARGIN - x;
            return Math.min(pl, -STAR_IN);
        }
        function clampPlace(x, y) {
            const d = deskSize();
            x = clamp(x, MARGIN + STAR_IN, Math.max(MARGIN + STAR_IN, d.W - MARGIN - Math.max(sillEnd(), CORNER + 8)));
            if (st.open || (tr && tr.target === 'open')) {
                if (st.dir === 'down') y = clamp(y, MARGIN, Math.max(MARGIN, d.H - MARGIN - st.H));
                else y = clamp(y, Math.min(MARGIN + st.H, d.H - MARGIN), d.H - MARGIN);
            } else {
                y = clamp(y, MARGIN + CAT + 6, Math.max(MARGIN + CAT + 6, d.H - MARGIN));
            }
            return { x, y };
        }
        function measure() {
            const d = deskSize();
            if (standalone) st.w = d.W;
            root.style.setProperty('--nkm-w', st.w + 'px');
            panel.style.setProperty('--nkm-panel-max', Math.round(standalone ? d.H : d.H * .6) + 'px');
            st.H = panel.offsetHeight;
            root.style.setProperty('--nkm-h', st.H + 'px');
        }
        // 壳的样子：四条边离面板那个盒子各缩进多少、圆角多大。收起时就是窗台那一条（从星到最后一只猫后面一点，6px 高）
        function shellAt(open) {
            if (open) return { it: 0, ir: 0, ib: 0, il: 0, rad: CORNER };
            const il = -2 - st.pl, ir = st.pl + st.w - sillEnd();
            return st.dir === 'down'
                ? { it: 0, ib: st.H - SILL_H, il, ir, rad: SILL_H / 2 }
                : { it: st.H - SILL_H, ib: 0, il, ir, rad: SILL_H / 2 };
        }
        const px = (v) => v.toFixed(2) + 'px';
        const shellKf = (o, keys) => {
            const all = { '--nkm-it': px(o.it), '--nkm-ir': px(o.ir), '--nkm-ib': px(o.ib), '--nkm-il': px(o.il), '--nkm-rad': px(o.rad) };
            if (!keys) return all;
            const r = {};
            keys.forEach((k) => { r[k] = all[k]; });
            return r;
        };
        function shellPose(o) {
            const kf = shellKf(o);
            Object.keys(kf).forEach((k) => wrap.style.setProperty(k, kf[k]));
            wrap.style.setProperty('--nkm-shade', st.open ? '1' : '0');
        }
        // 外框（#agent-task-hud）的盒子：包住此刻看得见的全部零件。桌面壳在 X11、Wayland、触屏、节能裁剪这几条路上
        // 只按它的盒子认可点区域，所以零件不能溢出到它外面；盒子又不能大得没边（大了就吞掉桌面上别处的点击）。
        // 坐标相对星；动画中途的东西（壳在变形、气泡在滑、猫在换座位）先把开始时的那一块留着（st.keep），播完再收紧
        function extentNow() {
            const R = [[-14, -14, 14, 14]];
            const closedish = !st.open || !!tr || !!(M && M.sill);
            if (closedish && !standalone) {
                const top = seats.length ? -(seats.some((x) => x.tag) ? TAG_TOP + 4 : CAT + 6) : -14;
                R.push([-4, top, Math.max(sillEnd(), 14) + 2, SILL_H / 2 + 4]);
            }
            if (st.open || tr) {
                const t = st.dir === 'down' ? -SILL_H / 2 : SILL_H / 2 - st.H;
                R.push([st.pl - GRIP - 1, t - 1, st.pl + st.w + GRIP + 1, t + st.H + 1]);
            }
            if (B.shown) {
                const g = (k) => parseFloat(bub.style.getPropertyValue(k)) || 0;
                const x = g('--bx'), y = g('--by'), w = g('--bw'), hh = g('--bh');
                if (w > 0 && hh > 0) R.push([x - 6, y - 14, x + w + 6, y + hh + 14]);
            }
            st.keep.forEach((k) => R.push(k.rect));
            return [Math.min(...R.map((r) => r[0])), Math.min(...R.map((r) => r[1])), Math.max(...R.map((r) => r[2])), Math.max(...R.map((r) => r[3]))];
        }
        let hostRect = null;
        function fitHost() {
            if (destroyed) return;
            if (standalone) {
                // 独立窗口：外框铺满窗口（样式表定的），星就在窗口里的 (st.x, st.y)
                hostRect = null;
                root.style.left = (st.x || 0) + 'px';
                root.style.top = (st.y || 0) + 'px';
                return;
            }
            const e = extentNow();
            const x = Math.round(st.x || 0), y = Math.round(st.y || 0);
            const L = Math.floor(e[0]), T = Math.floor(e[1]), Rr = Math.ceil(e[2]), Bb = Math.ceil(e[3]);
            hostRect = [L, T, Rr, Bb];
            host.style.left = (x + L) + 'px';
            host.style.top = (y + T) + 'px';
            host.style.width = (Rr - L) + 'px';
            host.style.height = (Bb - T) + 'px';
            root.style.left = (-L) + 'px';
            root.style.top = (-T) + 'px';
        }
        // 留住此刻的外框，直到 promise 落定（或超时）；落定后收紧
        function holdHost(promise, maxMs) {
            if (!hostRect) return;
            const k = { rect: hostRect.slice() };
            st.keep.push(k);
            const done = () => { const i = st.keep.indexOf(k); if (i >= 0) { st.keep.splice(i, 1); fitHost(); } };
            const timer = setTimeout(done, Math.max(200, maxMs || 3000));
            Promise.resolve(promise).then(() => { clearTimeout(timer); done(); }, () => { clearTimeout(timer); done(); });
        }
        // stay：差事变了引起的重排，星不挪（挪了就是一下跳）
        function layout(stay) {
            measure();
            if (standalone) { st.x = STAR_IN; st.y = SILL_H / 2; }
            else if (st.x === undefined || st.y === undefined || !Number.isFinite(st.x) || !Number.isFinite(st.y)) Object.assign(st, defaultPlace());
            const p = stay || standalone ? { x: st.x, y: st.y } : clampPlace(st.x, st.y);
            st.x = p.x; st.y = p.y;
            st.pl = standalone ? -STAR_IN : panelLeftFor(st.x);
            wrap.style.left = st.pl + 'px';
            wrap.style.setProperty('--nkm-star-x', (-st.pl) + 'px');
            root.dataset.dir = st.dir;
            shellPose(shellAt(st.open));
            const lab = st.open ? W('collapse') : W('expand');
            star.setAttribute('aria-label', lab);
            star.setAttribute('aria-expanded', String(st.open));
            star.title = lab;
            gripL.title = W('resizeHint'); gripR.title = gripL.title;
            // 行首那一格只裁到这一行的下沿：猫从行的下沿往上探出来
            rows.forEach((r) => {
                const gap = Math.max(4, r.row.offsetHeight - (r.ava.offsetTop + CAT));
                r.gap = gap;
                r.ava.style.clipPath = `inset(-40px -24px ${-gap}px -24px)`;
            });
            fitHost();
        }
        // 展开前决定往下开还是往上开：靠近底部放不下就从窗台往上开，窗台变成面板的下沿
        function decideDir() {
            if (standalone) return false;
            const d = deskSize();
            const dir = (st.y + st.H + MARGIN <= d.H || st.y - st.H - MARGIN < 0) ? 'down' : 'up';
            const changed = dir !== st.dir;
            st.dir = dir;
            root.dataset.dir = st.dir;
            return changed;
        }
        function save() {
            if (standalone) return;
            try { if (options.storage) options.storage.save({ x: st.x, y: st.y, w: st.w }); } catch (_) {}
        }

        // ── 距离：一样东西离窗台多远（近的那条边、远的那条边），用来排「近的先、远的后」 ──
        function distOf(el) {
            const wr = wrap.getBoundingClientRect(), r = el.getBoundingClientRect();
            return st.dir === 'down'
                ? { near: r.top - wr.top, far: r.bottom - wr.top }
                : { near: wr.bottom - r.bottom, far: wr.bottom - r.top };
        }
        // 相对星的坐标
        function relRect(el) {
            const o = root.getBoundingClientRect(), r = el.getBoundingClientRect();
            return { x: r.left - o.left, y: r.top - o.top, w: r.width, h: r.height };
        }
        // 同上，但按浏览器画盒子时的取整（盒子画在整像素上）：气泡挪到卡片上时用它，落定以后和真卡片一个像素都不差
        function snapRect(el) {
            const o = root.getBoundingClientRect(), r = el.getBoundingClientRect();
            const ox = Math.round(o.left), oy = Math.round(o.top);
            return { x: Math.round(r.left) - ox, y: Math.round(r.top) - oy, w: Math.round(r.right) - Math.round(r.left), h: Math.round(r.bottom) - Math.round(r.top) };
        }
        const seatCenter = (i) => ({ x: seatX(i), y: 2 - CAT / 2 });
        function avaCenter(r) { const q = relRect(r.ava); return { x: q.x + CAT / 2, y: q.y + CAT / 2 }; }
        function seatFoot(i) { return { x: seatX(i), y: 0 }; }
        function avaFoot(r) { const q = relRect(r.ava); return { x: q.x + CAT / 2, y: q.y + CAT }; }
        // 面板的列表滚到哪了：只给看得见的行播猫的动作，看不见的行跟着淡入
        function visibleRows() {
            const lr = list.getBoundingClientRect();
            return rows.filter((r) => { const q = r.item.getBoundingClientRect(); return q.top < lr.bottom - 24 && q.bottom > lr.top + 4; });
        }
        function fullyVisible(el) {
            const lr = list.getBoundingClientRect(), q = el.getBoundingClientRect();
            return !list.hidden && q.top >= lr.top - 1 && q.bottom <= lr.bottom + 1;
        }

        // =================================================================
        // 气泡：全场只有一个。它不关了再开，它是挪过去的
        // =================================================================
        const B = { key: null, ckey: null, shown: false, pages: [], anims: [] };
        // 气泡里的内容自己变了高（回答没成功多出一行提示、展开设置改动的明细）：气泡的玻璃、尾巴、外框跟着重新量
        const pageSizes = typeof ResizeObserver === 'function'
            ? new ResizeObserver(() => { if (!destroyed && !tr && B.shown && !st.open) syncBubble(); })
            : null;
        const B_LEN = ['--bx', '--by', '--bw', '--bh', '--tx'];
        const B_NUM = ['--bv', '--bt', '--bcard', '--bgone'];
        function bRead() {
            const cs = getComputedStyle(bub);
            const o = {};
            B_LEN.concat(B_NUM).forEach((k) => { o[k] = parseFloat(cs.getPropertyValue(k)) || 0; });
            return o;
        }
        function bFmt(o) {
            const r = {};
            Object.keys(o).forEach((k) => { if (k.startsWith('--')) r[k] = B_LEN.includes(k) ? px(o[k]) : String(+(+o[k]).toFixed(4)); });
            return r;
        }
        function bSet(o) { const f = bFmt(o); Object.keys(f).forEach((k) => bub.style.setProperty(k, f[k])); }
        // 把气泡此刻的样子定下来（不管它正在滑、在出来还是在收回去），收掉它身上的动画：接下来的动作都从这里出发，不跳
        function bFreeze() {
            const v = bRead();
            const pv = B.pages.map((p) => parseFloat(getComputedStyle(p.el).getPropertyValue('--pv')) || 0);
            bSet(v);
            B.pages.forEach((p, i) => p.el.style.setProperty('--pv', String(pv[i])));
            animsOf(bub).forEach((a) => { if (a.id !== 'glow') a.cancel(); });
            B.pages.forEach((p) => animsOf(p.el).forEach((a) => a.cancel()));
            B.anims = [];
        }
        // 不在过渡里时，气泡自己的动画
        function own(el, kf, o, id) {
            const a = el.animate(kf, { duration: Math.max(0, o.d || 0), delay: Math.max(0, o.at || 0), easing: o.e || 'linear', fill: 'backwards' });
            a.playbackRate = st.speed;
            if (id) a.id = id;
            B.anims.push(a);
            return a;
        }
        function cardWidth(key) {
            const c = cards.get(key);
            if (c && c.offsetWidth) return c.offsetWidth;
            return st.w - 2 * 12 - 2 * 8;
        }
        // 问话的那只猫上该显示的东西（气泡平时、收起时问答卡变回来的那一个，用同一个 ckey）
        function askWant(s) {
            const e = askOf(s);
            // ckey 里带上问话那一块是第几个：同一件差事又问了一句（哪怕字一样），气泡也认得是新的一问
            return { seat: s, key: seatKeyOf(s), type: 'ask', entry: e, ckey: ['ask', seatKeyOf(s), e ? e.key : '', e ? askNodeFor(e).dataset.serial : '', ''].join(':') };
        }
        // 正说着一句话的那个座位。整个刚露出来时先等它坐稳；问话的输入框里正打着字时不抢气泡
        function noteSeat() {
            if (st.arriving || (bub.contains(document.activeElement) && /^(INPUT|TEXTAREA)$/.test(document.activeElement.tagName))) return null;
            return seats.find((x) => x.unit && isNote(x.unit.tasks[0]) && x.unit.tasks[0].speaking) || null;
        }
        function bubbleWant() {
            if (!seats.length || root.hidden || standalone) return null;
            let s = null, why = 'ask';
            if (st.pinnedKey && (s = seatByKey(st.pinnedKey))) why = 'pin';
            else if (st.hoverKey && (s = seatByKey(st.hoverKey))) why = 'hover';
            // 差事办完的那句排在一句话前面：它到点就没了；一句话让出气泡时不计时，等它说完再接着说完
            else if (st.say && (s = seatByKey(st.say.key))) why = 'say';
            else if ((s = noteSeat())) why = 'note';
            else s = seats.find((x) => askOf(x)) || null;
            if (!s) return null;
            const t = s.unit && s.unit.tasks[0];
            let type = 'row';
            if (!s.unit) type = 'more';
            else if (isNote(t)) type = 'note';   // 鼠标指着它时也是同一页：它自己冒出来的那个气泡不换样子
            else if (why === 'say') type = 'say';
            else if (askOf(s)) return askWant(s);
            const ckey = [type, seatKeyOf(s), t ? t.status : '', type === 'say' ? st.say.text : '', type === 'more' ? s.more.length : '', t ? (t.doing || '') + '|' + (t.note || '') : ''].concat(type === 'note' ? [t.title, t.when || ''] : []).join(':');
            return { seat: s, key: seatKeyOf(s), type, ckey };
        }
        function makePage(want) {
            const s = want.seat, t = s.unit && s.unit.tasks[0];
            const en = want.type === 'ask' ? (want.entry || askOf(s)) : null;
            const el = h('div', 'nkm-bub__page');
            let w = 252, askId = null, title = null, held = false;
            if (want.type === 'row') {
                const r = h('div', 'nkh-row');
                r.dataset.status = t.status;
                r.appendChild(rowMain(t));
                el.appendChild(r);
            } else if (want.type === 'more') {
                const n = s.more.reduce((a, u) => a + u.tasks.length, 0);
                title = h('div', 'nkh-bubble__title');
                title.appendChild(h('b', '', W('moreTasks', { count: n })));
                el.appendChild(title);
                const ul = h('ul', 'nkh-bubble__more');
                const all = s.more.flatMap((u) => u.tasks);
                all.slice(0, 4).forEach((x) => ul.appendChild(h('li', '', x.title)));
                if (all.length > 4) ul.appendChild(h('li', '', '……'));
                el.appendChild(ul);
                w = 228;
            } else {
                title = h('div', 'nkh-bubble__title');
                title.appendChild(h('b', '', (en ? en.who : t.who) || W('pluginFallback')));
                title.appendChild(document.createTextNode(` · ${want.type === 'note' ? t.when || W('justNow') : en ? en.title : t.title}`));
                el.appendChild(title);
                if (want.type === 'note') {
                    el.setAttribute('role', 'status');
                    const words = h('div', 'nkh-bubble__say nkh-bubble__say--note', t.title);
                    words.dataset.source = t.source;
                    el.appendChild(words);
                } else if (want.type === 'say') el.appendChild(h('div', 'nkh-bubble__say', st.say.text));
                else {
                    w = cardWidth(en.key);
                    relocate(askNodeFor(en), el);
                    askId = en.key;
                    held = true;
                }
            }
            el.style.width = w + 'px';
            el.style.setProperty('--pv', '0');
            bub.appendChild(el);
            if (pageSizes) pageSizes.observe(el);
            const ph = el.offsetHeight;
            if (title) el.style.setProperty('--btitle', (title.offsetHeight + 4) + 'px');
            if (held) fillCard(askId);
            return { el, ckey: want.ckey, askId, w, h: ph, cap: 0, leaving: false };
        }
        // 这一页全露出来要多高（pg.h）。收短着的先放开再量，量完收回原样，滚到哪也留着
        function pageNeed(pg) {
            const el = pg.el;
            if (!pg.cap) return el.offsetHeight;
            const diffs = el.querySelector('.nkh-ask__diffs'), cut = el.style.getPropertyValue('--nkh-diffs');
            const at = el.scrollTop, diffsAt = diffs ? diffs.scrollTop : 0;
            el.style.maxHeight = '';
            el.style.removeProperty('--nkh-diffs');
            const need = el.offsetHeight;
            el.style.maxHeight = pg.cap + 'px';
            if (cut) el.style.setProperty('--nkh-diffs', cut);
            if (diffs) diffs.scrollTop = diffsAt;
            el.scrollTop = at;
            return need;
        }
        // 猫的上面和下面都放不下这一页时，收短到那一边剩下的高度，自己滚。
        // 里面有「改前改后」那一块的（它本来就自己滚），先收它，让下面的回答按钮尽量留在外面
        function bCap(pg, room) {
            const el = pg.el, cap = room < pg.h - .5 ? room : 0;
            if (!cap && !pg.cap) return;
            pg.cap = cap;
            const diffs = cap ? el.querySelector('.nkh-ask__diffs') : null, at = diffs ? diffs.scrollTop : 0;
            el.style.removeProperty('--nkh-diffs');
            el.style.maxHeight = cap ? cap + 'px' : '';
            if (diffs && diffs.offsetHeight) {
                el.style.setProperty('--nkh-diffs', Math.max(DIFFS_MIN, diffs.offsetHeight - (pg.h - cap)) + 'px');
                diffs.scrollTop = at;
            }
            el.classList.toggle('is-tight', !!cap);
            if (cap && window.NekoUI && typeof window.NekoUI.attachScrollHint === 'function') window.NekoUI.attachScrollHint(el);   // 「下面还有」
        }
        // 收短着的那一页跟着玻璃一起长开（变成问答卡）或者一起收短（从问答卡变回来）
        function bCapMove(pg, opening, o) {
            if (!pg.cap) return;
            const kf = (a, b) => (opening ? [{ maxHeight: a }, { maxHeight: b }] : [{ maxHeight: b }, { maxHeight: a }]);
            A(pg.el, kf(pg.cap + 'px', pg.h + 'px'), o);
            const diffs = pg.el.querySelector('.nkh-ask__diffs'), cut = pg.el.style.getPropertyValue('--nkh-diffs');
            if (diffs && cut) A(diffs, kf(cut, DIFFS_MAX + 'px'), o);
        }
        function dropPage(p) {
            if (p.askId !== null) {
                const n = askNodes.get(p.askId), c = cards.get(p.askId);
                if (n && p.el.contains(n)) { if (c) { relocate(n, c); fillCard(p.askId); } else n.remove(); }
            }
            if (pageSizes) pageSizes.unobserve(p.el);
            p.el.remove();
            B.pages = B.pages.filter((x) => x !== p);
        }
        // 气泡的框放在哪、多高：猫头上方（头顶有记号的让开记号），窗口顶上放不下时放到猫下方；
        // 两边都放不下就放宽裕的那一边，高度封到那一边剩下的（窗口矮，或者悬浮窗停在半中间）
        function bTarget(pg, s) {
            const cx = seatX(s.i);
            let left = clamp(cx - pg.w / 2, -24, Math.max(-24, sillEnd() - pg.w + 24));
            // 星放得贴着窗口右边（或左边）时，气泡整个让回窗口里；尾巴照旧按最后的位置指着那只猫
            const d = deskSize(), lo = MARGIN - (st.x || 0), hi = d.W - MARGIN - (st.x || 0) - pg.w;
            left = hi >= lo ? clamp(left, lo, hi) : lo;
            // 气泡下沿一律让开头顶记号的那一层（有一只猫带记号就按它算）：宽气泡会盖到邻座，换猫时也不上下跳
            const tip = seats.some((x) => x.tag) ? TAG_TOP + 10 : CAT + 14;
            const drop = SILL_H / 2 + 16;
            const over = st.y - tip - MARGIN, under = d.H - MARGIN - st.y - drop;
            const place = pg.h > over && under > over ? 'below' : 'above';
            const bh = Math.min(pg.h, Math.max(1, Math.floor(place === 'above' ? over : under)));
            return { '--bx': left, '--by': place === 'above' ? -tip - bh : drop, '--bw': pg.w, '--bh': bh, '--tx': clamp(cx - left, 22, pg.w - 22), place };
        }
        const geom = (o) => ({ '--bx': o['--bx'], '--by': o['--by'], '--bw': o['--bw'], '--bh': o['--bh'], '--tx': o['--tx'] });
        // 气泡去它该去的地方：没出来就从猫那里出来；出来着就滑过去（里面的内容交叉淡变，高度跟着内容平滑变）
        function bGo(want, quick) {
            const tk = tokens();
            const before = B.shown ? bRead() : null;
            const visible = before && before['--bv'] > .02;
            bFreeze();
            let pg = B.pages.find((p) => p.ckey === want.ckey);
            if (!pg) { pg = makePage(want); B.pages.push(pg); }
            pg.leaving = false; pg.el.classList.remove('is-leaving');
            const tg = bTarget(pg, want.seat);
            bCap(pg, tg['--bh']);
            B.key = want.key; B.ckey = want.ckey; B.shown = true;
            bub.dataset.shown = 'true';
            const others = B.pages.filter((p) => p !== pg);
            if (quick || noMotion()) {
                others.forEach(dropPage);
                bub.dataset.place = tg.place;
                bSet(Object.assign(geom(tg), { '--bv': 1, '--bt': 1, '--bcard': 0, '--bgone': 0 }));
                pg.el.style.setProperty('--pv', '1');
                fitHost();
                return;
            }
            if (!visible) {
                // 进场：从这只猫出发（尾巴尖那一头先出来）
                others.forEach(dropPage);
                bub.dataset.place = tg.place;
                bSet(Object.assign(geom(tg), { '--bt': 1, '--bcard': 0, '--bgone': 0, '--bv': 1 }));
                pg.el.style.setProperty('--pv', '1');
                fitHost();
                own(bub, [{ '--bv': String(before ? before['--bv'] : 0) }, { '--bv': '1' }], { d: tk.bub, e: tk.ease });
                if (tk.motion === 'star') {
                    own(bub, [{ '--bglow': '1' }, { '--bglow': '0' }], { d: tk.after, e: tk.easeFx }, 'glow');
                    own(pg.el, [{ filter: 'brightness(.3)' }, { filter: 'brightness(1)' }], { d: tk.bub * 1.6, e: 'ease-out' });   // 内容从暗处显出来
                }
                return;
            }
            // 滑过去：框、尾巴尖横着挪到新那只猫的头上，内容交叉淡变
            const flip = bub.dataset.place !== tg.place;
            bub.dataset.place = tg.place;
            const to = Object.assign(geom(tg), { '--bv': 1, '--bt': 1, '--bcard': 0, '--bgone': 0 });
            bSet(to);
            const from = flip ? Object.assign({}, to, { '--bx': before['--bx'], '--tx': before['--tx'] }) : before;
            const slide = own(bub, [bFmt(Object.assign({}, from, { '--bcard': before['--bcard'], '--bgone': before['--bgone'] })), bFmt(to)], { d: tk.slide, e: tk.glide });
            holdHost(slide.finished, tk.slide * 4 + 200);
            fitHost();
            const pv0 = parseFloat(pg.el.style.getPropertyValue('--pv')) || 0;
            pg.el.style.setProperty('--pv', '1');
            // 交叉淡变：旧的先走、新的紧跟着来，中间不留一段空着的玻璃
            if (pv0 < .999) own(pg.el, [{ '--pv': String(pv0) }, { '--pv': '1' }], { at: tk.slide * .12 * (1 - pv0), d: tk.slide * .36 * (1 - pv0), e: 'ease-out' });
            others.forEach((p) => {
                p.leaving = true; p.el.classList.add('is-leaving');
                const v0 = parseFloat(p.el.style.getPropertyValue('--pv')) || 0;
                p.el.style.setProperty('--pv', '0');
                const a = own(p.el, [{ '--pv': String(v0) }, { '--pv': '0' }], { d: tk.slide * .3 * v0, e: 'ease-in' });
                a.finished.then(() => { if (p.leaving) dropPage(p); }).catch(() => {});
            });
        }
        // 收回它的猫：尾巴尖那一头最后收进去
        function bLeave(quick) {
            const tk = tokens();
            const before = bRead();
            bFreeze();
            B.key = null; B.ckey = null;
            B.pages.forEach((p) => { p.leaving = true; p.el.classList.add('is-leaving'); });
            const finish = () => { if (B.key !== null) return; B.pages.slice().forEach(dropPage); B.shown = false; bub.dataset.shown = 'false'; fitHost(); };
            bSet({ '--bv': 0 });
            if (quick || noMotion() || before['--bv'] < .02) { finish(); return; }
            const a = own(bub, [{ '--bv': String(before['--bv']) }, { '--bv': '0' }], { d: tk.bub * before['--bv'], e: tk.glide });   // 收回去用气泡挪动那条缓动：星辉的 --nk-ease 头 20ms 就收掉四成，看着是一下没了（晴窗两条是同一条）
            a.finished.then(finish).catch(() => {});
        }
        function bHideNow() {
            bFreeze();
            B.key = null; B.ckey = null;
            B.pages.slice().forEach(dropPage);
            B.shown = false; bub.dataset.shown = 'false';
            bSet({ '--bv': 0, '--bcard': 0, '--bgone': 0, '--bt': 1 });
        }
        function syncBubble(quick) {
            if (st.open || tr || destroyed) return;
            const want = root.hidden ? null : bubbleWant();
            if (!want) { if (B.key !== null) bLeave(quick); else if (B.shown && !B.anims.length) { bHideNow(); fitHost(); } return; }
            if (B.key !== null && B.ckey === want.ckey) {
                const pg = B.pages.find((p) => p.ckey === want.ckey);
                // 量过的高度可能是外框还没显示时量的（那时是 0）：重新量一次
                const ph = pageNeed(pg);
                if (ph && Math.abs(ph - pg.h) > .5) {
                    pg.h = ph;
                    const ti = pg.el.querySelector(':scope > .nkh-bubble__title');
                    if (ti) pg.el.style.setProperty('--btitle', (ti.offsetHeight + 4) + 'px');
                }
                const tg = bTarget(pg, want.seat);
                const moved = B_LEN.some((k) => Math.abs((parseFloat(bub.style.getPropertyValue(k)) || 0) - tg[k]) > .5) || bub.dataset.place !== tg.place;
                // 框不用动，里面也可能变了（没答成的那行字出来、收走）：「改前改后」那一块按新的高度重新收
                if (!moved) { bCap(pg, tg['--bh']); return; }
            }
            bGo(want, quick);
        }

        // ── 鼠标在窗台这一带：指的是横向离鼠标最近的那只猫；猫和猫之间的缝、压住的边都算 ──
        function relP(e) { const r = root.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; }
        function zoneInfo(p) {
            const n = seats.length;
            if (!n || root.hidden) return null;
            const x0 = seatX(0) - CAT / 2 - 8, x1 = seatX(n - 1) + CAT / 2 + 8;
            const inX = p.x >= x0 && p.x <= x1;
            const body = inX && p.y >= -CAT - 8 && p.y <= SILL_H / 2 + 8;
            const headr = inX && p.y >= -TAG_TOP - 8 && p.y < -CAT - 8;
            let near = 0, best = Infinity;
            seats.forEach((s, i) => { const d = Math.abs(p.x - seatX(i)); if (d < best) { best = d; near = i; } });
            let onBub = false, corridor = false, rect = null;
            if (B.key !== null) {
                const v = bRead();
                if (v['--bv'] > .3) {
                    rect = { L: v['--bx'] - 6, R: v['--bx'] + v['--bw'] + 6, T: v['--by'] - 6, B: v['--by'] + v['--bh'] + 6 };
                    const above = bub.dataset.place !== 'below';
                    onBub = p.x >= rect.L && p.x <= rect.R && p.y >= rect.T && p.y <= rect.B + (above ? 8 : 0);
                    const s = seatByKey(B.key);
                    if (s) {
                        const cx = seatX(s.i);
                        const cl = Math.min(rect.L, cx - CAT / 2), cr = Math.max(rect.R, cx + CAT / 2);
                        corridor = above
                            ? p.x >= cl && p.x <= cr && p.y >= rect.B && p.y <= -CAT
                            : p.x >= cl && p.x <= cr && p.y >= SILL_H / 2 && p.y <= rect.T;
                    }
                }
            }
            return { body, headr, onBub, corridor, near, rect, inside: body || headr || onBub || corridor };
        }
        function setHover(k) {
            if (st.hoverKey === k) return;
            st.hoverKey = k;
            syncBubble();
        }
        // 从猫往气泡上移（去点回答）时，路上会扫过邻座的头：鼠标在「起点—气泡下沿两角」这个三角里、并且在往气泡那边走，就不换猫
        function aimingAtBubble(prev, p, z) {
            if (!prev || !st.anchor || !z.rect || performance.now() - st.anchorT > 500) return false;
            const dx = p.x - prev.x, dy = p.y - prev.y;
            const above = bub.dataset.place !== 'below';
            const toward = above ? (dy < 0 && -dy >= .3 * Math.abs(dx)) : (dy > 0 && dy >= .3 * Math.abs(dx));
            if (!toward) return false;
            const yb = above ? z.rect.B + 4 : z.rect.T - 4;
            return inTri(p, st.anchor, { x: z.rect.L - 12, y: yb }, { x: z.rect.R + 12, y: yb });
        }
        let lastClient = null;   // 鼠标最后在哪（过渡里也记着：收起落定时鼠标已经停在猫上，要照样认）
        function onPointer(e) {
            lastClient = { clientX: e.clientX, clientY: e.clientY };
            if (st.open || tr || root.hidden || standalone || (drag && drag.moved)) return;
            const p = relP(e);
            const z = zoneInfo(p);
            if (!z) return;
            const prev = st.lastP;
            st.lastP = p;
            const tk = tokens();
            if (!z.inside) {
                // 在气泡里刚回答完：鼠标离开这一带就算「走了」，再进来照常
                if (st.quiet) { st.quiet = false; st.inZone = false; st.hoverKey = null; maybeReorder(); return; }
                if (st.inZone) {
                    st.inZone = false;
                    clearTimeout(st.enterTimer); st.enterTimer = 0;
                    clearTimeout(st.leaveTimer);
                    // 离开以后等一会儿（中途回来就当没离开）；正在气泡里打字的不收
                    st.leaveTimer = setTimeout(() => {
                        st.leaveTimer = 0;
                        if (st.inZone) return;
                        if (bub.contains(document.activeElement) && document.activeElement.tagName === 'INPUT') return;
                        st.hoverKey = null; st.anchor = null; syncBubble(); maybeReorder();
                    }, tk.linger);
                }
                return;
            }
            // 刚回答完、鼠标还停在原地：不因为它还在这一带就又弹出一个指着最近那只猫的气泡
            if (st.quiet) { st.inZone = true; return; }
            clearTimeout(st.leaveTimer); st.leaveTimer = 0;
            if (!st.inZone) {
                st.inZone = true;
                if (st.hoverKey === null) {
                    // 从外面第一次进来：停一会儿再出气泡，路过不闪
                    clearTimeout(st.enterTimer);
                    st.enterTimer = setTimeout(() => {
                        st.enterTimer = 0;
                        if (!st.inZone || st.open || tr || !st.lastP) return;
                        const zz = zoneInfo(st.lastP);
                        if (zz && (zz.body || zz.headr) && !zz.onBub && !zz.corridor) { const s = seats[zz.near]; st.anchor = st.lastP; st.anchorT = performance.now(); setHover(seatKeyOf(s)); }
                    }, noMotion() ? 0 : tk.dwell);
                    return;
                }
            }
            if (st.enterTimer) return;
            if (z.onBub || z.corridor) return;               // 在气泡上、在猫和气泡之间：气泡不换猫、不收
            const k = seatKeyOf(seats[z.near]);
            if (z.body && k === B.key) { st.anchor = p; st.anchorT = performance.now(); }
            if (k === st.hoverKey) return;
            if (aimingAtBubble(prev, p, z)) return;
            if (z.headr && st.hoverKey !== null && st.hoverKey === B.key) return;   // 头顶上面那一截：往气泡去的路上，不换
            setHover(k);
        }
        const offs = [];
        function on(target, type, fn, opt) { target.addEventListener(type, fn, opt); offs.push(() => target.removeEventListener(type, fn, opt)); }
        let composing = false;
        root.addEventListener('compositionstart', () => { composing = true; });
        root.addEventListener('compositionend', () => { composing = false; setTimeout(() => { if (!composing && !pend) flushHeld(); }, 0); });
        on(window, 'pointermove', onPointer, { passive: true });
        // 鼠标在展开的面板里：差事行不换位置；离开面板以后，要是先后该变了，各行平滑地挪到新位置
        wrap.addEventListener('pointermove', () => { if (st.open) st.overPanel = true; }, { passive: true });
        on(window, 'pointermove', () => { if (root.dataset.still) delete root.dataset.still; }, { passive: true });
        wrap.addEventListener('pointerleave', () => { if (!st.overPanel) return; st.overPanel = false; if (st.open) maybeReorder(); });
        // 打完字离开了输入框：等着的那一句现在可以说了
        bub.addEventListener('focusout', () => setTimeout(() => { if (!destroyed && noteSeat()) syncBubble(); }, 0));
        // 点别处、按 Esc：松开钉住的气泡
        on(document, 'pointerdown', (e) => {
            if (st.pinnedKey === null) return;
            if (e.target.closest && e.target.closest('.nkm-seat, .nkm-bub__page')) return;
            st.pinnedKey = null;
            syncBubble();
        }, true);
        on(document, 'keydown', (e) => {
            if (e.key !== 'Escape' || st.pinnedKey === null) return;
            st.pinnedKey = null;
            syncBubble();
        });

        // 回答了问话（总纲 3.6 的「等到亮起来就关」）：
        // 1. 被点的那颗先变成点亮的样子、播「刚刚被点亮」那一下；同一组别的回答淡到四成，整块不再接受点击（打字的：输入框不能再改）
        // 2. 等它亮起来（NekoUI.waitFlash：亮了就走，最多等 --nk-t-base），也等回答真的送到（请求有了结果）
        // 3. 两样都到了再改差事：这只猫的问号记号淡出、姿态交叉淡变成干活；气泡收回它的猫（还有别的猫在问就滑过去），
        //    面板里问答卡收起来、下面的行平滑地移上来（rebuild 里接）。没送到：退回原样，问话那一块自己写出为什么
        const ANSWER_LOCK_MS = 700;   // 回答完以后这么久不收新的回答（比系统的双击间隔长一点）
        const ANSWER_HOLD_MS = 4000;  // 等回答结果时外面来的变化最多压这么久，再久就先放进来（问话那一块照旧留着）
        let pend = null;   // 点了回答、正等按钮亮起来和请求的结果：{ key, btn, input, inBubble, lit, ok }
        function answerStart(key, btn, input) {
            if (pend) return false;
            // 刚回答完的那一小会儿不收新的回答：气泡滑到下一只猫、或者下面的行移上来以后，新的回答按钮可能正好落在没动过的鼠标底下，
            // 连点两下会把下一个问话也答了（可能是一颗「只这一次」的放行）
            if (performance.now() < (st.answerLock || 0)) return false;
            const box = askNodes.get(key);
            if (box) box.dataset.answered = 'true';
            if (btn) {
                btn.classList.add('is-chosen');
                btn.setAttribute('aria-pressed', 'true');
                if (window.NekoUI) window.NekoUI.flash(btn);
            }
            if (input) { input.readOnly = true; input.setAttribute('aria-readonly', 'true'); }
            const p = { key, btn, input, inBubble: !!(box && box.closest('.nkm-bub')), lit: false, ok: false, released: false };
            pend = p;
            const lit = () => { p.lit = true; settlePend(p); };
            if (noMotion() || !btn || !window.NekoUI) lit(); else window.NekoUI.waitFlash(btn).then(lit, lit);
            p.cap = setTimeout(() => { if (pend !== p) return; p.released = true; flushHeld(); }, ANSWER_HOLD_MS);
            return true;
        }
        function answerEnd(key, ok) {
            const p = pend;
            if (!p || p.key !== key) return;
            if (ok) { p.ok = true; settlePend(p); return; }
            pend = null;
            clearTimeout(p.cap);
            const box = askNodes.get(key);
            if (box) delete box.dataset.answered;
            if (p.btn) { p.btn.classList.remove('is-chosen'); p.btn.removeAttribute('aria-pressed'); if (window.NekoUI) window.NekoUI.cancelFlash(p.btn); }
            if (p.input) { p.input.readOnly = false; p.input.removeAttribute('aria-readonly'); }
            flushHeld();
        }
        function settlePend(p) {
            if (pend !== p || !p.lit || !p.ok) return;
            pend = null;
            clearTimeout(p.cap);
            commitAnswer(p);
        }
        function commitAnswer(p) {
            st.answerLock = performance.now() + ANSWER_LOCK_MS / (st.speed || 1);
            root.dataset.still = 'true';   // 鼠标没动之前，移到它底下的行不出悬停的样子（见样式里 data-still）
            askNodes.delete(p.key);   // 答过的这一块只留在正在收的气泡 / 卡片里，不再拿出来用
            const k = 't:' + String(p.key).split('/')[0];
            if (st.pinnedKey === k) st.pinnedKey = null;
            if (st.hoverKey === k) st.hoverKey = null;
            if (p.inBubble && !st.open) { st.quiet = true; st.hoverKey = null; clearTimeout(st.enterTimer); st.enterTimer = 0; }
            const fresh = typeof options.onAnswered === 'function' ? options.onAnswered(p.key) : null;
            if (Array.isArray(fresh)) { st.held = null; setTasks(fresh); }
            else flushHeld();
        }
        function flushHeld() {
            if (!st.held) return;
            const n = st.held; st.held = null;
            setTasks(n);
        }
        // 「停下这件事」/「知道了，收走」：交给调用方发请求；请求在路上时这颗按钮不再收点击
        function stopTask(t, btn) {
            if (typeof options.onStop !== 'function') return;
            root.dataset.still = 'true';
            if (btn) { btn.disabled = true; btn.setAttribute('aria-busy', 'true'); }
            Promise.resolve(options.onStop(t)).then((ok) => {
                if (ok === false && btn && btn.isConnected) { btn.disabled = false; btn.removeAttribute('aria-busy'); }
            }, () => { if (btn && btn.isConnected) { btn.disabled = false; btn.removeAttribute('aria-busy'); } });
        }
        // 「全部停下」：交给调用方（它先问一句，再发请求）
        function stopAll(btn) {
            if (typeof options.onStopAll !== 'function') return;
            if (btn) btn.setAttribute('aria-busy', 'true');
            Promise.resolve(options.onStopAll()).finally(() => { if (btn && btn.isConnected) btn.removeAttribute('aria-busy'); });
        }

        // ── 过渡 ──
        const noMotion = () => st.forceReduce || reduceQuery.matches;
        function tokens() {
            const cs = getComputedStyle(root);
            const v = (n) => cs.getPropertyValue(n).trim();
            return {
                motion: v('--nkm-motion') || 'window',
                ease: v('--nk-ease') || 'ease', easeFx: v('--nk-ease-fx') || 'ease-out', glide: v('--nkm-ease-glide') || v('--nk-ease') || 'ease',
                grow: ms(v('--nkm-t-grow')), shrink: ms(v('--nkm-t-shrink')), trace: ms(v('--nkm-t-trace')),
                travel: ms(v('--nkm-t-travel')), blink: ms(v('--nkm-t-blink')), text: ms(v('--nkm-t-text')),
                squeeze: ms(v('--nkm-t-squeeze')), hop: ms(v('--nkm-t-hop')), stagger: ms(v('--nkm-stagger')),
                staggerSum: ms(v('--nkm-stagger-sum')), slide: ms(v('--nkm-t-slide')), bub: ms(v('--nkm-t-bub')),
                linger: ms(v('--nkm-t-linger')), dwell: ms(v('--nkm-t-dwell')), after: ms(v('--nkm-t-after')),
                fast: ms(v('--nk-t-fast')), base: ms(v('--nk-t-base')), fx: ms(v('--nk-t-fx')), glow: ms(v('--nk-t-glow')), slow: ms(v('--nk-t-slow')),
                fold: ms(v('--nkm-t-fold')), swap: ms(v('--nkm-t-swap'))
            };
        }
        // 一只接一只的间隔跟着数量收紧：全部错开加起来不超过 --nkm-stagger-sum
        function staggerFor(tk, n) {
            return n > 0 && tk.staggerSum ? Math.min(tk.stagger, tk.staggerSum / n) : tk.stagger;
        }
        // 钻窗台 / 从窗台后面探出来：猫往下滑 CAT + 12；头顶的记号离窗台更高，要多走一段才藏得住，和猫同一时长、同一缓动
        function duck(s, back, o) {
            const kf = (y) => (back ? [{ transform: `translateY(${y}px)` }, { transform: 'translateY(0)' }] : [{ transform: 'translateY(0)' }, { transform: `translateY(${y}px)` }]);
            A(s.el, kf(CAT + 12), o);
            if (s.tag) A(s.tag, kf(TAG_TOP + 6), o);
        }
        function SA(s, keyframes, o, opts) {
            A(s.el, keyframes, o, opts);
            if (s.tag) A(s.tag, keyframes, o, opts);
        }
        function A(el, keyframes, o, opts = {}) {
            const a = el.animate(keyframes, {
                duration: Math.max(0, o.d || 0), delay: Math.max(0, o.at || 0), easing: o.e || tr.tk.ease,
                fill: opts.fill || 'both', pseudoElement: opts.pseudo
            });
            a.playbackRate = st.speed;
            if (opts.id) a.id = opts.id;
            tr.all.push(a);
            if (!opts.decor) tr.core.push(a); else tr.decor.push(a);
            return a;
        }
        // 样式库现成的动画是挂类名播的（星的 nk-twinkle / nk-starburst、外壳的 nk-sheen、标题的 nk-streak）：
        // 挂上以后把它们收进这一次过渡，好一起反向
        function adopt(el, at) {
            const found = el.getAnimations({ subtree: true }).filter((a) => a.effect && a.effect.target === el && tr.all.indexOf(a) < 0);
            found.forEach((a) => {
                if (at) { const t = a.effect.getTiming(); a.effect.updateTiming({ delay: (parseFloat(t.delay) || 0) + at }); }
                a.playbackRate = st.speed;
                tr.all.push(a); tr.decor.push(a);
            });
        }
        function flashStar(at) {
            if (window.NekoUI) window.NekoUI.flash(star);
            adopt(star, at);
        }
        function classFx(el, cls, at) {
            el.classList.remove(cls);
            void el.offsetWidth;
            el.classList.add(cls);
            const before = tr.all.length;
            adopt(el, at);
            tr.all.slice(before).forEach((a) => a.finished.then(() => { if (!el.getAnimations().some((x) => x.playState === 'running' && x !== a)) el.classList.remove(cls); }).catch(() => {}));
        }
        // 「跳过去」：一只猫沿弧线从 from 飞到 to（坐标都相对星），软着陆不回弹
        function hop(srcPerch, from, to, o) {
            const c = srcPerch.cloneNode(true);
            c.style.position = 'absolute';
            c.style.left = (-CAT / 2) + 'px'; c.style.top = (-CAT) + 'px';
            fly.appendChild(c);
            tr.clones.push(c);
            const peak = Math.min(from.y, to.y) - 36;
            const frames = [];
            for (let i = 0; i <= 12; i++) {
                const s = i / 12;
                const x = from.x + (to.x - from.x) * s;
                const y = (1 - s) * (1 - s) * from.y + 2 * s * (1 - s) * peak + s * s * to.y;
                frames.push({ transform: `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`, opacity: 1 });
            }
            A(c, frames, o);
            A(c, [{ visibility: 'hidden' }, { visibility: 'visible', offset: 0.001 }, { visibility: 'visible', offset: .999 }, { visibility: 'hidden' }], o);
        }
        // 星辉「流光」：一点光沿一条短弧线从 from 走到 to，后面拖两颗渐小渐淡的光点。光是连续走过去的
        function mote(from, to, o) {
            const dx = to.x - from.x, dy = to.y - from.y;
            const side = st.dir === 'down' ? 1 : -1;
            const cx = (from.x + to.x) / 2 + dy * .22 * side, cy = (from.y + to.y) / 2 - dx * .22 * side;
            const path = [];
            for (let i = 0; i <= 16; i++) {
                const s = i / 16;
                const x = (1 - s) * (1 - s) * from.x + 2 * s * (1 - s) * cx + s * s * to.x;
                const y = (1 - s) * (1 - s) * from.y + 2 * s * (1 - s) * cy + s * s * to.y;
                path.push({ transform: `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)` });
            }
            [['', 0, 1], ['nkm-mote--trail', .14, .55], ['nkm-mote--trail2', .28, .3]].forEach(([cls, lag, alpha], k) => {
                const m = h('span', 'nkm-mote ' + cls);
                fly.appendChild(m);
                tr.clones.push(m);
                const at = o.at + o.d * lag * .5;
                A(m, path, { at, d: o.d, e: o.e }, { decor: k > 0 });
                // 起步时从猫收成的那一点亮起来，到了就融进那只猫（不往前后填：没轮到它时看不见）
                A(m, [{ opacity: 0 }, { opacity: alpha, offset: .12 }, { opacity: alpha, offset: .9 }, { opacity: 0 }], { at, d: o.d + tr.tk.blink * .4, e: 'linear' }, { decor: k > 0 });
            });
        }
        // 猫收成一点星光：缩小、变亮、没了（头顶的记号一起淡掉）
        function shrinkAway(p, tag, at) {
            const tk = tr.tk;
            A(p, [{ transform: 'scale(1)', opacity: 1, filter: 'brightness(1)' }, { transform: 'scale(.2)', opacity: 0, filter: 'brightness(2.6)' }], { at, d: tk.blink });
            if (tag) A(tag, [{ opacity: 1 }, { opacity: 0 }], { at, d: tk.blink * .8 });
        }
        // 闪成一点星光消失：一下缩小、变亮、没了，原地留一颗小星一亮就收（「闪现」）
        function blinkOut(p, hostEl, at) {
            const tk = tr.tk;
            A(p, [{ transform: 'scale(1)', opacity: 1, filter: 'brightness(1)' }, { transform: 'scale(.25)', opacity: 0, filter: 'brightness(2.6)' }], { at, d: tk.blink });
            const g = hostEl.querySelector(':scope > .nkm-glint');
            if (g) A(g, [{ opacity: 0, transform: 'scale(.3) rotate(0deg)' }, { opacity: 1, transform: 'scale(1.1) rotate(45deg)', offset: .3 }, { opacity: 0, transform: 'scale(.4) rotate(90deg)' }], { at: at + tk.blink * .4, d: tk.blink * 2.6, e: tk.easeFx }, { decor: true });
        }
        // 在自己的位置亮起来：过曝、一圈金光散开再慢慢收（nk-flare 的算式），带两三颗小星点（nk-sparks）
        function lightUp(p, hostEl, at, tag) {
            const tk = tr.tk;
            A(p, [{ opacity: 0, transform: 'scale(.6)' }, { opacity: 1, transform: 'scale(1)' }], { at, d: tk.blink * .6, e: tk.ease });
            if (tag) A(tag, [{ opacity: 0 }, { opacity: 1 }], { at, d: tk.blink * .6, e: 'linear' });
            const after = { decor: true, fill: 'forwards' };
            A(p, [{ '--nk-flare': 1 }, { '--nk-flare': 0 }], { at, d: tk.fx, e: tk.easeFx }, after);
            const f = hostEl.querySelector(':scope > .nkm-flare');
            if (f) A(f, [{ '--nk-flare': 1 }, { '--nk-flare': 0 }], { at, d: tk.fx, e: tk.easeFx }, after);
            const sp = hostEl.querySelector(':scope > .nkm-sparks');
            if (sp) A(sp, [{ '--nk-spark': 0 }, { '--nk-spark': 1 }], { at, d: tk.glow, e: 'cubic-bezier(.1, .7, .3, 1)' }, after);
        }

        function toggle() {
            if (standalone || destroyed) return;
            // 刚点了回答、按钮还在亮：不再等它亮完。请求已经回来就直接生效；还没回来就先展开 / 收起，问话那一块跟着挪
            if (pend) { pend.lit = true; settlePend(pend); }
            // 最后一件差事刚走、正在收起退场：没有可展开的东西，点星不把空面板打开（收起、退场照常播完）
            if (st.bye && !st.tasks.length && !st.present) return;
            if (M) { M.toggle = true; M.hurry(); return; }   // 差事变了的那一下赶快播完，接着展开 / 收起
            if (tr) { reverse(); return; }
            go(st.open ? 'close' : 'open');
        }
        // auto：最后一件差事走了、插件内容没了时的自动收起，不算用户的选择（不存、不改 wantOpen）
        function go(target, auto) {
            if (st.tasks.length === 0 && !st.bye && !st.present) return;
            st.hoverKey = null; st.pinnedKey = null; st.say = null; st.inZone = false; st.anchor = null; st.quiet = false; st.overPanel = false;
            clearTimeout(st.sayTimer); clearTimeout(st.enterTimer); clearTimeout(st.leaveTimer);
            st.enterTimer = 0; st.leaveTimer = 0;
            if (target === 'open') {
                measure();
                if (decideDir()) buildPanel();
                layout();
                scrollHome();
            }
            if (!auto) {
                st.peek = false;
                st.wantOpen = target === 'open';
                if (typeof options.onToggle === 'function') options.onToggle(target === 'open');
            }
            if (noMotion() || root.hidden || host.style.display === 'none') {
                if (target === 'open') bHideNow();
                commit(target === 'open' ? 'open' : 'closed');
                return;
            }
            const myGen = ++gen;
            tr = { target, all: [], core: [], decor: [], clones: [], gen: myGen, tk: tokens(), morph: null };
            root.dataset.state = 'moving';
            fitHost();
            bFreeze();
            const kind = tr.tk.motion === 'star' ? 'star' : 'window';
            if (target === 'open') (kind === 'star' ? openStar : openWindow)();
            else (kind === 'star' ? closeStar : closeWindow)();
            // 过渡期间列表按 overflow: hidden 算（总纲 3.6 的 .nk-scroll-settle），滚动条不会闪
            list.style.setProperty('--nk-scroll-settle', '60s');
            list.classList.add('nk-scroll-settle');
            settle(myGen);
        }
        function settle(myGen) {
            Promise.all(tr.core.map((a) => a.finished)).then(() => {
                if (!tr || tr.gen !== myGen) return;
                commit(tr.target === 'open' ? 'open' : 'closed');
            }).catch(() => {});
        }
        function reverse() {
            const myGen = ++gen;
            tr.gen = myGen;
            tr.target = tr.target === 'open' ? 'close' : 'open';
            tr.all.forEach((a) => { try { a.reverse(); } catch (_) {} });
            star.setAttribute('aria-label', tr.target === 'open' ? W('collapse') : W('expand'));
            // 开合到一半又点了：是用户的选择（自动收起的半路被点开也算）
            st.wantOpen = tr.target === 'open';
            if (typeof options.onToggle === 'function') options.onToggle(tr.target === 'open');
            settle(myGen);
        }
        function commit(state) {
            const done = tr;
            // 气泡先按它此刻的样子定下来（还在这次过渡的动画底下），再收掉动画：交接这一下不跳
            if (B.shown) bFreeze();
            tr = null;
            st.open = state === 'open';
            root.dataset.state = state;
            list.classList.remove('nk-scroll-settle');
            if (done) {
                done.core.forEach((a) => a.cancel());
                done.clones.forEach((c) => c.remove());
                // 余辉（星辉的金光、金线，晴窗那道斜光）让它播完；已经退回起点的直接收掉
                done.decor.forEach((a) => {
                    if (a.playbackRate < 0 || a.playState === 'finished') a.cancel();
                    else a.finished.then(() => a.cancel()).catch(() => {});
                });
            }
            const m = done && done.morph;
            if (m) m.card.style.visibility = '';
            if (st.open) {
                // 展开着的时候没有气泡：变成问答卡的那个，把问话那一块交还给卡片
                if (m) { const n = askNodes.get(m.askId); if (n) relocate(n, m.card); fillCard(m.askId); }
                bHideNow();
            }
            layout();
            if (!st.open) { syncBubble(); if (lastClient) onPointer(lastClient); }
            if (st.pending) { const p = st.pending; st.pending = null; setTasks(p); }
            else if (!st.open && st.bye && !st.tasks.length) farewell();
            else maybeReorder();
            runLater();
        }

        // ── 展开和收起时，气泡和问答卡是同一样东西 ──
        // 展开：气泡正显示着问话，它就变成那一行下面的问答卡（位置和大小连续地变过去，尾巴尖收掉，底从玻璃变成卡片的底）；
        // 显示的不是问话，就收回它的猫（那几行本来就在面板里）
        function bubbleOnOpen(reveal, startAt) {
            const tk = tr.tk;
            if (!B.shown) return null;
            const v = bRead();
            if (v['--bv'] < .02) { bHideNow(); return null; }
            const pg = B.pages.find((p) => !p.leaving && p.ckey === B.ckey);
            B.pages.filter((p) => p !== pg).forEach(dropPage);
            const card = pg && pg.askId !== null ? cards.get(pg.askId) : null;
            if (!card || !fullyVisible(card)) {
                A(bub, [{ '--bv': String(v['--bv']) }, { '--bv': '0' }], { d: tk.bub * v['--bv'] });
                return null;
            }
            const cr = snapRect(card);
            const far = distOf(card).far;
            // 等壳先从窗台长出去一截再动（不一开始就把窗台挡住），落到卡片的位置时那一块玻璃已经露出来了
            const at = startAt, end = Math.max(reveal(far) + 50, at + tk.slide);
            const D = end - at;
            const to = { '--bx': cr.x, '--by': cr.y, '--bw': cr.w, '--bh': cr.h, '--tx': v['--tx'] };
            A(bub, [bFmt(geom(v)), bFmt(to)], { at, d: D, e: tk.glide });
            bCapMove(pg, true, { at, d: D, e: tk.glide });
            A(bub, [{ '--bt': String(v['--bt']) }, { '--bt': '0' }], { at, d: D * .35 });
            A(bub, [{ '--bcard': '0' }, { '--bcard': '1' }], { at: at + D * .3, d: D * .5, e: 'linear' });
            // 玻璃最后才退：这时它已经落在卡片的位置上，底下是面板的玻璃，不会透出别的东西
            A(bub, [{ '--bgone': '0' }, { '--bgone': '1' }], { at: at + D * .78, d: D * .22, e: 'linear' });
            card.style.visibility = 'hidden';
            tr.morph = { card, askId: pg.askId };
            tr.bubbleEnd = end;
            return card;
        }
        // 收起：问答卡变成问话那只猫头上的气泡；卡片不在视野里时，气泡在那只猫落座时从猫那里出来
        function bubbleOnClose(covered, sink0, landAt) {
            const tk = tr.tk;
            const s = seats.find((x) => askOf(x));
            if (!s) return;
            const want = askWant(s);
            const t = want.entry;
            const card = cards.get(t.key);
            const morph = card && fullyVisible(card) && card.contains(askNodes.get(t.key));
            const cr = morph ? snapRect(card) : null;
            const cardFar = morph ? distOf(card).far : 0;
            B.pages.slice().forEach(dropPage);
            const pg = makePage(want);
            B.pages.push(pg);
            pg.el.style.setProperty('--pv', '1');
            const tg = bTarget(pg, s);
            bCap(pg, tg['--bh']);
            B.key = want.key; B.ckey = want.ckey; B.shown = true;
            bub.dataset.shown = 'true';
            bub.dataset.place = tg.place;
            const to = Object.assign(geom(tg), { '--bv': 1, '--bt': 1, '--bcard': 0, '--bgone': 0 });
            bSet(to);
            fitHost();
            if (morph) {
                card.style.visibility = 'hidden';
                const from = { '--bx': cr.x, '--by': cr.y, '--bw': cr.w, '--bh': cr.h, '--tx': tg['--tx'] };
                const at = Math.max(tk.slide * .25, Math.min(sink0, covered(cardFar) - tk.slide * .3)), d = Math.max(tk.slide, landAt - at);
                // 先在卡片的位置上把气泡的玻璃铺回来（还没动，底下是面板的玻璃），再挪到猫头上，尾巴尖最后长出来
                const g0 = Math.max(0, at - tk.slide * .25);
                A(bub, [{ '--bgone': '1' }, { '--bgone': '0' }], { at: g0, d: at + d * .1 - g0, e: 'linear' });
                A(bub, [bFmt(from), bFmt(geom(tg))], { at, d, e: tk.glide });
                bCapMove(pg, false, { at, d, e: tk.glide });
                A(bub, [{ '--bcard': '1' }, { '--bcard': '0' }], { at: at + d * .1, d: d * .5, e: 'linear' });
                A(bub, [{ '--bt': '0' }, { '--bt': '1' }], { at: at + d * .6, d: d * .4 });
                tr.morph = { card, askId: t.key };
                tr.bubbleAt = at;
            } else {
                A(bub, [{ '--bv': '0' }, { '--bv': '1' }], { at: landAt, d: tk.bub });
                if (tk.motion === 'star') {
                    A(bub, [{ '--bglow': '1' }, { '--bglow': '0' }], { at: landAt, d: tk.after, e: tk.easeFx }, { decor: true, fill: 'forwards', id: 'glow' });
                    A(pg.el, [{ filter: 'brightness(.3)' }, { filter: 'brightness(1)' }], { at: landAt, d: tk.bub * 1.6, e: 'ease-out' }, { fill: 'backwards' });
                }
                tr.bubbleAt = landAt;
            }
        }
        // 一行（标题、差事行、最下面一行）的字什么时候出现：离窗台近的先、远的后
        function textLines() {
            const out = [{ el: head, d: distOf(head) }];
            if (!tabsSlot.hidden && tabsSlot.firstChild) out.push({ el: tabsSlot, d: distOf(tabsSlot) });
            if (!list.hidden) rows.forEach((r) => out.push({ el: r, d: distOf(r.item), row: r }));
            if (!contentSlot.hidden) out.push({ el: contentSlot, d: distOf(contentSlot) });
            out.push({ el: foot, d: distOf(foot) });
            return out;
        }

        // ── 晴窗：开窗 ──
        function openWindow() {
            const tk = tr.tk, ease = bezier(tk.ease);
            const a = shellAt(false), b = shellAt(true);
            const G = tk.grow, line = G * .66, cStart = G * .18, curtain = G * .82;
            const sink = tk.travel * .35, peek = tk.travel * .65;
            const stg = staggerFor(tk, seats.length);
            const vis = new Set(list.hidden ? [] : visibleRows());
            const feet = new Map();
            if (st.jump) rows.forEach((r) => { if (vis.has(r)) feet.set(r, avaFoot(r)); });
            // 1. 星轻轻转四分之一圈
            flashStar(0);
            // 2. 壳：先往旁边铺开（右边往右走，贴边时左边也往左走），紧接着往下垂（往上开时往上长）；圆角跟着高度从 3 变到面板的圆角。
            //    描边从头到尾是同一条；长出去的那条前沿带一道柔光；长完以后一道宽而淡的斜光横穿一次
            A(wrap, [shellKf(a, ['--nkm-il', '--nkm-ir']), shellKf(b, ['--nkm-il', '--nkm-ir'])], { d: line });
            A(wrap, [shellKf(a, ['--nkm-it', '--nkm-ib', '--nkm-rad']), shellKf(b, ['--nkm-it', '--nkm-ib', '--nkm-rad'])], { at: cStart, d: curtain });
            A(wrap, [{ '--nkm-shade': 0 }, { '--nkm-shade': 1 }], { at: cStart + curtain * .3, d: curtain * .7 });
            A(wrap, [{ '--nkm-front-x': 0 }, { '--nkm-front-x': 1, offset: .15 }, { '--nkm-front-x': 1, offset: .7 }, { '--nkm-front-x': 0 }], { d: line }, { decor: true });
            A(wrap, [{ '--nkm-front-b': 0 }, { '--nkm-front-b': 1, offset: .12 }, { '--nkm-front-b': 1, offset: .72 }, { '--nkm-front-b': 0 }], { at: cStart, d: curtain }, { decor: true });
            classFx(panel, 'nk-shell-enter', cStart + curtain * .6);
            const reveal = (y) => cStart + curtain * ease.timeAt((y - SILL_H) / Math.max(1, st.H - SILL_H));
            bubbleOnOpen(reveal, cStart + curtain * .2);
            // 3. 猫一只接一只（从靠星的那只开始）：跳到自己那一行的头像位置
            const catStart = line * .16;
            const arrive = new Map();
            let floor = 0;   // 离窗台远的不早于近的
            seats.forEach((s) => {
                const at = catStart + stg * s.i;
                const mine = rows.filter((r) => r.seat === s.i && !r.viaMore && vis.has(r));
                if (st.jump && s.unit && mine.length) {
                    const r = mine[0];
                    const land = Math.max(at + tk.hop, reveal(distOf(r.ava).far + 6) + tk.fast * .3, floor);
                    hop(s.perch, seatFoot(s.i), feet.get(r), { at: land - tk.hop, d: tk.hop });
                    SA(s, [{ opacity: 1 }, { opacity: 0 }], { at: land - tk.hop, d: 1, e: 'linear' });
                    mine.forEach((rr, k) => {
                        A(rr.perch, [{ opacity: 0 }, { opacity: 1 }], { at: land + k * stg, d: k ? tk.text : 1, e: 'linear' });
                        arrive.set(rr, land + k * stg);
                    });
                    floor = land;
                    return;
                }
                duck(s, false, { at, d: sink });
                mine.forEach((r, k) => {
                    const rise = Math.max(at + sink + k * stg, reveal(distOf(r.ava).far + 6), floor);
                    floor = rise;
                    A(r.perch, [{ transform: `translateY(${CAT + r.gap + 4}px)` }, { transform: 'translateY(0)' }], { at: rise, d: peek });
                    arrive.set(r, rise + peek * .55);
                });
            });
            // 4. 每只猫到位后，那一行的字淡入（只变透明度，不位移）。「+N」里的、看不见的行跟着在各自那一行淡入。标题、最下面一行按离窗台的远近
            let tfloor = 0;
            textLines().forEach((ln) => {
                let t;
                if (ln.row && arrive.has(ln.row)) t = arrive.get(ln.row);
                else t = reveal(Math.min(ln.d.far, ln.d.near + 40));
                t = Math.max(t, tfloor);
                tfloor = t;
                if (ln.row) {
                    const r = ln.row;
                    if (!arrive.has(r)) A(r.perch, [{ opacity: 0 }, { opacity: 1 }], { at: t, d: tk.text, e: 'linear' });
                    r.fade.forEach((el) => A(el, [{ opacity: 0 }, { opacity: 1 }], { at: t, d: tk.text, e: 'linear' }));
                    if (r.card && r.card !== (tr.morph && tr.morph.card)) A(r.card, [{ opacity: 0 }, { opacity: 1 }], { at: t, d: tk.text, e: 'linear' });
                } else {
                    A(ln.el, [{ opacity: 0 }, { opacity: 1 }], { at: t, d: tk.text, e: 'linear' });
                }
            });
        }
        function closeWindow() {
            const tk = tr.tk, ease = bezier(tk.ease);
            const a = shellAt(false), b = shellAt(true);
            const G = tk.shrink, line = G * .66, curtain = G * .82;
            const sink = tk.travel * .35, peek = tk.travel * .65;
            const textOut = tk.text * .8;
            const n = seats.length;
            const loose = n > 1 ? Math.min(LOOSE_MAX, (st.pl + st.w - CORNER - SEAT0 - CAT / 2) / (n - 1)) : SEAT;
            const vis = new Set(list.hidden ? [] : visibleRows());
            const sinkStagger = staggerFor(tk, n) * .75;
            const cStart = textOut * .3;
            // 壳的远端什么时候收过某个距离（收回窗台：远的那一头先收）
            const covered = (y) => cStart + curtain * ease.timeAt((st.H - y) / Math.max(1, st.H - SILL_H));
            // 1. 字先淡出，远的先走
            const lines = textLines();
            const maxFar = Math.max(1, ...lines.map((l) => l.d.far));
            lines.forEach((ln) => {
                const at = (1 - ln.d.near / maxFar) * textOut * .5;
                const t = Math.min(at, Math.max(0, covered(ln.d.far) - textOut));
                const els = ln.row ? ln.row.fade.concat(ln.row.card ? [ln.row.card] : []) : [ln.el];
                els.forEach((el) => A(el, [{ opacity: 1 }, { opacity: 0 }], { at: t, d: textOut, e: 'linear' }));
            });
            const feet = new Map();
            if (st.jump) rows.forEach((r) => { if (vis.has(r)) feet.set(r, avaFoot(r)); });
            // 2. 猫缩回行里（远的先走），在窗台上一只只冒出来，先按松一点的间距
            const order = seats.slice().reverse();
            const start0 = textOut * .3;
            let allUp = 0;
            const land = new Map();
            let sink0 = 0;
            order.forEach((s, k) => {
                const at = start0 + sinkStagger * k;
                const dx = (loose - SEAT) * s.i;
                const mine = rows.filter((r) => r.seat === s.i && !r.viaMore && vis.has(r));
                let l;
                if (st.jump && s.unit && mine.length) {
                    const r = mine[0];
                    const to = { x: seatX(s.i) + dx, y: 0 };
                    const leave = Math.max(0, Math.min(at, covered(distOf(r.ava).far) - tk.fast * .4));
                    hop(r.perch, feet.get(r), to, { at: leave, d: tk.hop });
                    mine.forEach((rr) => A(rr.perch, [{ opacity: 1 }, { opacity: 0 }], { at: leave, d: 1, e: 'linear' }));
                    l = leave + tk.hop;
                    SA(s, [{ opacity: 0 }, { opacity: 1 }], { at: l, d: 1, e: 'linear' });
                    if (s.i === 0) sink0 = leave;
                } else {
                    let sunk = at + sink;
                    let first = at;
                    mine.forEach((r) => {
                        const start = Math.max(0, Math.min(at, covered(distOf(r.ava).near) - sink));
                        first = Math.min(first, start);
                        A(r.perch, [{ transform: 'translateY(0)' }, { transform: `translateY(${CAT + r.gap + 4}px)` }], { at: start, d: sink });
                        sunk = Math.max(start + sink, sunk);
                    });
                    const from = mine.length ? sunk : at;
                    duck(s, true, { at: from, d: peek });
                    l = from + peek;
                    if (s.i === 0) sink0 = first;
                }
                land.set(s.i, l);
                allUp = Math.max(allUp, l);
                rows.filter((r) => r.seat === s.i && (r.viaMore || !vis.has(r))).forEach((r) => A(r.perch, [{ opacity: 1 }, { opacity: 0 }], { d: textOut, e: 'linear' }));
            });
            rows.filter((r) => r.seat < 0).forEach((r) => A(r.perch, [{ opacity: 1 }, { opacity: 0 }], { d: textOut, e: 'linear' }));
            // 3. 壳收回窗台：先往上卷（往上开时往下收），再缩回猫那么长；圆角跟着高度收回 3
            A(wrap, [shellKf(b, ['--nkm-it', '--nkm-ib', '--nkm-rad']), shellKf(a, ['--nkm-it', '--nkm-ib', '--nkm-rad'])], { at: cStart, d: curtain });
            A(wrap, [{ '--nkm-shade': 1 }, { '--nkm-shade': 0 }], { at: cStart, d: curtain * .7 });
            A(wrap, [{ '--nkm-front-b': 0 }, { '--nkm-front-b': .7, offset: .2 }, { '--nkm-front-b': .7, offset: .7 }, { '--nkm-front-b': 0 }], { at: cStart, d: curtain }, { decor: true });
            // 4. 往一起挤一挤（软着陆，不回弹）：和最后几只猫落座重叠着播；壳跟着缩回猫那么长，和挤一挤一起到
            const squeezeAt = Math.max(start0, allUp - peek * .6);
            seats.forEach((s) => {
                const dx = (loose - SEAT) * s.i;
                if (!dx) return;
                SA(s, [{ translate: `calc(-50% + ${dx}px) 0` }, { translate: '-50% 0' }], { at: squeezeAt, d: tk.squeeze });
            });
            const squeezeEnd = squeezeAt + tk.squeeze;
            const lineAt = Math.max(cStart + curtain * .6, squeezeEnd - line);
            A(wrap, [shellKf(b, ['--nkm-il', '--nkm-ir']), shellKf(a, ['--nkm-il', '--nkm-ir'])], { at: lineAt, d: line });
            A(wrap, [{ '--nkm-front-x': 0 }, { '--nkm-front-x': .8, offset: .2 }, { '--nkm-front-x': .8, offset: .7 }, { '--nkm-front-x': 0 }], { at: lineAt, d: line }, { decor: true });
            // 5. 星转回去
            flashStar(squeezeAt + tk.squeeze * .2);
            // 问答卡变回气泡：和问话那只猫一起回到窗台
            bubbleOnClose(covered, sink0, land.has(0) ? land.get(0) : allUp);
        }

        // ── 星辉：点星 ──
        function openStar() {
            const tk = tr.tk, ease = bezier(tk.ease);
            const a = shellAt(false), b = shellAt(true);
            const G = tk.grow;
            const stg = staggerFor(tk, seats.length);
            // 1. 星迸一下星芒
            flashStar(0);
            // 2. 壳从窗台长出去，描边是亮着的金线：从星那里亮起，沿着两侧的边一路亮过去，在对面合上；长完以后慢慢暗回平时的线色（余辉）。
            //    玻璃不做透明度淡入淡出，它是跟着壳的形状露出来的
            A(wrap, [shellKf(a), shellKf(b)], { d: G });
            A(wrap, [{ '--nkm-shade': 0 }, { '--nkm-shade': 1 }], { d: G });
            A(wrap, [{ '--nkm-gold': 0 }, { '--nkm-gold': 1 }], { d: tk.trace });
            const ga = tk.trace + tk.after;
            A(wrap, [{ '--nkm-gold-a': 1 }, { '--nkm-gold-a': 1, offset: tk.trace / ga, easing: tk.easeFx }, { '--nkm-gold-a': 0 }], { d: ga, e: 'linear' }, { decor: true });
            const reveal = (y) => G * ease.timeAt((y - SILL_H) / Math.max(1, st.H - SILL_H));
            bubbleOnOpen(reveal, G * .14);
            // 3. 猫：流光是猫在座位上收成一点星光，沿一条短弧线移到自己那一行，到位后亮成猫
            const vis = new Set(list.hidden ? [] : visibleRows());
            const catStart = G * .08;
            const arrive = new Map();
            let floor = 0;
            seats.forEach((s) => {
                const at = catStart + stg * s.i;
                const mine = rows.filter((r) => r.seat === s.i && !r.viaMore && vis.has(r));
                if (st.flow) {
                    shrinkAway(s.perch, s.tag, at);
                    mine.forEach((r, k) => {
                        const depart = at + tk.blink * .45 + k * stg;
                        const t = Math.max(depart + tk.travel, reveal(distOf(r.ava).far) + 20, floor);
                        floor = t;
                        mote(seatCenter(s.i), avaCenter(r), { at: depart, d: t - depart });
                        lightUp(r.perch, r.ava, t);
                        arrive.set(r, t);
                    });
                } else {
                    blinkOut(s.perch, s.el, at);
                    if (s.tag) A(s.tag, [{ opacity: 1 }, { opacity: 0 }], { at, d: tk.blink });
                    mine.forEach((r) => {
                        const t = Math.max(at + tk.blink * .5, reveal(distOf(r.ava).far), floor);
                        floor = t;
                        lightUp(r.perch, r.ava, t);
                        arrive.set(r, t);
                    });
                }
            });
            // 4. 字从暗处显出来，近的先；标题那一行划过一道流光
            let tfloor = 0;
            textLines().forEach((ln) => {
                let t = ln.row && arrive.has(ln.row) ? arrive.get(ln.row) - tk.text * .3 : reveal(Math.min(ln.d.far, ln.d.near + 40)) + tk.text * .3;
                t = Math.max(t, tfloor);
                tfloor = t;
                const els = ln.row ? ln.row.fade.concat(ln.row.card && ln.row.card !== (tr.morph && tr.morph.card) ? [ln.row.card] : []) : [ln.el];
                if (ln.row && !arrive.has(ln.row)) els.push(ln.row.perch);
                els.forEach((el) => {
                    A(el, [{ opacity: 0 }, { opacity: 1 }], { at: t, d: tk.text * .8, e: 'linear' });
                    A(el, [{ filter: 'brightness(.3)' }, { filter: 'brightness(1)' }], { at: t, d: tk.glow, e: 'ease-out' }, { decor: true });
                });
                if (ln.el === head) classFx(head, 'nk-streak-enter', Math.max(0, t - 160));
            });
        }
        function closeStar() {
            // 收起的壳用气泡那条缓动：--nk-ease 前三成就走完八成五，剩下一截粗条要慢慢磨 300ms 才变细，看着像卡住
            const tk = tr.tk, ease = bezier(tk.glide);
            const a = shellAt(false), b = shellAt(true);
            const S = tk.shrink;
            // 收起比展开短一截（0.45–0.5 秒）：间隔和路上都按七八成算
            const travel = tk.travel * .8;
            const vis = new Set(list.hidden ? [] : visibleRows());
            // 1. 行里的猫：远的先走。流光是收成一点光沿弧线回到座位、在座位上亮起来；闪现是这边闪没、那边亮起。
            //    一只接一只只算列表里看得见的那几行（看不见的行的猫在同一段时间里从远到近在座位上亮起来，不占用间隔）
            const order = seats.slice().reverse();
            const mineOf = (s) => rows.filter((r) => r.seat === s.i && !r.viaMore && vis.has(r));
            const visSeats = order.filter((s) => mineOf(s).length);
            const stg = staggerFor(tk, Math.max(1, visSeats.length)) * .7;
            const span = stg * Math.max(0, visSeats.length - 1);
            const land = new Map();
            const leaveBy = [];   // 每一行的猫什么时候已经离开（壳收过它之前要走掉）
            let sink0 = 0;
            order.forEach((s, k) => {
                const kv = visSeats.indexOf(s);
                const at = kv >= 0 ? stg * kv : span * (k / Math.max(1, order.length - 1));
                const mine = mineOf(s);
                let t = at + tk.blink * .5;
                if (st.flow && mine.length) {
                    mine.forEach((r) => {
                        shrinkAway(r.perch, null, at);
                        const depart = at + tk.blink * .45;
                        t = Math.max(t, depart + travel);
                        mote(avaCenter(r), seatCenter(s.i), { at: depart, d: travel });
                        leaveBy.push({ r, t: at + tk.blink * .7 });
                    });
                } else {
                    mine.forEach((r) => { blinkOut(r.perch, r.ava, at); leaveBy.push({ r, t: at + tk.blink * .7 }); });
                }
                if (s.i === 0) sink0 = at;
                lightUp(s.perch, s.el, t, s.tag);
                land.set(s.i, t);
                rows.filter((r) => r.seat === s.i && (r.viaMore || !vis.has(r))).forEach((r) => A(r.perch, [{ opacity: 1 }, { opacity: 0 }], { d: tk.text * .8 }));
            });
            rows.filter((r) => r.seat < 0).forEach((r) => A(r.perch, [{ opacity: 1 }, { opacity: 0 }], { d: tk.text * .8 }));
            // 2. 壳收回窗台：远的那一头先收；哪一行的猫还没走，壳就等一等
            const H = st.H;
            let s0 = tk.text * .3;
            leaveBy.forEach(({ r, t }) => { s0 = Math.max(s0, t - S * ease.timeAt((H - distOf(r.ava).far) / Math.max(1, H - SILL_H))); });
            tr.dbg = { s0, lands: [...land.values()].map(Math.round) };
            const covered = (y) => s0 + S * ease.timeAt((H - y) / Math.max(1, H - SILL_H));
            A(wrap, [shellKf(b), shellKf(a)], { at: s0, d: S, e: tk.glide });
            A(wrap, [{ '--nkm-shade': 1 }, { '--nkm-shade': 0 }], { at: s0, d: S * .7, e: tk.glide });
            // 金线：收起时一下亮起来，从对面往星那里收回去，回到窗台以后暗回平时的线色
            A(wrap, [{ '--nkm-gold': 1 }, { '--nkm-gold': 0 }], { at: s0, d: S, e: tk.glide });
            A(wrap, [{ '--nkm-gold-a': 0 }, { '--nkm-gold-a': 1, offset: .2 }, { '--nkm-gold-a': 1, offset: .85 }, { '--nkm-gold-a': 0 }], { at: s0 - tk.fast * .5, d: S + tk.fast * .5, e: 'linear' });
            // 3. 字暗下去：远的先走，壳收过它之前走完
            const lines = textLines();
            const maxFar = Math.max(1, ...lines.map((l) => l.d.far));
            lines.forEach((ln) => {
                const t = Math.max(0, Math.min((1 - ln.d.far / maxFar) * stg * seats.length, covered(ln.d.far) - tk.text * .8));
                const els = ln.row ? ln.row.fade.concat(ln.row.card ? [ln.row.card] : []) : [ln.el];
                els.forEach((el) => A(el, [{ opacity: 1, filter: 'brightness(1)' }, { opacity: 0, filter: 'brightness(.3)' }], { at: t, d: tk.text * .8 }));
            });
            // 4. 星闪一下
            flashStar(s0 + S * .55);
            bubbleOnClose(covered, sink0, land.has(0) ? land.get(0) : s0 + S);
        }

        // =================================================================
        // 差事变了（回答、停下、全部停下、外面来的变化）：前后两个样子平滑地接起来，没有哪一样是一帧之内没了或冒出来的
        // - 面板（展开着）：留下来的东西从旧位置平滑地挪到新位置（只动 transform）；没了的那一块（问答卡、一行、子问话）
        //   原样留在原地、不占地方，里面的字淡出、自己的高度用裁切收到零；新来的反过来。壳的远端跟着平滑地变矮 / 变高
        //   （变矮时面板先撑着旧的高度，播完一起放开，那一下画面不变）。字的变化交叉淡变，猫的记号淡出、姿态交叉淡变
        // - 窗台（收起着）：猫挪座位平滑地挪，记号淡出淡入，姿态交叉淡变，窗台条的长短平滑地变；气泡收回、滑过去、进场照它自己的规矩
        // 播的时候再来变化，等这一下播完再接着变；这时点星，这一下赶快播完（--nk-t-fast 以内）再展开 / 收起
        // =================================================================
        let M = null, debugHook = null;
        const ghostEls = new Map();
        const relTo = (el, base) => { const a = el.getBoundingClientRect(), b = base.getBoundingClientRect(); return { x: a.left - b.left, y: a.top - b.top, w: a.width }; };
        function perchLook(p) {
            const c = p && p.querySelector('.nkh-cat'), mk = p && p.querySelector(':scope > .nkh-mark');
            return { pose: c ? c.dataset.pose : null, img: c ? c.querySelector('.nkh-cat__sprite') : null, mark: mk ? mk.outerHTML : '', markEl: mk };
        }
        const PARTS = ['.nkh-title', '.nkh-time', '.nkh-l2', '.nkh-l3', '.nkh-bar'];
        function rowLook(r) {
            const main = r.row.querySelector('.nkh-main');
            const parts = {};
            PARTS.forEach((sel) => {
                const el = main.querySelector(sel);
                // 时间每秒在跳：比的是它挂在哪个开始时刻上，不是此刻的字
                if (el) parts[sel] = { html: sel === '.nkh-time' ? 'start:' + (el.dataset.start || '') : el.outerHTML, clone: el.cloneNode(true), rect: relTo(el, main) };
            });
            return { status: r.row.dataset.status, parts, perch: perchLook(r.perch) };
        }
        function snapshot() {
            const s = { open: st.open, H: st.H, keyed: new Map(), rows: new Map(), seats: new Map() };
            if (st.open) {
                s.scroll = { top: list.scrollTop, bottom: list.scrollHeight - list.clientHeight - list.scrollTop };
                panel.querySelectorAll('[data-mk]').forEach((el) => {
                    if (el.closest('.nkm-ghost, .nkm-hold')) return;
                    const pe = el.parentElement.closest('[data-mk]');
                    const prevs = [];
                    for (let x = el.previousElementSibling; x; x = x.previousElementSibling) if (x.dataset && x.dataset.mk) prevs.push(x.dataset.mk);
                    s.keyed.set(el.dataset.mk, { el, top: el.getBoundingClientRect().top, parent: pe ? pe.dataset.mk : (el.parentElement === list ? 'list' : 'panel'), prevs, open: el.dataset.open });
                });
                rows.forEach((r) => s.rows.set(r.task.id, rowLook(r)));
                // 鼠标正停着的那一行：挪走以后不再被指着，悬停的底和「停下」会一帧没了，这里先把悬停的样子钉住，跟着这一行一起淡
                panel.querySelectorAll('.nkh-row:hover, .nkh-stop:hover, .nkh-stopall:hover').forEach((r) => r.classList.add('is-hover'));
                const se = head.querySelector('.nkh-head__status');
                s.status = { text: se.textContent, clone: se.cloneNode(true), rect: relTo(se, se.parentElement) };
                const sa = foot.querySelector('.nkh-stopall');
                s.stopall = sa ? { el: sa, rect: relTo(sa, foot) } : null;
            } else {
                seats.forEach((x) => s.seats.set(seatKeyOf(x), { el: x.el, tag: x.tag, x: seatX(x.i), look: perchLook(x.perch), tagHTML: x.tag ? x.tag.innerHTML : '' }));
                s.il = parseFloat(wrap.style.getPropertyValue('--nkm-il')) || 0;
                s.ir = parseFloat(wrap.style.getPropertyValue('--nkm-ir')) || 0;
            }
            return s;
        }
        function rebuild() {
            const s = snapshot();
            // 刚点亮的按钮那一下播到哪了：节点挪进会滚动的列表时 Chrome 会把它掐断（moveBefore 也一样），挪完照原样接上
            const lit = st.open ? [...panel.querySelectorAll('.is-just-lit')].map((el) => ({ el, at: animsOf(el, { subtree: true }).filter((a) => a.effect && (a.effect.target === el)).map((a) => ({ a, name: a.animationName, pseudo: a.effect.pseudoElement || null, t: a.currentTime })) })) : [];
            let hold = null;
            if (st.open) {
                // 旧的标题、列表里的行、最下面一行先挪进面板里一层看不见的暂存处（moveBefore：刚点亮的按钮那一下接着播，不重播）
                hold = h('div', 'nkm-hold');
                panel.appendChild(hold);
                // 列表本身不挪（挪一个会滚动的容器，里面正在播的动画会断），只挪里面的行
                [head, ...[...list.children].filter((c) => c.dataset && c.dataset.mk), foot].forEach((n) => moveInto(hold, n));
            }
            if (!st.tasks.length && !st.present) st.bye = true;
            // 外框先按变化前的样子留着（走了的猫、收掉的那一行还在原地淡出），这一下播完再收紧
            const keepK = hostRect ? { rect: hostRect.slice() } : null;
            if (keepK) st.keep.push(keepK);
            build({ smooth: true, keep: hold });
            const tk = tokens();
            const m = M = { anims: [], ghosts: [], cleanup: [], next: null, toggle: false, hold, tk, sill: !s.open && !st.open };
            m.add = (el, kf, d, e, at) => {
                const a = el.animate(kf, { duration: Math.max(1, d), delay: Math.max(0, at || 0), easing: e || 'linear', fill: 'both' });
                a.playbackRate = st.speed;
                m.anims.push(a);
                return a;
            };
            // 点星时：这一下赶快播完，再展开 / 收起
            m.hurry = () => {
                const f = Math.max(16, tk.fast);
                m.anims.forEach((a) => {
                    const c = a.effect.getComputedTiming();
                    const rem = (c.endTime - (c.localTime || 0)) / Math.abs(a.playbackRate || 1);
                    if (rem > f) a.playbackRate = Math.sign(a.playbackRate || 1) * Math.abs(a.playbackRate || 1) * rem / f;
                });
            };
            m.end = (instant) => {
                if (M !== m) return;
                M = null;
                m.anims.forEach((a) => { try { a.cancel(); } catch (_) {} });
                m.ghosts.forEach((g) => g.remove());
                ghostEls.clear();
                if (m.hold) m.hold.remove();
                m.cleanup.forEach((f) => f());
                if (keepK) { const i = st.keep.indexOf(keepK); if (i >= 0) st.keep.splice(i, 1); }
                fitHost();
                const next = m.next, tog = m.toggle;
                if (instant) { if (next) st.tasks = next.slice(); return; }
                if (next) setTasks(next);
                else if (st.bye && !st.tasks.length) { if (st.open && !standalone) go('close', true); else farewell(); return; }
                if (tog) toggle();
                runLater();
            };
            if (s.open && st.open) morphPanel(s, m);
            else if (!s.open && !st.open) morphSill(s, m);
            lit.forEach(({ el, at }) => {
                if (!el.isConnected || !at.length) return;
                if (at.every((x) => x.a.playState !== 'idle') && el.classList.contains('is-just-lit')) return;   // 没被掐断
                if (window.NekoUI) window.NekoUI.flash(el);
                el.getAnimations({ subtree: true }).forEach((a) => {
                    if (!a.effect || a.effect.target !== el) return;
                    const w = at.find((x) => x.name === a.animationName && x.pseudo === (a.effect.pseudoElement || null));
                    if (w && w.t !== null) a.currentTime = w.t;
                });
            });
            if (typeof debugHook === 'function') debugHook(m);   // 自验脚本：这一下刚开始（动画都建好了，还没播）
            if (!m.anims.length) { m.end(); return; }
            Promise.all(m.anims.map((a) => a.finished)).then(() => { if (M === m) m.end(); }).catch(() => {});
        }
        // 一只猫（窗台上的或行首的）换了样子：头顶记号淡出淡入（--nk-t-fast），姿态交叉淡变（新的先来、旧的后走，中间不发虚）
        function swapPerch(was, p, m) {
            const tk = m.tk;
            const cat = p && p.querySelector('.nkh-cat');
            if (cat && was.img && was.pose !== cat.dataset.pose) {
                const g = was.img.cloneNode();
                g.classList.add('nkm-xfade');
                cat.appendChild(g);
                m.ghosts.push(g);
                const now = cat.querySelector('.nkh-cat__sprite');
                m.add(now, [{ opacity: 0 }, { opacity: 1 }], tk.swap * .7, 'ease-out');
                m.add(g, [{ opacity: 1 }, { opacity: 0 }], tk.swap * .7, 'ease-in', tk.swap * .3);
            }
            const nm = p && p.querySelector(':scope > .nkh-mark');
            if (was.mark !== (nm ? nm.outerHTML : '')) {
                if (was.markEl) {
                    const g = was.markEl.cloneNode(true);
                    g.classList.add('nkm-xfade');
                    p.appendChild(g);
                    m.ghosts.push(g);
                    m.add(g, [{ opacity: 1 }, { opacity: 0 }], tk.fast, 'linear');
                }
                if (nm) m.add(nm, [{ opacity: 0 }, { opacity: 1 }], tk.fast, 'linear');
            }
        }
        // 一段字换了：旧的原地留一份淡出，新的淡入（先走一点再来：旧的在前六成里淡出，新的在后六成里淡入）。字本身不位移
        // keep：两边一样的那一截（名字）不跟着淡，旧的那份里把它藏起来、新的只淡后面那一截
        function swapText(oldClone, rect, hostEl, nw, m, keep) {
            const tk = m.tk, T = tk.swap;
            if (oldClone) {
                const g = oldClone;
                g.classList.add('nkm-xfade');
                g.style.position = 'absolute'; g.style.left = rect.x + 'px'; g.style.top = rect.y + 'px'; g.style.width = rect.w + 'px'; g.style.margin = '0';
                if (keep) g.querySelectorAll(keep).forEach((x) => { x.style.visibility = 'hidden'; });
                hostEl.appendChild(g);
                m.ghosts.push(g);
                m.add(g, [{ opacity: 1 }, { opacity: 0 }], T * .6, 'ease-in');
            }
            if (nw) m.add(nw, [{ opacity: 0 }, { opacity: 1 }], T * .6, 'ease-out', T * .4);
        }
        function morphPanel(s, m) {
            const tk = m.tk, F = tk.fold, E = tk.glide, PAD = 8;
            // 0. 列表滚到哪：接着旧的（往上开时按离底下多远）
            if (s.scroll) { list.scrollTop = st.dir === 'up' ? list.scrollHeight - list.clientHeight - s.scroll.bottom : s.scroll.top; moreUp(); }
            const fresh = new Map();
            panel.querySelectorAll('[data-mk]').forEach((el) => { if (!el.closest('.nkm-hold, .nkm-ghost')) fresh.set(el.dataset.mk, el); });
            const topOf = (el) => el.getBoundingClientRect().top;
            // 1. 新的样子：每一样最后落在哪
            const fin = new Map();
            fresh.forEach((el, k) => fin.set(k, topOf(el)));
            // 2. 没了的：旧节点原样挪回原处，不占地方（负的下外边距），自己收掉
            const ghosts = [];
            ghostEls.clear();
            s.keyed.forEach((o, k) => {
                if (fresh.has(k) || k === 'head' || k === 'foot') return;
                if (o.parent !== 'list' && !fresh.has(o.parent)) return;   // 外面那一层也没了：跟着外面一起收
                const box = o.parent === 'list' ? list : fresh.get(o.parent);
                let ref = null;
                for (const pk of o.prevs) { const x = fresh.get(pk) || ghostEls.get(pk); if (x && x.parentElement === box) { ref = x; break; } }
                let before = ref ? ref.nextElementSibling : box.firstElementChild;
                while (before && !(before.dataset && before.dataset.mk) && before.parentElement === list) before = before.nextElementSibling;
                const probe = () => (before ? topOf(before) : box.getBoundingClientRect().bottom);
                const y0 = probe();
                const g = o.el;
                g.classList.add('nkm-ghost');
                moveInto(box, g, before);
                const cs = getComputedStyle(g);
                const mt = parseFloat(cs.marginTop) || 0, mb = parseFloat(cs.marginBottom) || 0;
                const hh = g.offsetHeight;
                const gap = /flex|grid/.test(getComputedStyle(box).display) ? (parseFloat(getComputedStyle(box).rowGap) || 0) : 0;
                g.style.marginBottom = (-(hh + mt + gap)) + 'px';
                const d = probe() - y0;
                if (Math.abs(d) > .3) g.style.marginBottom = (parseFloat(g.style.marginBottom) - d) + 'px';
                ghostEls.set(k, g);
                ghosts.push({ k, el: g, D: hh + mt + mb + gap });
                m.ghosts.push(g);
            });
            ghosts.forEach((g) => fin.set(g.k, topOf(g.el)));
            // 3. 面板的高度：变矮时先撑着旧的高度（壳的远端和远处那几样跟着平滑地移过来），变高时直接按新的排、壳从旧的高度长出去
            const newH = panel.offsetHeight, oldH = s.H;
            const far = st.dir === 'up' ? '--nkm-it' : '--nkm-ib';
            if (newH < oldH - .5) {
                panel.style.minHeight = oldH + 'px';
                st.H = oldH;
                root.style.setProperty('--nkm-h', oldH + 'px');
                m.cleanup.push(() => { panel.style.minHeight = ''; measure(); shellPose(shellAt(st.open)); });
            }
            const mor = new Map();
            fresh.forEach((el, k) => mor.set(k, topOf(el)));
            ghosts.forEach((g) => mor.set(g.k, topOf(g.el)));
            // 4. 每一样从旧位置到新位置（新来的跟着它挂着的那一样走）；套在里面的减掉外面那一层已经挪了的
            const elOf = (k) => fresh.get(k) || ghostEls.get(k);
            const keyAbove = (el) => { const pe = el.parentElement && el.parentElement.closest('[data-mk]'); return pe && !pe.closest('.nkm-hold') ? pe.dataset.mk : null; };
            const T0 = new Map(), T1 = new Map();
            const isNew = (k) => !s.keyed.has(k);
            const all = [...fresh.keys()].concat(ghosts.map((g) => g.k));
            all.forEach((k) => {
                const el = elOf(k);
                let o;
                if (!isNew(k)) o = s.keyed.get(k).top;
                else {
                    let a = el.previousElementSibling;
                    while (a && !(a.dataset && a.dataset.mk)) a = a.previousElementSibling;
                    const ak = a ? a.dataset.mk : keyAbove(el);
                    o = fin.get(k) + (ak && T0.has(ak) ? T0.get(ak) - T1.get(ak) : 0);
                }
                T0.set(k, o - mor.get(k));
                T1.set(k, fin.get(k) - mor.get(k));
            });
            all.forEach((k) => {
                const el = elOf(k), pk = keyAbove(el);
                const r0 = T0.get(k) - (pk && T0.has(pk) ? T0.get(pk) : 0);
                const r1 = T1.get(k) - (pk && T1.has(pk) ? T1.get(pk) : 0);
                if (Math.abs(r0) > .3 || Math.abs(r1) > .3) m.add(el, [{ transform: `translateY(${r0.toFixed(2)}px)` }, { transform: `translateY(${r1.toFixed(2)}px)` }], F, E);
            });
            // 5. 没了的：字先淡出，自己的高度用裁切收到零（下沿和后面那几样一起走）；新来的反过来
            ghosts.forEach((g) => {
                m.add(g.el, [{ clipPath: `inset(-48px -32px ${-PAD}px -32px)` }, { clipPath: `inset(-48px -32px ${g.D + PAD}px -32px)` }], F, E);
                [...g.el.children].forEach((c) => m.add(c, [{ opacity: 1 }, { opacity: 0 }], Math.min(tk.text, F * .35), 'linear'));   // 字赶在下沿收到它之前淡掉
            });
            fresh.forEach((el, k) => {
                if (!isNew(k) || k === 'head' || k === 'foot') return;
                const pk = keyAbove(el);
                if (pk && isNew(pk)) return;   // 外面那一层也是新来的：跟着外面一起长出来
                const cs = getComputedStyle(el);
                const D = el.offsetHeight + (parseFloat(cs.marginTop) || 0) + (parseFloat(cs.marginBottom) || 0);
                m.add(el, [{ clipPath: `inset(-48px -32px ${D + PAD}px -32px)` }, { clipPath: `inset(-48px -32px ${-PAD}px -32px)` }], F, E);
                [...el.children].forEach((c) => m.add(c, [{ opacity: 0 }, { opacity: 1 }], tk.text, 'linear', F * .35));
            });
            // 6. 壳的远端
            if (Math.abs(newH - oldH) > .5) {
                const a0 = newH < oldH ? 0 : newH - oldH, a1 = newH < oldH ? oldH - newH : 0;
                m.add(wrap, [{ [far]: a0 + 'px' }, { [far]: a1 + 'px' }], F, E);
            }
            // 7. 留下来的行里换了的字、猫的记号和姿态；标题那句数；子问话展开的那一只箭头转过去；「全部停下」
            rows.forEach((r) => {
                const was = s.rows.get(r.task.id);
                if (!was) return;
                const main = r.row.querySelector('.nkh-main');
                PARTS.forEach((sel) => {
                    const nw = main.querySelector(sel), od = was.parts[sel];
                    const nowHtml = nw ? (sel === '.nkh-time' ? 'start:' + (nw.dataset.start || '') : nw.outerHTML) : null;
                    if (nw && od && od.html === nowHtml) return;   // 字没变（只是状态变了）就不淡：一淡就是一下发虚
                    if (!nw && !od) return;
                    // 第二行：名字一样时只换后面那一截
                    if (sel === '.nkh-l2' && nw && od) {
                        const w0 = od.clone.querySelector('.nkh-who'), w1 = nw.querySelector('.nkh-who'), r1 = nw.querySelector('.nkh-l2__rest');
                        if (w0 && w1 && r1 && w0.textContent === w1.textContent && od.clone.querySelectorAll('.nk-chip').length === 0 && !nw.querySelector('.nk-chip')) { swapText(od.clone, od.rect, main, r1, m, '.nkh-who'); return; }
                    }
                    swapText(od ? od.clone : null, od ? od.rect : null, main, nw, m);
                });
                swapPerch(was.perch, r.perch, m);
            });
            const se = head.querySelector('.nkh-head__status');
            if (s.status.text !== se.textContent) swapText(s.status.clone, s.status.rect, se.parentElement, se, m);
            fresh.forEach((el, k) => {
                if (!k.startsWith('sub:') || isNew(k) || s.keyed.get(k).open === el.dataset.open) return;
                const ic = el.querySelector(':scope > .nk-icon');
                if (ic) m.add(ic, el.dataset.open === 'true' ? [{ rotate: '0deg' }, { rotate: '90deg' }] : [{ rotate: '90deg' }, { rotate: '0deg' }], tk.base, E);
            });
            const sa = foot.querySelector('.nkh-stopall');
            if (s.stopall && !sa) {
                const g = s.stopall.el;
                g.classList.add('nkm-ghost');
                g.style.position = 'absolute'; g.style.left = s.stopall.rect.x + 'px'; g.style.top = s.stopall.rect.y + 'px'; g.style.margin = '0';
                moveInto(foot, g);
                m.ghosts.push(g);
                m.add(g, [{ opacity: 1 }, { opacity: 0 }], tk.text, 'linear');
            } else if (!s.stopall && sa) m.add(sa, [{ opacity: 0 }, { opacity: 1 }], tk.text, 'linear');
        }
        function morphSill(s, m) {
            const tk = m.tk, F = tk.fold, E = tk.glide;
            const seen = new Set();
            seats.forEach((x) => {
                const k = seatKeyOf(x), o = s.seats.get(k);
                const targets = [x.el].concat(x.tag ? [x.tag] : []);
                if (!o) {
                    // 新来的猫：从窗台后面探出来
                    targets.forEach((el) => m.add(el, [{ opacity: 0, transform: `translateY(${CAT / 3}px)` }, { opacity: 1, transform: 'none' }], tk.swap, E));
                    return;
                }
                seen.add(k);
                const dx = o.x - seatX(x.i);
                if (Math.abs(dx) > .5) targets.forEach((el) => m.add(el, [{ transform: `translateX(${dx}px)` }, { transform: 'none' }], F, E));
                swapPerch(o.look, x.perch, m);
                const th = x.tag ? x.tag.innerHTML : '';
                if (th !== o.tagHTML) {
                    if (o.tag) {
                        o.tag.classList.add('nkm-ghost');
                        sill.appendChild(o.tag);
                        m.ghosts.push(o.tag);
                        m.add(o.tag, [{ opacity: 1 }, { opacity: 0 }], tk.fast, 'linear');
                    }
                    if (x.tag) m.add(x.tag, [{ opacity: 0 }, { opacity: 1 }], tk.fast, 'linear');
                }
            });
            // 走了的猫：原地缩回窗台后面
            s.seats.forEach((o, k) => {
                if (seen.has(k)) return;
                [o.el, o.tag].forEach((el) => {
                    if (!el) return;
                    el.classList.add('nkm-ghost');
                    sill.appendChild(el);
                    m.ghosts.push(el);
                    m.add(el, [{ opacity: 1, transform: 'none' }, { opacity: 0, transform: `translateY(${CAT / 3}px)` }], tk.swap, E);
                });
            });
            // 窗台条的长短
            const il = parseFloat(wrap.style.getPropertyValue('--nkm-il')) || 0, ir = parseFloat(wrap.style.getPropertyValue('--nkm-ir')) || 0;
            if (Math.abs(il - s.il) > .3 || Math.abs(ir - s.ir) > .3) m.add(wrap, [{ '--nkm-il': px(s.il), '--nkm-ir': px(s.ir) }, { '--nkm-il': px(il), '--nkm-ir': px(ir) }], F, E);
        }
        // 最后一件差事也没了：窗台条收回星那里，星淡掉，然后整个不出现
        let byeAnims = [];
        function asChosen() {
            st.peek = false;
            if (standalone || st.open === st.wantOpen) return;
            st.open = st.wantOpen;
            root.dataset.state = st.open ? 'open' : 'closed';
        }
        function farewell() {
            const tk = tokens();
            const done = () => {
                st.bye = false;
                byeAnims.forEach((a) => a.cancel()); byeAnims = [];
                if (st.tasks.length || st.present) { build(); return; }   // 播的时候又来了差事：照常露出来
                root.hidden = true;
                // 退场时是自动收起的：下一批差事来时按用户自己选的开合出现
                asChosen();
                presence();
            };
            if (noMotion() || host.style.display === 'none') { done(); return; }
            const a = wrap.animate([{ '--nkm-ir': px(parseFloat(wrap.style.getPropertyValue('--nkm-ir')) || 0) }, { '--nkm-ir': px(st.pl + st.w - 2) }], { duration: tk.bub, easing: tk.ease, fill: 'forwards' });
            const b = star.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'scale(.6)' }], { duration: tk.bub, easing: tk.ease, fill: 'forwards', delay: tk.bub * .4 });
            byeAnims = [a, b];
            b.finished.then(done).catch(() => {});
        }
        // 第一次露出来（之前没有差事）：反过来播退场——星亮起来，窗台条从星那里伸出去，猫从窗台后面探出来；
        // 面板开着时外壳照样库「面板出现」那一下（nk-shell-enter）
        function appear() {
            if (noMotion() || host.style.display === 'none' || standalone) return;
            const tk = tokens();
            if (st.open) {
                panel.classList.remove('nk-shell-enter');
                void panel.offsetWidth;
                panel.classList.add('nk-shell-enter');
                const anims = [];
                anims.push(host.animate([{ opacity: 0 }, { opacity: 1 }], { duration: tk.base, easing: 'linear' }));
                Promise.all(anims.map((x) => x.finished)).catch(() => {});
                setTimeout(() => panel.classList.remove('nk-shell-enter'), Math.max(tk.slow, 1400));
                return;
            }
            const ir = parseFloat(wrap.style.getPropertyValue('--nkm-ir')) || 0;
            byeAnims.push(wrap.animate([{ '--nkm-ir': px(st.pl + st.w - 2) }, { '--nkm-ir': px(ir) }], { duration: tk.bub, easing: tk.ease, fill: 'backwards', delay: tk.bub * .3 }));
            byeAnims.push(star.animate([{ opacity: 0, transform: 'scale(.6)' }, { opacity: 1, transform: 'none' }], { duration: tk.bub, easing: tk.ease, fill: 'backwards' }));
            seats.forEach((x, i) => {
                [x.el].concat(x.tag ? [x.tag] : []).forEach((el) => byeAnims.push(el.animate([{ opacity: 0, transform: `translateY(${CAT / 3}px)` }, { opacity: 1, transform: 'none' }], { duration: tk.swap, easing: tk.glide, fill: 'backwards', delay: tk.bub * .6 + i * staggerFor(tk, seats.length) })));
            });
            const mine = byeAnims.slice();
            const settled = () => { if (st.arriving && !destroyed) { st.arriving = false; syncBubble(); } };
            Promise.all(mine.map((x) => x.finished)).then(() => { mine.forEach((x) => x.cancel()); byeAnims = byeAnims.filter((x) => mine.indexOf(x) < 0); }).then(settled, settled);
        }
        // root.hidden 变了：告诉调用方（外框跟着露出来 / 藏起来）
        function presence() {
            const shown = !root.hidden;
            if (shown === !st.gone) return;
            st.gone = !shown;
            if (typeof options.onPresence === 'function') options.onPresence(shown);
            if (shown) appear();
        }

        // ── 拖动、点击、改宽度 ──
        let drag = null, suppressClick = false;
        function dragHandleOf(t) {
            if (standalone) return null;
            if (t.closest('.nkm-grip')) return null;
            if (t.closest('.nkm-bub')) return null;
            if (t.closest('button') && !t.closest('.nkm-star')) return null;
            if (t.closest('.nkm-star, .nkm-seat')) return t.closest('.nkm-star, .nkm-seat');
            if (!st.open && !tr && t === panel) return panel;   // 收起时的窗台条
            if (st.open && t.closest('.nkh-head')) return t.closest('.nkh-head');
            return null;
        }
        function dragState(on) {
            if (typeof options.onDragState === 'function') options.onDragState(!!on);
        }
        function endDrag(commitIt) {
            if (!drag) return;
            const moved = drag.moved;
            if (moved) {
                suppressClick = true; setTimeout(() => { suppressClick = false; }, 0);
                if (commitIt) { save(); syncBubble(); }
                dragState(false);
            }
            root.classList.remove('is-dragging');
            try { if (drag.captured) root.releasePointerCapture(drag.id); } catch (_) {}
            drag = null;
            fitHost();
        }
        root.addEventListener('pointerdown', (e) => {
            if (e.button !== 0) return;
            const handle = dragHandleOf(e.target);
            if (!handle) return;
            if (window.NekoTooltip && typeof window.NekoTooltip.hide === 'function') window.NekoTooltip.hide();
            drag = { id: e.pointerId, sx: e.clientX, sy: e.clientY, x0: st.x, y0: st.y, moved: false, handle, captured: false };
        });
        on(window, 'pointermove', (e) => {
            if (!drag || e.pointerId !== drag.id) return;
            const dx = e.clientX - drag.sx, dy = e.clientY - drag.sy;
            if (!drag.moved && Math.hypot(dx, dy) > 4) {
                drag.moved = true;
                root.classList.add('is-dragging');
                try { root.setPointerCapture(e.pointerId); drag.captured = true; } catch (_) {}
                dragState(true);
            }
            if (!drag.moved) return;
            const p = clampPlace(drag.x0 + dx, drag.y0 + dy);
            st.x = p.x; st.y = p.y;
            if (!tr) {
                st.pl = panelLeftFor(st.x); wrap.style.left = st.pl + 'px';
                wrap.style.setProperty('--nkm-star-x', (-st.pl) + 'px');
                shellPose(shellAt(st.open));
            }
            fitHost();
        });
        on(window, 'pointerup', (e) => { if (drag && e.pointerId === drag.id) endDrag(true); });
        on(window, 'pointercancel', (e) => { if (drag && e.pointerId === drag.id) endDrag(true); });
        on(window, 'blur', () => endDrag(true));
        star.addEventListener('click', (e) => { e.stopPropagation(); if (suppressClick) return; toggle(); });
        // 点一下猫：气泡固定在这只猫上；再点这只猫、点别处或按 Esc 松开；点另一只猫，固定挪到那只
        sill.addEventListener('click', (e) => {
            if (suppressClick || st.open || tr) return;
            const el = e.target.closest('.nkm-seat');
            if (!el) return;
            const s = seats[Number(el.dataset.seat)];
            if (!s) return;
            const k = seatKeyOf(s);
            clearTimeout(st.enterTimer); st.enterTimer = 0;
            st.inZone = true;
            if (st.pinnedKey === k) { st.pinnedKey = null; st.hoverKey = k; }
            else st.pinnedKey = k;
            syncBubble();
        });
        // 键盘：焦点在猫上按回车或空格，和点一下一样（固定 / 松开它的气泡）
        sill.addEventListener('keydown', (e) => {
            if (e.key !== 'Enter' && e.key !== ' ') return;
            const el = e.target.closest && e.target.closest('.nkm-seat');
            if (!el) return;
            e.preventDefault();
            el.click();
        });
        // 正在拖边改宽度时，收掉它的那个函数：松手、取消、指针被收走、窗口失焦（在别的窗口里松的手）都走这一个，
        // 「正在拖」一定撤掉（桌面壳靠它决定整个窗口吃不吃鼠标）
        let resizeEnd = null;
        function grip(el, side) {
            el.addEventListener('pointerdown', (e) => {
                if (e.button !== 0 || !st.open || tr) return;
                e.stopPropagation();
                if (resizeEnd) resizeEnd();
                try { el.setPointerCapture(e.pointerId); } catch (_) {}
                const sx = e.clientX, w0 = st.w, x0 = st.x;
                dragState(true);
                const move = (ev) => {
                    const dx = ev.clientX - sx;
                    const w = clamp(Math.round(side === 'r' ? w0 + dx : w0 - dx), W_MIN, W_MAX);
                    if (w === st.w) return;
                    st.w = w;
                    if (side === 'l') st.x = x0 - (w - w0);
                    build();
                };
                const end = () => {
                    if (resizeEnd !== end) return;
                    resizeEnd = null;
                    el.removeEventListener('pointermove', move);
                    el.removeEventListener('pointerup', end);
                    el.removeEventListener('pointercancel', end);
                    el.removeEventListener('lostpointercapture', end);
                    window.removeEventListener('blur', end);
                    try { el.releasePointerCapture(e.pointerId); } catch (_) {}
                    dragState(false);
                    save();
                };
                resizeEnd = end;
                el.addEventListener('pointermove', move);
                el.addEventListener('pointerup', end);
                el.addEventListener('pointercancel', end);
                el.addEventListener('lostpointercapture', end);
                window.addEventListener('blur', end);
            });
            el.addEventListener('dblclick', () => { if (!st.open) return; st.w = W_DEF; build(); save(); });
        }
        grip(gripL, 'l'); grip(gripR, 'r');
        on(window, 'resize', () => { if (!tr && !root.hidden) { layout(); syncBubble(); } });
        // 面板排好以后自己又变了高（插件页的内容晚到、展开手下小猫的问话、输入框多了几行）：
        // 量过的高度（st.H）要跟上，壳按新高度摆好，外框也跟着收放——桌面壳只认外框那个盒子。过渡中途不管，播完 commit 会重排
        if (typeof ResizeObserver === 'function') {
            const ro = new ResizeObserver(() => {
                if (destroyed || tr || M || !built || root.hidden) return;
                const hNow = panel.offsetHeight;
                if (!hNow || Math.abs(hNow - st.H) < 1) return;
                st.H = hNow;
                root.style.setProperty('--nkm-h', st.H + 'px');
                shellPose(shellAt(st.open));
                fitHost();
            });
            ro.observe(panel);
            offs.push(() => ro.disconnect());
        }

        // ── 对外 ──
        // opts.instant：直接换；平时差事变了都平滑地接起来
        function setTasks(next, opts) {
            setTasksNow(next, opts);
            runLater();
        }
        // 开合的过渡、差事变化的那一下、等回答结果时先不做、等它们完了再补的两件事：
        // 整块按新的语言重画（relayout(true)）；收起着的时候某只猫说一句（刚办完）
        function later(k, v) { if (!st.later) st.later = {}; st.later[k] = v; }
        function runLater() {
            if (!st.later || destroyed || tr || M || st.held || st.pending) return;
            const l = st.later; st.later = null;
            if (l.relayout !== undefined) relayoutNow(l.relayout);
            if (l.say && !st.open) say(l.say[0], l.say[1]);
        }
        function relayoutNow(full) {
            if (!built) return;
            if (full) askNodes.forEach((n, k) => { if (!n.closest('.nkm-bub') && !(pend && pend.key === k)) askNodes.delete(k); });
            build();
        }
        function setTasksNow(next, opts) {
            if (destroyed) return;
            const instant = !!(opts && opts.instant);
            if (pend && !pend.released && !instant) { st.held = next; return; }
            // 正在问话的输入框里用输入法打字（还没上屏）：这时挪动它会打断输入法，等这一段字上屏再换
            if (composing && !instant) { st.held = next; return; }
            if (tr) { st.pending = next; return; }
            if (M && !instant) { M.next = next; return; }
            st.tasks = next.slice();
            const notes = !standalone && !st.present && onlyNotes(st.tasks);
            // 出来说一句的时候来了差事：照用户选的样子接下去（选的是展开就展开；同样不存、不改它）
            if (st.peek && st.tasks.length && !notes) {
                st.peek = false;
                if (st.wantOpen && !st.open && !st.bye && !root.hidden) { build(); go('open', true); return; }
            }
            if (notes && (root.hidden || !built || (st.bye && !st.open))) { st.peek = true; st.open = false; root.dataset.state = 'closed'; }
            if (st.tasks.length && st.bye) {
                // 正在退场时又来了差事：退场的那一下收掉，照常露出来。退场前的自动收起不算用户的选择：
                // 用户选的是展开，就再展开回去（同样不存、不改它）
                byeAnims.forEach((a) => a.cancel()); byeAnims = [];
                st.bye = false;
                build();
                if (!standalone && st.wantOpen && !st.open && !tr && !st.peek) go('open', true);
                return;
            }
            if (instant || !built || noMotion() || root.hidden || host.style.display === 'none') {
                st.bye = false;
                build();
                if (root.hidden && st.peek) asChosen();
                return;
            }
            rebuild();
        }
        function say(taskId, text) {
            // 正在开合时按它要去的样子算：收起到一半的，播完就是收起着
            if ((tr ? tr.target === 'open' : st.open) || root.hidden) return;
            if (tr || M || st.held || st.pending) { later('say', [taskId, text]); return; }
            const s = seats.find((x) => x.unit && x.unit.tasks.some((t) => t.id === taskId));
            if (!s) return;
            st.say = { key: seatKeyOf(s), text };
            syncBubble();
            clearTimeout(st.sayTimer);
            st.sayTimer = setTimeout(() => { st.say = null; syncBubble(); }, 4000);
        }
        function tick() {
            root.querySelectorAll('.nkh-time[data-start]').forEach((el) => {
                const v = fmtElapsed(el.dataset.start);
                if (el.textContent !== v) el.textContent = v;
            });
        }
        function setOpen(want, instant) {
            if (standalone) return;
            st.wantOpen = want;
            st.peek = false;
            if (want === st.open && !tr) return;
            if (instant || root.hidden || host.style.display === 'none' || noMotion()) {
                if (tr) commit(tr.target === 'open' ? 'open' : 'closed');
                if (M) M.end(true);
                if (st.open === want) return;
                st.open = want;
                root.dataset.state = want ? 'open' : 'closed';
                if (want) { measure(); if (decideDir()) buildPanel(); bHideNow(); }
                layout();
                if (want) scrollHome(); else syncBubble(true);
                if (typeof options.onToggle === 'function') options.onToggle(want);
                return;
            }
            if (tr) { if ((tr.target === 'open') !== want) reverse(); return; }
            go(want ? 'open' : 'close');
        }
        return {
            root, slots: { tabs: tabsSlot, content: contentSlot }, list,
            setTasks, toggle, say, tick,
            open(instant) { setOpen(true, instant); },
            close(instant) { setOpen(false, instant); },
            isOpen: () => (tr ? tr.target === 'open' : st.open),
            isMoving: () => !!tr,
            isShown: () => !root.hidden,
            isHeld: () => (st.open ? st.overPanel : st.inZone || !!st.leaveTimer),
            isSaying: (id, text) => !tr && (st.open
                ? !st.contentMode && rows.some((r) => r.task.id === id && r.task.title === text)   // 列表先不换（等回答结果、输入法正在打字）时，新的一行还没画出来
                : B.shown && B.key === 't:' + id),
            isReduced: () => noMotion(),
            answerStart, answerEnd,
            setPresence(v) {
                v = !!v;
                if (st.present === v) return;
                st.present = v;
                if (!st.tasks.length) { if (v) { st.bye = false; build(); } else if (!root.hidden) { if (st.open && !standalone && built && !noMotion() && host.style.display !== 'none') { st.bye = true; go('close', true); } else { st.bye = true; farewell(); } } }
            },
            setContentMode(v) {
                v = !!v;
                if (st.contentMode === v) return;
                st.contentMode = v;
                if (built) build();
            },
            setForceReduce(v) { st.forceReduce = !!v; },
            // 慢放（给自验脚本逐帧看，和体验页的同名开关一样）；页面上的过渡要一起放慢得另外把 document.getAnimations() 也调了
            setSpeed(r) {
                st.speed = r > 0 ? r : 1;
                const re = (a) => { a.playbackRate = Math.sign(a.playbackRate || 1) * st.speed; };
                if (tr) tr.all.forEach(re);
                B.anims.forEach(re);
            },
            // full：连问话那一块也重画（换了语言）；气泡正拿着的、正在等回答结果的那一块不动
            relayout(full) {
                if (!built) return;
                if (tr) { later('relayout', !!full || !!(st.later && st.later.relayout)); return; }
                relayoutNow(full);
            },
            resetPlace() {
                if (tr) return;
                st.w = W_DEF; st.x = undefined; st.y = undefined;
                try { if (options.storage && options.storage.clear) options.storage.clear(); } catch (_) {}
                build();
            },
            place(x, y, w) {   // 给自验脚本用：把星放到窗口里的某一点
                if (w) st.w = w;
                st.x = x; st.y = y;
                build();
            },
            tokens,
            isMorphing: () => !!M,
            setDebugHook(fn) { debugHook = fn; },
            isAnswering: () => !!pend,
            // 给自验脚本用：这一次过渡里核心动作和余辉各自什么时候播完（毫秒）
            debugTimes() {
                if (!tr) return null;
                const end = (l) => Math.max(0, ...l.map((a) => a.effect.getComputedTiming().endTime).filter(Number.isFinite));
                return { dbg: tr.dbg, core: end(tr.core), all: end(tr.all), bubbleAt: tr.bubbleAt === undefined ? null : tr.bubbleAt, morph: !!tr.morph, dir: st.dir, grow: tr.tk.grow, trace: tr.tk.trace, shrink: tr.tk.shrink };
            },
            debugBubble() {
                const v = bRead();
                return { shown: B.shown && bub.dataset.shown === 'true', key: B.key, ckey: B.ckey, place: bub.dataset.place, v,
                    pages: B.pages.map((p) => ({ ckey: p.ckey, pv: parseFloat(getComputedStyle(p.el).getPropertyValue('--pv')) || 0, ask: p.askId })) };
            },
            debugSeats() { return seats.map((s) => ({ i: s.i, key: seatKeyOf(s), x: seatX(s.i), ask: !!askOf(s) })); },
            debugRows() { return rows.map((r) => ({ id: r.task.id, seat: r.seat })); },
            debugPlace() { return { x: st.x, y: st.y, w: st.w, dir: st.dir, pl: st.pl, H: st.H, host: hostRect && hostRect.slice() }; },
            settleNow() {
                if (pend) { pend.lit = true; pend.ok = true; settlePend(pend); }
                if (M) { const had = !!M.next; M.end(true); if (had) build(); }
                if (tr) commit(tr.target === 'open' ? 'open' : 'closed');
            },
            destroy() {
                if (resizeEnd) resizeEnd();
                if (pageSizes) pageSizes.disconnect();
                destroyed = true;
                if (drag && drag.moved) dragState(false);
                drag = null;
                offs.forEach((f) => f());
                clearTimeout(st.sayTimer); clearTimeout(st.enterTimer); clearTimeout(st.leaveTimer);
                if (pend) clearTimeout(pend.cap);
                root.remove();
            }
        };
    }

    window.NekoHudView = { create, drawCat, poseFor, fmtElapsed };
})();
