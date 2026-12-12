(function () {
    'use strict';

    // ── 星光的手感 ───────────────────────────────────────────────────
    // 一颗星怎么画的数都在这里。要「芒短一点」「夜里再亮一点」只改这一组。
    // 夜间星点的芯子往白里掺多少：0 是星团原色（像一颗有颜色的珠子），1 是纯白。
    const STAR_CORE_WHITEN = 0.38;
    // 夜间星点外面那圈微光的半径，是星点半径的几倍。调大就回到一大团柔光的老样子。
    const STAR_BLOOM_RADIUS = 2.1;
    // 微光最里面有多亮（一星的透明度），以及每多一星再亮多少。
    const STAR_BLOOM_ALPHA = 0.14;
    const STAR_BLOOM_ALPHA_STEP = 0.06;
    // 细芒的长度，是星点半径的几倍。日间不发光，芒收短一些。
    const SPIKE_LENGTH_NIGHT = 4.2;
    const SPIKE_LENGTH_DAY = 3.2;
    // 细芒靠星心那一头的透明度；往外淡到 0。
    const SPIKE_ALPHA_NIGHT = 0.85;
    const SPIKE_ALPHA_DAY = 0.6;
    // 二星在夜间带的短芒：长度是长芒的几成，亮度再打几折。
    const SPIKE_SHORT_LENGTH = 0.5;
    const SPIKE_SHORT_ALPHA = 0.7;
    // 牢记的三星，芒比普通三星长多少。
    const SPIKE_PINNED_LENGTH = 1.15;
    // 每颗星的芒按它的编号在这个范围里取一个倍数，同一颗星每次一样。两个数拉开，星图就更参差。
    const SPIKE_VARIATION_MIN = 0.85;
    const SPIKE_VARIATION_MAX = 1.25;
    // 竖着的两道芒比横着的长多少。
    const SPIKE_VERTICAL_STRETCH = 1.18;
    // 牢记的星画成四芒星：尖到星心的距离是星点半径的几倍。
    const STAR4_RADIUS = 2.3;
    // 夜间四芒星外面的微光：半径是四芒星的几倍、最里面有多亮。
    const STAR4_BLOOM_RADIUS = 1.25;
    const STAR4_BLOOM_ALPHA = 0.26;
    // 最近几天记下的算「新」，右上角带一颗伴星。
    const RECENT_DAYS = 7;
    // 伴星：尖到心的距离（像素）、离主星边缘多远（像素）、夜间往白里掺多少、透明度。
    const COMPANION_RADIUS = 3.2;
    const COMPANION_GAP = 5;
    const COMPANION_WHITEN = 0.5;
    const COMPANION_ALPHA = 0.9;

    // ── 镜头 ─────────────────────────────────────────────────────────
    // 刚打开、点了「重置视角」是全景（1 倍，所有的星都在画布里）。选了一颗星，镜头对到它所在的星团：
    // 星团的外框放到画布中间，长的那一边占画布短边的这么多。调大星团就更满，调小四周留得更空。
    const FOCUS_FILL = 0.6;
    // 最多拉近到几倍：两三颗挤在一起的小星团到这里为止，不放大成画布上孤零零的几颗。
    const FOCUS_SCALE_MAX = 2.6;
    // 镜头对过去以后，选中的那颗星离画布四边至少这么远（像素）。星团比画布还大的时候才用得上。
    const FOCUS_EDGE = 48;
    const FOCUS_DURATION_MS = 320;

    // ── 当前星团亮着（mount 传了 spotlight: true 才有） ─────────────────
    // 镜头对到一个星团以后，它照常画，别的星团的星和连线退到几成；全景时都照常画。星团的名字不跟着退。
    const SPOTLIGHT_DIM = 0.5;
    // 换星团时亮暗每一帧走完剩下路程的几分之一：调大换得快，1 就是一下子换。
    const SPOTLIGHT_EASE = 0.22;
    // 当前星团的名字比别的大一档（像素）。
    const SPOTLIGHT_NAME_SIZE = 15;
    const CLUSTER_NAME_SIZE = 13;

    // 画布四周留白：星点、星团名字和四边的渐隐都落在这一圈里。
    const STAGE_PAD_X = 56;
    const STAGE_PAD_Y = 46;
    // 画布四边渐隐的那一圈有多宽（和样式表里 .starmap-canvas 的遮罩是一对）：星团的名字不落进去。
    const EDGE_FADE_X = 30;
    const EDGE_FADE_Y = 24;
    // 画布最小按这么大算（样式表里 .starmap-stage 的最小宽高和它是一对）。
    const STAGE_MIN_WIDTH = 240;
    const STAGE_MIN_HEIGHT = 160;

    const SVG_NS = 'http://www.w3.org/2000/svg';
    // 四芒星：和样式库 --nk-star-mask 同一条路径（24 网格，星心在 12,12）。
    const STAR4_PATH = [
        [12, 0],
        [12.7, 6.9, 17.1, 11.3, 24, 12],
        [17.1, 12.7, 12.7, 17.1, 12, 24],
        [11.3, 17.1, 6.9, 12.7, 0, 12],
        [6.9, 11.3, 11.3, 6.9, 12, 0],
    ];
    // 冷启动时的猫形星座：十五颗星的位置（320×246 的格子），前十二颗连成轮廓。
    const COLDSTART_SPOTS = [
        [62, 22], [112, 78], [160, 68], [208, 78], [258, 22], [276, 108], [262, 162], [214, 208],
        [160, 224], [106, 208], [58, 162], [44, 108], [122, 136], [198, 136], [160, 168],
    ];
    const COLDSTART_OUTLINE = 12;
    const COLDSTART_STAR_SIZES = [24, 14, 16, 14, 24, 18];

    const PALETTE_LIGHT = [
        '#277fae', '#665fbc', '#278678', '#ac723d',
        '#ab5888', '#327f90', '#8559ae', '#937322',
        '#4275b9', '#507d45', '#9463a6', '#b35f6c',
    ];

    const PALETTE_DARK = [
        '#83d4fb', '#afa9f3', '#76d4b7', '#edb782',
        '#e7a0cb', '#79c9d6', '#cbabed', '#dbc577',
        '#98bcf4', '#a4ce91', '#d3ade4', '#eaa7ae',
    ];

    function isDarkTheme() {
        return document.documentElement.getAttribute('data-theme') === 'dark';
    }

    // 一个星团在星图上是什么颜色；不属于任何星团的星（编号是负数）是灰的。
    function colorForCluster(cid, dark) {
        if (cid < 0) return dark ? '#64748b' : '#94a3b8';
        const pal = dark ? PALETTE_DARK : PALETTE_LIGHT;
        return pal[cid % pal.length] || (dark ? '#83d4fb' : '#277fae');
    }

    function hexToRgba(hex, alpha) {
        const clean = hex.replace('#', '');
        const num = parseInt(clean, 16);
        const r = (num >> 16) & 255;
        const g = (num >> 8) & 255;
        const b = num & 255;
        return 'rgba(' + r + ',' + g + ',' + b + ',' + alpha + ')';
    }

    // 往白里掺：amount 是 0 到 1。
    function whiten(hex, amount) {
        const num = parseInt(hex.replace('#', ''), 16);
        return '#' + [(num >> 16) & 255, (num >> 8) & 255, num & 255].map(function (channel) {
            return Math.round(channel + (255 - channel) * amount).toString(16).padStart(2, '0');
        }).join('');
    }

    // 按星的编号算一个 0 到 1 的数：同一颗星每次一样，不同的星不一样。
    function seedOf(uid) {
        const text = String(uid);
        let hash = 2166136261;
        for (let i = 0; i < text.length; i += 1) {
            hash ^= text.charCodeAt(i);
            hash = Math.imul(hash, 16777619);
        }
        return ((hash >>> 0) % 1000) / 1000;
    }

    // 后端给的坐标只占中间一小块，按实际分布撑满画布。
    function normalizer(values) {
        const lo = Math.min(...values);
        const hi = Math.max(...values);
        const mid = (lo + hi) / 2;
        const half = Math.max(0.15, (hi - lo) / 2);
        return function (value) { return (value - mid) / half; };
    }

    // 同一团的连线：两端跟着星点亮，越往中间越淡。
    function linkGradient(ctx, from, to, fromColor, toColor, alpha) {
        const stroke = ctx.createLinearGradient(from[0], from[1], to[0], to[1]);
        stroke.addColorStop(0, hexToRgba(fromColor, alpha));
        stroke.addColorStop(0.5, hexToRgba(fromColor, alpha * 0.35));
        stroke.addColorStop(1, hexToRgba(toColor, alpha));
        return stroke;
    }

    function strokeLink(ctx, from, to, color, width) {
        const dx = to[0] - from[0];
        const dy = to[1] - from[1];
        const length = Math.max(1, Math.hypot(dx, dy));
        const direction = dx < 0 || (dx === 0 && dy < 0) ? -1 : 1;
        const bend = direction * Math.min(10, length * 0.12);
        ctx.beginPath();
        ctx.moveTo(from[0], from[1]);
        ctx.quadraticCurveTo(
            (from[0] + to[0]) / 2 - dy / length * bend,
            (from[1] + to[1]) / 2 + dx / length * bend,
            to[0], to[1]
        );
        ctx.strokeStyle = color;
        ctx.lineWidth = width;
        ctx.stroke();
    }

    // ── 一颗星怎么画 ─────────────────────────────────────────────────
    // star: { x, y, r, col, alpha, strength, dark, seed }

    // 星点。夜间芯子偏白（是光源，不是一颗有颜色的珠子），外面只有很紧的一圈微光；日间是一个墨点，不发光。
    function drawDot(ctx, star) {
        if (star.dark) {
            const bloomR = star.r * STAR_BLOOM_RADIUS;
            const bloom = ctx.createRadialGradient(star.x, star.y, star.r * 0.9, star.x, star.y, bloomR);
            bloom.addColorStop(0, hexToRgba(star.col, star.alpha * (STAR_BLOOM_ALPHA + star.strength * STAR_BLOOM_ALPHA_STEP)));
            bloom.addColorStop(1, hexToRgba(star.col, 0));
            ctx.beginPath();
            ctx.arc(star.x, star.y, bloomR, 0, Math.PI * 2);
            ctx.fillStyle = bloom;
            ctx.fill();
        }
        ctx.beginPath();
        ctx.arc(star.x, star.y, star.r, 0, Math.PI * 2);
        ctx.fillStyle = hexToRgba(star.dark ? whiten(star.col, STAR_CORE_WHITEN) : star.col, star.alpha * 0.98);
        ctx.fill();
    }

    function traceStar4(ctx, cx, cy, radius) {
        const unit = radius / 12;
        const px = function (value) { return cx + (value - 12) * unit; };
        const py = function (value) { return cy + (value - 12) * unit; };
        ctx.beginPath();
        ctx.moveTo(px(STAR4_PATH[0][0]), py(STAR4_PATH[0][1]));
        STAR4_PATH.slice(1).forEach(function (seg) {
            ctx.bezierCurveTo(px(seg[0]), py(seg[1]), px(seg[2]), py(seg[3]), px(seg[4]), py(seg[5]));
        });
        ctx.closePath();
    }

    // 四芒星：牢记的星。夜间外面同样只有一圈很紧的微光。
    function drawStar4(ctx, star) {
        const radius = star.r * STAR4_RADIUS;
        if (star.dark) {
            const bloomR = radius * STAR4_BLOOM_RADIUS;
            const bloom = ctx.createRadialGradient(star.x, star.y, radius * 0.3, star.x, star.y, bloomR);
            bloom.addColorStop(0, hexToRgba(star.col, star.alpha * STAR4_BLOOM_ALPHA));
            bloom.addColorStop(1, hexToRgba(star.col, 0));
            ctx.beginPath();
            ctx.arc(star.x, star.y, bloomR, 0, Math.PI * 2);
            ctx.fillStyle = bloom;
            ctx.fill();
        }
        traceStar4(ctx, star.x, star.y, radius);
        ctx.fillStyle = hexToRgba(star.dark ? whiten(star.col, STAR_CORE_WHITEN) : star.col, star.alpha * 0.98);
        ctx.fill();
    }

    // 细芒：上下左右四道很细的线，从星心往外淡出。横竖各一笔，从一头的尖画到另一头的尖。
    function drawSpikes(ctx, star, lengthScale, alphaScale) {
        const variation = SPIKE_VARIATION_MIN + star.seed * (SPIKE_VARIATION_MAX - SPIKE_VARIATION_MIN);
        const base = star.r * (star.dark ? SPIKE_LENGTH_NIGHT : SPIKE_LENGTH_DAY) * lengthScale * variation;
        const col = star.dark ? whiten(star.col, STAR_CORE_WHITEN) : star.col;
        const peak = star.alpha * (star.dark ? SPIKE_ALPHA_NIGHT : SPIKE_ALPHA_DAY) * alphaScale;
        [[1, 0, 1], [0, 1, SPIKE_VERTICAL_STRETCH]].forEach(function (axis) {
            const reach = base * axis[2];
            const fromX = star.x - axis[0] * reach;
            const fromY = star.y - axis[1] * reach;
            const toX = star.x + axis[0] * reach;
            const toY = star.y + axis[1] * reach;
            const fade = ctx.createLinearGradient(fromX, fromY, toX, toY);
            fade.addColorStop(0, hexToRgba(col, 0));
            fade.addColorStop(0.5, hexToRgba(col, peak));
            fade.addColorStop(1, hexToRgba(col, 0));
            ctx.beginPath();
            ctx.moveTo(fromX, fromY);
            ctx.lineTo(toX, toY);
            ctx.lineWidth = 1;
            ctx.strokeStyle = fade;
            ctx.stroke();
        });
    }

    // 伴星：右上角一颗很小的四芒星，标「最近记下的」。
    function drawCompanion(ctx, star) {
        const offset = star.r + COMPANION_GAP;
        traceStar4(ctx, star.x + offset, star.y - offset, COMPANION_RADIUS);
        ctx.fillStyle = hexToRgba(star.dark ? whiten(star.col, COMPANION_WHITEN) : star.col, star.alpha * COMPANION_ALPHA);
        ctx.fill();
    }

    // 规则：一星是小星点；二星夜间带很短的细芒、日间不带；三星带长细芒；牢记的画成四芒星，同时是三星的再带细芒；
    // 最近几天记下的右上角带一颗伴星。
    function drawStar(ctx, star, pinned, recent) {
        if (pinned) {
            if (star.strength >= 3) drawSpikes(ctx, star, SPIKE_PINNED_LENGTH, 1);
            drawStar4(ctx, star);
        } else {
            if (star.strength >= 3) drawSpikes(ctx, star, 1, 1);
            else if (star.strength === 2 && star.dark) drawSpikes(ctx, star, SPIKE_SHORT_LENGTH, SPIKE_SHORT_ALPHA);
            drawDot(ctx, star);
        }
        if (recent) drawCompanion(ctx, star);
    }

    function tr(key, fallback, vars) {
        if (typeof window.t === 'function') {
            try {
                const res = window.t(key, vars);
                if (res && res !== key) return res;
            } catch (_e) {
                // fallback
            }
        }
        let text = fallback || key;
        if (vars && typeof vars === 'object') {
            Object.keys(vars).forEach(function (k) {
                text = text.replace(new RegExp('\\{\\{' + k + '\\}\\}', 'g'), String(vars[k]));
            });
        }
        return text;
    }

    function uiLanguage() {
        const candidates = [
            window.i18n && window.i18n.language,
            window.i18next && window.i18next.language,
            document.documentElement && document.documentElement.lang,
        ];
        for (let i = 0; i < candidates.length; i += 1) {
            if (typeof candidates[i] === 'string' && candidates[i].trim()) return candidates[i].trim();
        }
        return 'zh-CN';
    }

    // 「11月25日」这种不带年份的日子；不是今年的带上年份。月日的写法跟着界面语言走。
    function formatNotedDay(iso) {
        const date = new Date(iso || NaN);
        if (Number.isNaN(date.getTime())) return String(iso || '').slice(0, 10);
        const parts = { month: 'short', day: 'numeric' };
        if (date.getFullYear() !== new Date().getFullYear()) parts.year = 'numeric';
        try {
            return new Intl.DateTimeFormat(uiLanguage(), parts).format(date);
        } catch (_e) {
            return (parts.year ? date.getFullYear() + '-' : '') + (date.getMonth() + 1) + '-' + date.getDate();
        }
    }

    function labelledButton(className, label) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = className;
        const text = document.createElement('span');
        text.textContent = label;
        button.appendChild(text);
        return button;
    }

    // 记忆不到门槛时的样子：舞台中央一只还没连完的猫形星座、一句进度、一条进度条、一句说明。
    // 星座是单独的 SVG，不画在星图的画布上。
    function renderColdStart(hostEl, data, infoHost) {
        const cur = Number(data.embedded_count || 0);
        const need = Number(data.min_required || 15);
        const pct = Math.max(4, Math.min(100, Math.round((cur / Math.max(1, need)) * 100)));
        const lit = Math.max(0, Math.min(COLDSTART_SPOTS.length, Math.round((cur / Math.max(1, need)) * COLDSTART_SPOTS.length)));

        const wrap = document.createElement('div');
        wrap.className = 'starmap-coldstart';

        const sky = document.createElementNS(SVG_NS, 'svg');
        sky.setAttribute('class', 'starmap-coldstart-sky');
        sky.setAttribute('viewBox', '0 0 320 246');
        sky.setAttribute('aria-hidden', 'true');
        for (let i = 0; i < COLDSTART_OUTLINE; i += 1) {
            const from = COLDSTART_SPOTS[i];
            const to = COLDSTART_SPOTS[(i + 1) % COLDSTART_OUTLINE];
            const line = document.createElementNS(SVG_NS, 'line');
            // 两头都亮了的那一段连成实线，其余只留虚线。
            line.setAttribute('class', i + 1 < lit ? 'starmap-coldstart-link' : 'starmap-coldstart-path');
            line.setAttribute('x1', String(from[0]));
            line.setAttribute('y1', String(from[1]));
            line.setAttribute('x2', String(to[0]));
            line.setAttribute('y2', String(to[1]));
            sky.appendChild(line);
        }
        COLDSTART_SPOTS.forEach(function (spot, index) {
            if (index < lit) {
                const size = COLDSTART_STAR_SIZES[index] || 14;
                const star = document.createElementNS(SVG_NS, 'path');
                star.setAttribute('class', 'starmap-coldstart-star');
                star.setAttribute('d', 'M12 0C12.7 6.9 17.1 11.3 24 12C17.1 12.7 12.7 17.1 12 24C11.3 17.1 6.9 12.7 0 12C6.9 11.3 11.3 6.9 12 0Z');
                star.setAttribute('transform', 'translate(' + (spot[0] - size / 2) + ' ' + (spot[1] - size / 2) + ') scale(' + (size / 24) + ')');
                sky.appendChild(star);
            } else {
                const seat = document.createElementNS(SVG_NS, 'circle');
                seat.setAttribute('class', 'starmap-coldstart-seat');
                seat.setAttribute('cx', String(spot[0]));
                seat.setAttribute('cy', String(spot[1]));
                seat.setAttribute('r', '3');
                sky.appendChild(seat);
            }
        });

        // 标题只说一件事，一行放得下；点亮了几颗另起一行小字。
        const title = document.createElement('div');
        title.className = 'starmap-coldstart-title';
        title.textContent = tr('memory.starMapColdStartHeading', '正在点亮你们的记忆星图');
        const count = document.createElement('div');
        count.className = 'starmap-coldstart-count';
        count.textContent = tr('memory.starMapColdStartCount', '已点亮 {{cur}} / {{need}} 颗星', { cur: cur, need: need });
        const desc = document.createElement('p');
        desc.className = 'starmap-coldstart-desc';
        desc.textContent = tr(
            'memory.starMapColdStartDesc',
            '当更多日常对话沉淀成记忆，相近的回忆会在这里聚成星团。'
        );
        // 样式库的进度条（.nk-meter）：走到哪由 --p 定，--p-inv 让渐变横跨整条。
        const bar = document.createElement('div');
        bar.className = 'nk-meter starmap-progress-track';
        bar.setAttribute('role', 'progressbar');
        bar.setAttribute('aria-valuemin', '0');
        bar.setAttribute('aria-valuemax', String(need));
        bar.setAttribute('aria-valuenow', String(Math.min(cur, need)));
        bar.setAttribute('aria-label', count.textContent);
        bar.style.setProperty('--p', pct + '%');
        bar.style.setProperty('--p-inv', String(100 / pct));
        const fill = document.createElement('div');
        fill.className = 'nk-meter__fill starmap-progress-fill';
        bar.appendChild(fill);

        // 进度（标题、点亮了几颗、一条进度条、一句说明）默认排在星座下面；外面给了位置就放到那里去。
        const info = document.createElement('div');
        info.className = 'starmap-coldstart-info';
        const head = document.createElement('div');
        head.className = 'starmap-coldstart-head';
        head.appendChild(title);
        head.appendChild(count);
        info.appendChild(head);
        info.appendChild(bar);
        info.appendChild(desc);
        wrap.appendChild(sky);
        (infoHost || wrap).appendChild(info);
        hostEl.appendChild(wrap);
    }

    // opts：
    //   view        上一次卸载时交还的镜头和选中状态，原样传回来
    //   onTrace(point)    点了「为什么这么记？」
    //   onCorrect(point)  点了「去校准」
    //   onSelect(point, info)  选中的星变了。info.picked：是不是用户自己挑的；info.initial：是不是刚挂上时的那一次
    //   detail: false     不生成选中那颗星的详情（调用的人自己另有地方显示）
    //   coldStartInfoHost 记忆还不到门槛时，进度那几行放到哪；没给就排在星座下面
    //   spotlight: true   镜头对到一个星团以后别的星团退后（全景时都照常画）；选中的星所在的星团名字大一档
    //   onSelectedAt(at)  每画一帧说一次选中的那颗星在画布的哪里：{ x, y, color, focused }（画布左上角起算的像素；
    //                     focused 是镜头有没有对到它的星团，全景时是 false）；它被拖到画布外面、没有选中的星时是 null。
    //                     画布外面要画和它相连的东西时用
    // 返回卸载函数（卸的时候交回镜头和选中状态）。它身上还带一个 select(uid)：从外面选中某一颗星，
    // 和在画布上点它一样，镜头跟过去；没有这颗星时返回 false。
    function mount(hostEl, data, opts) {
        if (!hostEl || !data) return;
        const options = opts || {};
        hostEl.textContent = '';

        // Cold-start honest progress view when < min_required embedded entries
        if (!data.ready) {
            renderColdStart(hostEl, data, options.coldStartInfoHost);
            return;
        }

        const points = Array.isArray(data.points) ? data.points : [];
        const clusters = Array.isArray(data.clusters) ? data.clusters : [];
        const pointByUid = {};
        // 每颗星不随镜头变的两样：芒长短的那一点差别、哪天记下的。
        const traitByUid = {};
        points.forEach(function (p) {
            pointByUid[p.uid] = p;
            traitByUid[p.uid] = { seed: seedOf(p.uid), createdAt: Date.parse(p.created_at) };
        });
        const ambientEdges = [];
        const edgeKeys = new Set();
        points.forEach(function (point) {
            if (!Array.isArray(point.neighbors)) return;
            const neighbor = point.neighbors.map(function (uid) { return pointByUid[uid]; })
                .find(function (candidate) {
                    return candidate && candidate !== point && candidate.cluster_id === point.cluster_id
                        && Math.hypot(candidate.x - point.x, candidate.y - point.y) < 0.6;
                });
            if (!neighbor) return;
            const key = JSON.stringify([point.uid, neighbor.uid].sort());
            if (edgeKeys.has(key)) return;
            edgeKeys.add(key);
            ambientEdges.push([point, neighbor]);
        });
        const ambientEdgeStep = Math.max(1, Math.ceil(ambientEdges.length / 240));
        const normX = normalizer(points.length ? points.map(function (p) { return Number(p.x) || 0; }) : [0]);
        const normY = normalizer(points.length ? points.map(function (p) { return Number(p.y) || 0; }) : [0]);
        const clusterById = {};
        clusters.forEach(function (c) { clusterById[c.id] = c; });
        // 两颗星是不是一团的。不属于任何星团的（编号是负数）算在一起。
        const sameCluster = function (a, b) {
            return a.cluster_id === b.cluster_id || (a.cluster_id < 0 && b.cluster_id < 0);
        };
        // 刚打开时选中谁：第一颗星所在的星团里最近记下的那一条（同一天记下的取排在前面的）。
        const openingStar = points.reduce(function (latest, p) {
            return sameCluster(p, latest) && String(p.created_at || '') > String(latest.created_at || '') ? p : latest;
        }, points[0]);

        const layout = document.createElement('div');
        layout.className = 'starmap-layout';

        const mapColumn = document.createElement('div');
        mapColumn.className = 'starmap-map-column';

        const stage = document.createElement('div');
        stage.className = 'starmap-stage';

        const canvas = document.createElement('canvas');
        canvas.className = 'starmap-canvas';
        canvas.setAttribute('aria-label', tr('memory.starMapTitle', '专属记忆星图'));
        stage.appendChild(canvas);

        const tooltip = document.createElement('div');
        tooltip.className = 'starmap-tooltip';
        tooltip.hidden = true;
        stage.appendChild(tooltip);

        // 画布右下角只有一颗「重置视角」，视角动过才露出来。
        const controls = document.createElement('div');
        controls.className = 'starmap-canvas-controls';
        const resetBtn = labelledButton('nk-btn nk-btn--secondary nk-btn--sm', tr('memory.starMapResetView', '重置视角'));
        controls.appendChild(resetBtn);
        stage.appendChild(controls);

        // 选中那颗星背后的记忆，排在图例下面。调用的人传了 detail: false 就不生成。
        const detail = options.detail === false ? null : document.createElement('aside');
        if (detail) detail.className = 'starmap-detail-card';
        // 详情里带星团颜色的小圆点：颜色跟着日夜换，和图例一起在 draw 里上色。
        let detailDots = [];

        mapColumn.appendChild(stage);
        layout.appendChild(mapColumn);
        if (detail) layout.appendChild(detail);
        hostEl.appendChild(layout);

        const legendItems = [];
        if (clusters.length) {
            const legend = document.createElement('div');
            legend.className = 'starmap-legend';
            clusters.forEach(function (c) {
                const pill = document.createElement('button');
                pill.type = 'button';
                pill.className = 'starmap-legend-pill';
                const dot = document.createElement('span');
                dot.className = 'starmap-legend-dot';
                legendItems.push({ button: pill, dot: dot, clusterId: c.id });
                const name = document.createElement('span');
                name.className = 'starmap-legend-name';
                name.textContent = c.label;
                const count = document.createElement('span');
                count.className = 'starmap-legend-count';
                count.textContent = String(c.count);
                pill.appendChild(dot);
                pill.appendChild(name);
                pill.appendChild(count);
                pill.addEventListener('click', function () {
                    const medoid = pointByUid[c.medoid_uid] || points.find(function (p) { return p.cluster_id === c.id; });
                    if (medoid) {
                        selectPoint(medoid);
                    }
                });
                legend.appendChild(pill);
            });
            mapColumn.appendChild(legend);
        }

        // Camera state
        const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
        const previousView = pointByUid[options.view?.selectedUid] ? options.view : null;
        let scale = previousView?.scale ?? 1.0;
        let offsetX = previousView?.offsetX ?? 0;
        let offsetY = previousView?.offsetY ?? 0;
        let cameraFrame = null;
        // 每个星团现在有多亮（1 是照常，SPOTLIGHT_DIM 是退后）。换星团时一帧一帧挪过去。
        const clusterLight = {};
        let lightFrame = null;
        let hoveredUid = null;
        let selectedUid = previousView?.selectedUid ?? openingStar?.uid ?? null;
        // 刚打开时默认选中的那一颗不算用户挑的：镜头留在全景，不拉近，也不压暗别的星。
        // picked 就是「镜头对到了选中的星所在的星团」：点星、点图例、从外面选中以后是 true，「重置视角」回到 false。
        let picked = Boolean(previousView?.picked);
        // 镜头还停在选中的星上（用户没有自己拖动或缩放过）：画布尺寸、数据变了就跟着重新对准。
        let tracking = Boolean(previousView?.tracking);
        let isDragging = false;
        let dragMoved = false;
        let dragStartX = 0;
        let dragStartY = 0;
        let dragOrigOffsetX = 0;
        let dragOrigOffsetY = 0;

        function worldToStage(point, w, h) {
            return [
                normX(point.x) * Math.max(40, w / 2 - STAGE_PAD_X),
                normY(point.y) * Math.max(40, h / 2 - STAGE_PAD_Y),
            ];
        }

        function worldToScreen(wx, wy, w, h) {
            const pos = worldToStage({ x: wx, y: wy }, w, h);
            return [(w / 2) + offsetX + pos[0] * scale, (h / 2) + offsetY + pos[1] * scale];
        }

        function viewportSize() {
            const rect = stage.getBoundingClientRect();
            return {
                w: Math.max(STAGE_MIN_WIDTH, Math.round(rect.width || 560)),
                h: Math.max(STAGE_MIN_HEIGHT, Math.round(rect.height || 300)),
            };
        }

        function starRadius(point, isSelected, isHovered) {
            const strength = Math.max(1, Math.min(3, Number(point.strength) || 1));
            const baseR = 1.4 + strength * 1.15;
            return isSelected ? baseR + 1.4 : (isHovered ? baseR + 0.8 : baseR);
        }

        function draw() {
            const { w, h } = viewportSize();
            const dpr = Math.min(window.devicePixelRatio || 1, 2);

            // 显示尺寸交给样式表（铺满 .starmap-stage），这里只管位图有多少像素。
            if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
                canvas.width = Math.round(w * dpr);
                canvas.height = Math.round(h * dpr);
            }

            const ctx = canvas.getContext('2d');
            if (!ctx) return;
            ctx.save();
            ctx.scale(dpr, dpr);
            ctx.clearRect(0, 0, w, h);
            ctx.lineCap = 'round';

            const dark = isDarkTheme();
            const now = Date.now();
            const focusUid = hoveredUid || selectedUid;
            const focusPoint = focusUid ? pointByUid[focusUid] : null;
            const selectedCluster = pointByUid[selectedUid]?.cluster_id;
            // 视角没动过时不摆「重置视角」。
            resetBtn.hidden = scale === 1 && offsetX === 0 && offsetY === 0;

            let lightsMoving = false;
            const lightOf = {};
            clusters.map(function (c) { return c.id; }).concat(-1).forEach(function (cid) {
                const target = !options.spotlight || !picked || selectedCluster === undefined || cid === selectedCluster ? 1 : SPOTLIGHT_DIM;
                let value = clusterLight[cid];
                if (value === undefined || reducedMotion.matches || Math.abs(target - value) < 0.01) {
                    value = target;
                } else {
                    value += (target - value) * SPOTLIGHT_EASE;
                    lightsMoving = true;
                }
                clusterLight[cid] = value;
                lightOf[cid] = value;
            });
            const light = function (cid) { return lightOf[cid] ?? lightOf[-1]; };
            legendItems.forEach(function ({ button, dot, clusterId }) {
                dot.style.backgroundColor = colorForCluster(clusterId, dark);
                button.setAttribute('aria-pressed', String(clusterId === selectedCluster));
            });
            detailDots.forEach(function ({ dot, clusterId }) {
                dot.style.backgroundColor = colorForCluster(clusterId, dark);
            });

            const screen = new Map(points.map(function (p) { return [p.uid, worldToScreen(p.x, p.y, w, h)]; }));

            // Draw a sparse set of short links behind the active memory's connections.
            ambientEdges.forEach(function ([point, neighbor], index) {
                if (index % ambientEdgeStep !== 0 || point.uid === focusUid || neighbor.uid === focusUid) return;
                const from = screen.get(point.uid);
                const to = screen.get(neighbor.uid);
                const color = colorForCluster(point.cluster_id, dark);
                strokeLink(ctx, from, to, linkGradient(ctx, from, to, color, color, (dark ? 0.42 : 0.38) * light(point.cluster_id)), 1);
            });

            const neighborSet = new Set();
            if (focusPoint && Array.isArray(focusPoint.neighbors)) {
                const p1 = screen.get(focusUid);
                focusPoint.neighbors.forEach(function (nUid) {
                    const nb = pointByUid[nUid];
                    if (!nb || nUid === focusUid || neighborSet.has(nUid)) return;
                    neighborSet.add(nUid);
                    const p2 = screen.get(nUid);
                    const sameCluster = nb.cluster_id === focusPoint.cluster_id;
                    const fromColor = colorForCluster(focusPoint.cluster_id, dark);
                    const toColor = colorForCluster(nb.cluster_id, dark);
                    // 连到别的星团去的线很长，画成淡虚线，免得像一条画错的实线。
                    ctx.setLineDash(sameCluster ? [] : [3, 5]);
                    strokeLink(ctx, p1, p2,
                        linkGradient(ctx, p1, p2, fromColor, toColor, sameCluster ? 0.85 : 0.5),
                        sameCluster ? 1.5 : 1);
                });
                ctx.setLineDash([]);
            }

            // 名字压在连线上面、星的下面：线从字后面过，不把字划花。
            drawClusterNames(ctx, screen, dark, w, h, selectedCluster);

            // Draw stars
            points.forEach(function (p) {
                const pos = screen.get(p.uid);
                const isSelected = p.uid === selectedUid;
                const isHovered = p.uid === hoveredUid;
                const strength = Math.max(1, Math.min(3, Number(p.strength) || 1));
                const r = starRadius(p, isSelected, isHovered);
                const col = colorForCluster(p.cluster_id, dark);
                // 悬停、点过星以后，和它不相连的星压暗一档；星团自己有亮暗时，点过星这一条不再叠上去。
                const dimmed = focusPoint && (hoveredUid || (picked && !options.spotlight))
                    && !isSelected && !isHovered && !neighborSet.has(p.uid);
                const alpha = (dimmed ? 0.6 : 1) * (isSelected || isHovered || neighborSet.has(p.uid) ? 1 : light(p.cluster_id));
                const trait = traitByUid[p.uid];
                const recent = now - trait.createdAt < RECENT_DAYS * 86400000;

                drawStar(ctx, {
                    x: pos[0], y: pos[1], r: r, col: col, alpha: alpha,
                    strength: strength, dark: dark, seed: trait.seed,
                }, Boolean(p.user_pinned), recent);

                // 选中、悬停的圈。牢记的星不再靠圈来认（它是四芒星）。
                if (isSelected || isHovered) {
                    ctx.beginPath();
                    ctx.arc(pos[0], pos[1], r + (isSelected ? 4.5 : 3), 0, Math.PI * 2);
                    ctx.lineWidth = isSelected ? 1.6 : 0.85;
                    ctx.strokeStyle = hexToRgba(col, isSelected ? 0.95 : 0.68 * alpha);
                    ctx.stroke();
                }
            });

            ctx.restore();

            if (typeof options.onSelectedAt === 'function') {
                const at = selectedUid ? screen.get(selectedUid) : null;
                const inside = at && at[0] >= 0 && at[0] <= w && at[1] >= 0 && at[1] <= h;
                options.onSelectedAt(inside
                    ? { x: at[0], y: at[1], color: colorForCluster(pointByUid[selectedUid].cluster_id, dark), focused: picked }
                    : null);
            }

            // 星团的亮暗还没走到位：接着画下一帧（镜头在走的时候它自己每帧都画）。
            if (lightsMoving && cameraFrame === null && lightFrame === null) {
                lightFrame = window.requestAnimationFrame(function () {
                    lightFrame = null;
                    draw();
                });
            }
        }

        // A quiet name by each cluster, at the same strength whatever the zoom and whichever cluster is lit.
        // Placed in the middle, or just outside when stars already sit there.
        function drawClusterNames(ctx, screen, dark, w, h, selectedCluster) {
            const spots = Array.from(screen.values());
            // 字体跟着页面走（样式库的正文字体），量不到时退回系统黑体。
            const family = window.getComputedStyle(stage).fontFamily || '"Noto Sans SC", "Microsoft YaHei UI", sans-serif';
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            clusters.forEach(function (c) {
                const members = points.filter(function (p) { return p.cluster_id === c.id; })
                    .map(function (p) { return screen.get(p.uid); });
                if (!c.label || !members.length) return;
                const current = options.spotlight && c.id === selectedCluster;
                const xs = members.map(function (pos) { return pos[0]; });
                const ys = members.map(function (pos) { return pos[1]; });
                const centre = (Math.min(...xs) + Math.max(...xs)) / 2;
                const middle = (Math.min(...ys) + Math.max(...ys)) / 2;
                // 拉近以后只剩一角露在画布里的星团不标名字（名字会被挤到画布边上）；
                // 当前星团只要还有星在画布里，名字就在。
                const inView = centre > 0 && centre < w && middle > 0 && middle < h;
                const partlyInView = members.some(function (pos) {
                    return pos[0] > 0 && pos[0] < w && pos[1] > 0 && pos[1] < h;
                });
                if (!inView && !(current && partlyInView)) return;
                ctx.font = '500 ' + (current ? SPOTLIGHT_NAME_SIZE : CLUSTER_NAME_SIZE) + 'px ' + family;
                const half = ctx.measureText(c.label).width / 2;
                const x = Math.max(half + EDGE_FADE_X, Math.min(w - half - EDGE_FADE_X, centre));
                const clear = function (y) {
                    return !spots.some(function (pos) {
                        // 当前星团的名字大一档，离星也多让一点
                        return Math.abs(pos[0] - x) < half + 12 && Math.abs(pos[1] - y) < (current ? 24 : 20);
                    });
                };
                const y = [middle, Math.min(...ys) - 26, Math.max(...ys) + 26].find(clear) ?? Math.min(...ys) - 26;
                ctx.fillStyle = hexToRgba(colorForCluster(c.id, dark), 0.9);
                ctx.fillText(c.label, x, Math.max(EDGE_FADE_Y + 10, Math.min(h - EDGE_FADE_Y - 10, y)));
            });
        }

        function hitTest(clientX, clientY) {
            const rect = canvas.getBoundingClientRect();
            const mx = clientX - rect.left;
            const my = clientY - rect.top;
            let best = null;
            let bestDist = 14;
            points.forEach(function (p) {
                const pos = worldToScreen(p.x, p.y, rect.width, rect.height);
                const d = Math.hypot(pos[0] - mx, pos[1] - my);
                if (d < bestDist) {
                    bestDist = d;
                    best = p;
                }
            });
            return best;
        }

        // 详情：左边是这条记忆（星团和星级、正文用她的字体、哪天记下的、两颗按钮），右边是和它相连的几条。
        function renderDetail(point) {
            if (!detail) return;
            detail.textContent = '';
            detailDots = [];
            if (!point) {
                const empty = document.createElement('div');
                empty.className = 'starmap-detail-empty';
                empty.textContent = tr('memory.starMapClickHint', '点击任意一颗星，查看背后的记忆与相连片段');
                detail.appendChild(empty);
                return;
            }

            const cluster = clusterById[point.cluster_id];
            const strength = Math.max(1, Math.min(3, Number(point.strength || 1)));
            const clusterDot = function (clusterId) {
                const dot = document.createElement('i');
                dot.className = 'starmap-legend-dot';
                detailDots.push({ dot: dot, clusterId: clusterId });
                return dot;
            };

            const main = document.createElement('div');
            main.className = 'starmap-detail-main';
            detail.appendChild(main);

            const meta = document.createElement('div');
            meta.className = 'starmap-detail-meta';
            if (cluster) {
                const tag = document.createElement('span');
                tag.className = 'starmap-detail-cluster';
                const name = document.createElement('span');
                name.textContent = cluster.label;
                tag.appendChild(clusterDot(cluster.id));
                tag.appendChild(name);
                meta.appendChild(tag);
            }
            const stars = document.createElement('span');
            stars.className = 'starmap-detail-strength';
            stars.setAttribute('role', 'img');
            const strengthLabel = tr('memory.strengthHint', '记忆深刻度') + ' ' + strength + ' / 3';
            stars.setAttribute('aria-label', strengthLabel);
            stars.title = strengthLabel;
            for (let i = 0; i < strength; i += 1) {
                const mark = document.createElement('i');
                mark.className = 'nk-star';
                stars.appendChild(mark);
            }
            meta.appendChild(stars);
            main.appendChild(meta);

            const text = document.createElement('p');
            text.className = 'starmap-detail-text nk-voice';
            text.textContent = point.text;
            main.appendChild(text);

            if (point.created_at) {
                const when = document.createElement('div');
                when.className = 'starmap-detail-date';
                when.textContent = tr('memory.starMapNotedOn', '{{date}}记下', { date: formatNotedDay(point.created_at) });
                main.appendChild(when);
            }

            const actions = document.createElement('div');
            actions.className = 'starmap-detail-actions';
            if (point.id && typeof options.onTrace === 'function') {
                const traceBtn = labelledButton('nk-btn nk-btn--secondary nk-btn--sm', tr('memory.actionWhyRemember', '为什么这么记？'));
                traceBtn.addEventListener('click', function () { options.onTrace(point); });
                actions.appendChild(traceBtn);
            }
            if (typeof options.onCorrect === 'function') {
                const fixBtn = labelledButton('nk-btn nk-btn--tonal nk-btn--sm', tr('memory.starMapGoCorrect', '去校准'));
                fixBtn.addEventListener('click', function () { options.onCorrect(point); });
                actions.appendChild(fixBtn);
            }
            main.appendChild(actions);

            // Related stars jump links
            const neighbors = (point.neighbors || [])
                .map(function (uid) { return pointByUid[uid]; })
                .filter(Boolean);
            if (neighbors.length) {
                const rel = document.createElement('div');
                rel.className = 'starmap-rel';
                const relTitle = document.createElement('div');
                relTitle.className = 'starmap-rel-title';
                relTitle.textContent = tr('memory.starMapRelatedStars', '与之相连的记忆');
                rel.appendChild(relTitle);

                const relList = document.createElement('div');
                relList.className = 'starmap-rel-list';
                neighbors.slice(0, 3).forEach(function (nb) {
                    const btn = document.createElement('button');
                    btn.type = 'button';
                    btn.className = 'starmap-rel-item';
                    const label = document.createElement('span');
                    label.className = 'starmap-rel-text nk-voice';
                    label.textContent = nb.text;
                    btn.appendChild(clusterDot(nb.cluster_id));
                    btn.appendChild(label);
                    btn.addEventListener('click', function () { selectPoint(nb); });
                    relList.appendChild(btn);
                });
                rel.appendChild(relList);
                detail.appendChild(rel);
            }
        }

        function announceSelection(initial) {
            if (typeof options.onSelect !== 'function') return;
            options.onSelect(pointByUid[selectedUid] || null, { picked: picked, initial: Boolean(initial) });
        }

        function selectPoint(point) {
            hoveredUid = null;
            tooltip.hidden = true;
            canvas.style.cursor = 'grab';
            selectedUid = point ? point.uid : null;
            picked = Boolean(point);
            tracking = picked;
            renderDetail(point);
            if (point) focusCameraOn(point);
            else draw();
            announceSelection(false);
        }

        // Where the camera goes for a star: onto its cluster. The cluster's bounding box sits in the middle of the
        // canvas and its longer side takes FOCUS_FILL of the canvas's shorter side; never closer than
        // FOCUS_SCALE_MAX, never further out than the overview.
        function cameraFor(point, w, h) {
            const stars = points.filter(function (p) { return sameCluster(p, point); })
                .map(function (p) { return worldToStage(p, w, h); });
            const star = worldToStage(point, w, h);
            const span = [0, 1].map(function (axis) {
                const values = stars.map(function (pos) { return pos[axis]; });
                return [Math.min(...values), Math.max(...values)];
            });
            const longer = Math.max(span[0][1] - span[0][0], span[1][1] - span[1][0]);
            const target = {
                scale: longer > 0
                    ? Math.max(1, Math.min(FOCUS_SCALE_MAX, (FOCUS_FILL * Math.min(w, h)) / longer))
                    : FOCUS_SCALE_MAX,
            };
            [w, h].forEach(function (extent, axis) {
                let offset = -((span[axis][0] + span[axis][1]) / 2) * target.scale;
                // 星团比画布还大的时候，选中的星可能贴着边：往里让到离边 FOCUS_EDGE。
                const at = extent / 2 + offset + star[axis] * target.scale;
                offset += Math.max(0, FOCUS_EDGE - at) - Math.max(0, at - (extent - FOCUS_EDGE));
                target[axis ? 'y' : 'x'] = offset;
            });
            return target;
        }

        function stopCameraAnimation() {
            if (cameraFrame !== null) {
                window.cancelAnimationFrame(cameraFrame);
                cameraFrame = null;
            }
        }

        // Put the camera where it belongs for the selected star, without moving through the space between.
        function reframe() {
            const { w, h } = viewportSize();
            const target = cameraFor(pointByUid[selectedUid], w, h);
            scale = target.scale;
            offsetX = target.x;
            offsetY = target.y;
        }

        function focusCameraOn(point) {
            stopCameraAnimation();
            const startScale = scale;
            const startX = offsetX;
            const startY = offsetY;
            const startedAt = performance.now();

            function frame(now) {
                const progress = reducedMotion.matches
                    ? 1
                    : Math.max(0, Math.min(1, (now - startedAt) / FOCUS_DURATION_MS));
                const eased = 1 - (1 - progress) ** 3;
                const { w, h } = viewportSize();
                const target = cameraFor(point, w, h);
                scale = startScale + (target.scale - startScale) * eased;
                offsetX = startX + (target.x - startX) * eased;
                offsetY = startY + (target.y - startY) * eased;
                // 星在动，指针下面早就不是原来那颗了。
                hoveredUid = null;
                tooltip.hidden = true;
                cameraFrame = progress < 1 ? window.requestAnimationFrame(frame) : null;
                draw();
            }

            const size = viewportSize();
            const goal = cameraFor(point, size.w, size.h);
            const settled = Math.abs(goal.scale - scale) < 0.001
                && Math.abs(goal.x - offsetX) < 0.5 && Math.abs(goal.y - offsetY) < 0.5;
            // 镜头已经在该在的地方（再点一次同一颗星）：不空走一段动画，直接重画。
            if (reducedMotion.matches || settled) {
                frame(startedAt + FOCUS_DURATION_MS);
            } else {
                cameraFrame = window.requestAnimationFrame(frame);
            }
        }

        // Mouse interactions
        canvas.addEventListener('pointerdown', function (ev) {
            isDragging = true;
            dragMoved = false;
            dragStartX = ev.clientX;
            dragStartY = ev.clientY;
            if (canvas.setPointerCapture) {
                try { canvas.setPointerCapture(ev.pointerId); } catch (_e) {}
            }
        });

        canvas.addEventListener('pointermove', function (ev) {
            if (isDragging) {
                const dx = ev.clientX - dragStartX;
                const dy = ev.clientY - dragStartY;
                if (!dragMoved) {
                    if (Math.hypot(dx, dy) <= 4) return;
                    // 真拖起来了才接管镜头，只是点一下不打断正在走的动画。
                    dragMoved = true;
                    tracking = false;
                    stopCameraAnimation();
                    dragOrigOffsetX = offsetX;
                    dragOrigOffsetY = offsetY;
                }
                offsetX = dragOrigOffsetX + dx;
                offsetY = dragOrigOffsetY + dy;
                tooltip.hidden = true;
                draw();
                return;
            }
            const hit = hitTest(ev.clientX, ev.clientY);
            const nextHover = hit ? hit.uid : null;
            if (nextHover !== hoveredUid) {
                hoveredUid = nextHover;
                canvas.style.cursor = hit ? 'pointer' : 'grab';
                draw();
            }
            if (hit) {
                const rect = stage.getBoundingClientRect();
                tooltip.textContent = hit.text.length > 48 ? hit.text.slice(0, 48) + '...' : hit.text;
                tooltip.style.left = Math.min(rect.width - 220, Math.max(8, ev.clientX - rect.left + 12)) + 'px';
                tooltip.style.top = Math.max(8, ev.clientY - rect.top - 34) + 'px';
                tooltip.hidden = false;
            } else {
                tooltip.hidden = true;
            }
        });

        canvas.addEventListener('pointerup', function (ev) {
            const wasDrag = dragMoved;
            isDragging = false;
            dragMoved = false;
            if (!wasDrag) {
                const hit = hitTest(ev.clientX, ev.clientY);
                if (hit) selectPoint(hit);
            }
        });

        canvas.addEventListener('pointerleave', function () {
            isDragging = false;
            hoveredUid = null;
            tooltip.hidden = true;
            draw();
        });

        // 星图所在的那一页自己要靠上下滚才看得全（窗口窄、星图和清单上下排的时候）。
        function pageScrollsAround() {
            for (let node = stage.parentElement; node; node = node.parentElement) {
                const overflowY = window.getComputedStyle(node).overflowY;
                const scrolls = node === document.scrollingElement
                    ? overflowY !== 'hidden' && overflowY !== 'clip'
                    : overflowY === 'auto' || overflowY === 'scroll';
                if (scrolls && node.scrollHeight > node.clientHeight + 1) return true;
            }
            return false;
        }

        // 滚轮：指针在画布上就是缩放。页面自己要滚的时候滚轮留给页面，按住 Ctrl 才缩放（触控板捏合报的也是 ctrlKey）。
        canvas.addEventListener('wheel', function (ev) {
            if (!ev.ctrlKey && pageScrollsAround()) return;
            ev.preventDefault();
            stopCameraAnimation();
            tracking = false;
            const factor = ev.deltaY < 0 ? 1.15 : 0.87;
            scale = Math.max(0.6, Math.min(3.5, scale * factor));
            draw();
        }, { passive: false });

        resetBtn.addEventListener('click', function () {
            stopCameraAnimation();
            scale = 1.0;
            offsetX = 0;
            offsetY = 0;
            picked = false;
            tracking = false;
            draw();
        });

        const selectedPoint = pointByUid[selectedUid] || null;
        renderDetail(selectedPoint);
        if (tracking) reframe();
        window.requestAnimationFrame(draw);
        announceSelection(true);

        let ro = null;
        if (typeof ResizeObserver !== 'undefined') {
            ro = new ResizeObserver(function () {
                if (tracking && cameraFrame === null) reframe();
                draw();
            });
            ro.observe(stage);
        }
        const themeObserver = new MutationObserver(draw);
        themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

        function unmount() {
            stopCameraAnimation();
            if (lightFrame !== null) window.cancelAnimationFrame(lightFrame);
            themeObserver.disconnect();
            if (ro) {
                ro.disconnect();
                ro = null;
            }
            return {
                selectedUid, picked, tracking, scale, offsetX, offsetY,
            };
        }
        unmount.select = function (uid) {
            const point = pointByUid[uid];
            if (point) selectPoint(point);
            return Boolean(point);
        };
        return unmount;
    }

    window.nekoMemoryStarMap = {
        mount: mount,
        // 星图外面要画同一个星团的色点时用：按现在的日夜给颜色。
        clusterColor: function (clusterId) { return colorForCluster(clusterId, isDarkTheme()); },
    };
})();
