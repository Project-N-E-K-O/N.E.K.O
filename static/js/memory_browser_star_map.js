(function () {
    'use strict';

    const PALETTE_LIGHT = [
        '#38bdf8', '#818cf8', '#34d399', '#fb923c',
        '#f472b6', '#2dd4bf', '#a78bfa', '#fbbf24',
        '#60a5fa', '#4ade80', '#c084fc', '#fb7185',
    ];

    const PALETTE_DARK = [
        '#7dd3fc', '#a5b4fc', '#6ee7b7', '#fdba74',
        '#f9a8d4', '#5eead4', '#c4b5fd', '#fcd34d',
        '#93c5fd', '#86efac', '#d8b4fe', '#fda4af',
    ];

    const FOCUS_DURATION_MS = 320;
    // 聚焦时把选中的星往画布中间带多远（1 = 正中），以及它附近放大多少。
    const FOCUS_PULL = 0.7;
    const FOCUS_MAGNIFY = 0.8;
    // 画布四周留给星点、光晕文字和「重置视角」按钮的边距。
    const STAGE_PAD_X = 60;
    const STAGE_PAD_Y = 46;

    // 把一根轴上的归一化坐标 u（-1..1）按焦点 f 重排：焦点往中间走、附近撑开，
    // 两端原地不动，所以聚焦之后没有一颗星会跑出画布。t 是聚焦进度（0..1）。
    function focusAxis(u, f, t) {
        const target = f * (1 - FOCUS_PULL * t);
        const edge = u < f ? -1 : 1;
        const span = edge - f;
        if (Math.abs(span) < 1e-6) return target;
        const ratio = (u - f) / span;
        const magnify = FOCUS_MAGNIFY * t;
        return target + (edge - target) * ((1 + magnify) * ratio / (1 + magnify * ratio));
    }

    // 后端给的坐标只占中间一小块，这里按实际分布撑满画布。
    function normalizer(values) {
        const lo = Math.min(...values);
        const hi = Math.max(...values);
        const mid = (lo + hi) / 2;
        const half = Math.max(0.15, (hi - lo) / 2);
        return function (value) { return (value - mid) / half; };
    }

    function isDarkTheme() {
        return document.documentElement.getAttribute('data-theme') === 'dark';
    }

    function hexToRgba(hex, alpha) {
        const clean = hex.replace('#', '');
        const num = parseInt(clean, 16);
        const r = (num >> 16) & 255;
        const g = (num >> 8) & 255;
        const b = num & 255;
        return 'rgba(' + r + ',' + g + ',' + b + ',' + alpha + ')';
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

    function mount(hostEl, data, opts) {
        if (!hostEl || !data) return;
        const options = opts || {};
        hostEl.textContent = '';

        // Cold-start honest progress view when < min_required embedded entries
        if (!data.ready) {
            const cur = Number(data.embedded_count || 0);
            const need = Number(data.min_required || 15);
            const pct = Math.max(4, Math.min(100, Math.round((cur / Math.max(1, need)) * 100)));

            const wrap = document.createElement('div');
            wrap.className = 'starmap-coldstart';
            const title = document.createElement('div');
            title.className = 'starmap-coldstart-title';
            title.textContent = tr(
                'memory.starMapColdStartTitle',
                '正在点亮你们的记忆星图（已点亮 {{cur}} / {{need}} 颗星）',
                { cur: cur, need: need }
            );
            const desc = document.createElement('p');
            desc.className = 'starmap-coldstart-desc';
            desc.textContent = tr(
                'memory.starMapColdStartDesc',
                '等日常对话再沉淀几段珍贵记忆，这里就会自然汇聚成一片属于你们的主题星云。'
            );
            const bar = document.createElement('div');
            bar.className = 'starmap-progress-track';
            const fill = document.createElement('div');
            fill.className = 'starmap-progress-fill';
            fill.style.width = pct + '%';
            bar.appendChild(fill);

            wrap.appendChild(title);
            wrap.appendChild(bar);
            wrap.appendChild(desc);
            hostEl.appendChild(wrap);
            return;
        }

        const points = Array.isArray(data.points) ? data.points : [];
        const clusters = Array.isArray(data.clusters) ? data.clusters : [];
        const pointByUid = {};
        points.forEach(function (p) { pointByUid[p.uid] = p; });
        const normX = normalizer(points.length ? points.map(function (p) { return Number(p.x) || 0; }) : [0]);
        const normY = normalizer(points.length ? points.map(function (p) { return Number(p.y) || 0; }) : [0]);
        const clusterById = {};
        clusters.forEach(function (c) { clusterById[c.id] = c; });

        const layout = document.createElement('div');
        layout.className = 'starmap-layout';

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

        const controls = document.createElement('div');
        controls.className = 'starmap-canvas-controls';
        const resetBtn = document.createElement('button');
        resetBtn.type = 'button';
        resetBtn.className = 'memory-pill-btn is-sm';
        resetBtn.textContent = tr('memory.starMapResetView', '重置视角');
        controls.appendChild(resetBtn);
        stage.appendChild(controls);

        const detail = document.createElement('aside');
        detail.className = 'starmap-detail-card';

        layout.appendChild(stage);
        layout.appendChild(detail);
        hostEl.appendChild(layout);

        const legendItems = [];
        // Cluster legend pills below stage
        if (clusters.length) {
            const legend = document.createElement('div');
            legend.className = 'starmap-legend';
            clusters.forEach(function (c) {
                const pill = document.createElement('button');
                pill.type = 'button';
                pill.className = 'starmap-legend-pill';
                const dot = document.createElement('span');
                dot.className = 'starmap-legend-dot';
                legendItems.push({ pill: pill, dot: dot, clusterId: c.id });
                const txt = document.createElement('span');
                txt.textContent = c.label + ' (' + c.count + ')';
                pill.appendChild(dot);
                pill.appendChild(txt);
                pill.addEventListener('click', function () {
                    const medoid = pointByUid[c.medoid_uid] || points.find(function (p) { return p.cluster_id === c.id; });
                    if (medoid) {
                        selectPoint(medoid);
                    }
                });
                legend.appendChild(pill);
            });
            hostEl.appendChild(legend);
        }

        // Camera state. A re-render hands the previous view back in, so a panel
        // refresh does not undo what the user was looking at.
        const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
        const previousView = options.view && pointByUid[options.view.selectedUid] ? options.view : null;
        let selectedUid = previousView ? previousView.selectedUid : null;
        let focused = Boolean(previousView && previousView.focused);
        let scale = previousView ? previousView.scale : 1.0;
        let offsetX = previousView ? previousView.offsetX : 0;
        let offsetY = previousView ? previousView.offsetY : 0;
        const focus = { x: 0, y: 0, t: 0 };
        if (focused) Object.assign(focus, focusOf(pointByUid[selectedUid]));
        let cameraFrame = null;
        let hoveredUid = null;
        let isDragging = false;
        let dragMoved = false;
        let dragStartX = 0;
        let dragStartY = 0;
        let dragOrigOffsetX = 0;
        let dragOrigOffsetY = 0;

        function focusOf(point) {
            return { x: normX(point.x), y: normY(point.y), t: 1 };
        }

        function worldToStage(wx, wy, w, h, at) {
            return [
                focusAxis(normX(wx), at.x, at.t) * Math.max(40, w / 2 - STAGE_PAD_X),
                focusAxis(normY(wy), at.y, at.t) * Math.max(40, h / 2 - STAGE_PAD_Y),
            ];
        }

        function worldToScreen(wx, wy, w, h) {
            const pos = worldToStage(wx, wy, w, h, focus);
            return [(w / 2) + offsetX + pos[0] * scale, (h / 2) + offsetY + pos[1] * scale];
        }

        function stageSize() {
            const rect = stage.getBoundingClientRect();
            return [Math.max(300, Math.round(rect.width || 560)), Math.max(260, Math.round(rect.height || 300))];
        }

        function colorForCluster(cid) {
            const dark = isDarkTheme();
            if (cid < 0) return dark ? '#64748b' : '#94a3b8';
            const pal = dark ? PALETTE_DARK : PALETTE_LIGHT;
            return pal[cid % pal.length];
        }

        function draw() {
            const [w, h] = stageSize();
            const dpr = Math.min(window.devicePixelRatio || 1, 2);

            if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
                canvas.width = Math.round(w * dpr);
                canvas.height = Math.round(h * dpr);
                canvas.style.width = w + 'px';
                canvas.style.height = h + 'px';
            }

            const ctx = canvas.getContext('2d');
            if (!ctx) return;
            ctx.save();
            ctx.scale(dpr, dpr);

            const dark = isDarkTheme();
            const selectedCluster = selectedUid ? pointByUid[selectedUid].cluster_id : null;
            legendItems.forEach(function (item) {
                item.dot.style.background = colorForCluster(item.clusterId);
                item.pill.setAttribute('aria-pressed', String(item.clusterId === selectedCluster));
            });
            // Soft sky background gradient
            const bg = ctx.createRadialGradient(w * 0.5, h * 0.45, 20, w * 0.5, h * 0.5, Math.max(w, h) * 0.75);
            if (dark) {
                bg.addColorStop(0, '#162436');
                bg.addColorStop(1, '#0f1722');
            } else {
                bg.addColorStop(0, '#f4fbff');
                bg.addColorStop(1, '#e8f5fd');
            }
            ctx.fillStyle = bg;
            ctx.fillRect(0, 0, w, h);

            // Subtle ambient nebula halos per cluster, sized to the stars they hold
            const regions = clusters.map(function (c) {
                const stars = points.filter(function (p) { return p.cluster_id === c.id; })
                    .map(function (p) { return worldToScreen(p.x, p.y, w, h); });
                const pos = worldToScreen(c.cx, c.cy, w, h);
                const xs = stars.map(function (star) { return star[0]; }).concat(pos[0]);
                const ys = stars.map(function (star) { return star[1]; }).concat(pos[1]);
                return {
                    cluster: c,
                    x: (Math.min(...xs) + Math.max(...xs)) / 2,
                    y: (Math.min(...ys) + Math.max(...ys)) / 2,
                    rx: Math.max(48, (Math.max(...xs) - Math.min(...xs)) / 2 + 34),
                    ry: Math.max(48, (Math.max(...ys) - Math.min(...ys)) / 2 + 34),
                    top: Math.min(...ys),
                };
            });
            regions.forEach(function (region) {
                const col = colorForCluster(region.cluster.id);
                ctx.save();
                ctx.translate(region.x, region.y);
                ctx.scale(1, region.ry / region.rx);
                const halo = ctx.createRadialGradient(0, 0, 4, 0, 0, region.rx);
                halo.addColorStop(0, hexToRgba(col, dark ? 0.22 : 0.24));
                halo.addColorStop(1, hexToRgba(col, 0.0));
                ctx.fillStyle = halo;
                ctx.beginPath();
                ctx.arc(0, 0, region.rx, 0, Math.PI * 2);
                ctx.fill();
                ctx.restore();
            });

            // Highlight neighbor links for selected or hovered star
            const focusUid = hoveredUid || selectedUid;
            const focusPoint = focusUid ? pointByUid[focusUid] : null;
            const neighborSet = {};
            if (focusPoint && Array.isArray(focusPoint.neighbors)) {
                const p1 = worldToScreen(focusPoint.x, focusPoint.y, w, h);
                focusPoint.neighbors.forEach(function (nUid) {
                    const nb = pointByUid[nUid];
                    if (!nb) return;
                    neighborSet[nUid] = true;
                    const p2 = worldToScreen(nb.x, nb.y, w, h);
                    ctx.beginPath();
                    ctx.moveTo(p1[0], p1[1]);
                    ctx.lineTo(p2[0], p2[1]);
                    ctx.strokeStyle = dark ? 'rgba(125, 211, 252, 0.45)' : 'rgba(20, 126, 166, 0.35)';
                    ctx.lineWidth = 1.5;
                    ctx.stroke();
                });
            }

            // Draw stars
            points.forEach(function (p) {
                const pos = worldToScreen(p.x, p.y, w, h);
                const isSelected = p.uid === selectedUid;
                const isHovered = p.uid === hoveredUid;
                const isNeighbor = Boolean(neighborSet[p.uid]);
                const strength = Math.max(1, Math.min(3, Number(p.strength) || 1));
                const baseR = 2.9 + strength * 1.6;
                const r = isSelected ? baseR + 2.6 : (isHovered ? baseR + 1.8 : baseR);
                const col = colorForCluster(p.cluster_id);

                if (isSelected || p.user_pinned) {
                    ctx.beginPath();
                    ctx.arc(pos[0], pos[1], r + 4, 0, Math.PI * 2);
                    ctx.fillStyle = hexToRgba(col, isSelected ? 0.32 : 0.18);
                    ctx.fill();
                }

                ctx.beginPath();
                ctx.arc(pos[0], pos[1], r, 0, Math.PI * 2);
                ctx.fillStyle = col;
                ctx.globalAlpha = (focusPoint && !isSelected && !isHovered && !isNeighbor) ? 0.58 : 1.0;
                ctx.fill();
                ctx.globalAlpha = 1.0;

                if (isSelected || isHovered) {
                    ctx.lineWidth = 2;
                    ctx.strokeStyle = dark ? '#ffffff' : '#0f172a';
                    ctx.stroke();
                }
            });

            // Draw cluster theme pills above each cluster, clear of its stars
            ctx.font = '600 12px "Segoe UI", "Noto Sans SC", sans-serif';
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            regions.forEach(function (region) {
                const c = region.cluster;
                const label = c.label || '';
                if (!label) return;
                const tw = ctx.measureText(label).width;
                const pw = tw + 14;
                const ph = 22;
                const rx = Math.max(4, Math.min(w - pw - 4, region.x - pw / 2));
                const ry = Math.max(4, Math.min(h - ph - 4, region.top - ph - 14));

                ctx.fillStyle = dark ? 'rgba(15, 23, 34, 0.82)' : 'rgba(255, 255, 255, 0.88)';
                ctx.strokeStyle = hexToRgba(colorForCluster(c.id), 0.7);
                ctx.lineWidth = 1;
                ctx.beginPath();
                if (typeof ctx.roundRect === 'function') {
                    ctx.roundRect(rx, ry, pw, ph, 11);
                } else {
                    ctx.rect(rx, ry, pw, ph);
                }
                ctx.fill();
                ctx.stroke();

                ctx.fillStyle = dark ? '#e2f2ff' : '#134e6f';
                ctx.fillText(label, rx + pw / 2, ry + ph / 2);
            });

            ctx.restore();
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

        function renderDetail(point) {
            detail.textContent = '';
            if (!point) {
                const empty = document.createElement('div');
                empty.className = 'starmap-detail-empty';
                empty.textContent = tr('memory.starMapClickHint', '点击任意一颗星，查看背后的记忆与相连片段');
                detail.appendChild(empty);
                return;
            }

            const cluster = clusterById[point.cluster_id];
            const head = document.createElement('div');
            head.className = 'memory-entry-badges';
            if (cluster) {
                const tag = document.createElement('span');
                tag.className = 'memory-mini-badge is-accent';
                tag.textContent = cluster.label;
                head.appendChild(tag);
            }
            const stars = document.createElement('span');
            stars.className = 'memory-mini-badge';
            stars.textContent = '★'.repeat(Math.max(1, Math.min(3, Number(point.strength || 1))));
            head.appendChild(stars);
            detail.appendChild(head);

            const body = document.createElement('p');
            body.className = 'starmap-detail-text';
            body.textContent = point.text;
            detail.appendChild(body);

            if (point.created_at) {
                const meta = document.createElement('div');
                meta.className = 'imprint-note-meta';
                meta.textContent = String(point.created_at).slice(0, 10);
                detail.appendChild(meta);
            }

            // Related stars jump links
            const neighbors = (point.neighbors || [])
                .map(function (uid) { return pointByUid[uid]; })
                .filter(Boolean);
            if (neighbors.length) {
                const relTitle = document.createElement('div');
                relTitle.className = 'starmap-rel-title';
                relTitle.textContent = tr('memory.starMapRelatedStars', '与之相连的记忆');
                detail.appendChild(relTitle);

                const relList = document.createElement('div');
                relList.className = 'starmap-rel-list';
                neighbors.slice(0, 3).forEach(function (nb) {
                    const btn = document.createElement('button');
                    btn.type = 'button';
                    btn.className = 'starmap-rel-item';
                    btn.textContent = nb.text.length > 34 ? nb.text.slice(0, 34) + '...' : nb.text;
                    btn.addEventListener('click', function () { selectPoint(nb); });
                    relList.appendChild(btn);
                });
                detail.appendChild(relList);
            }

            const actions = document.createElement('div');
            actions.className = 'memory-card-actions';

            if (typeof options.onTrace === 'function') {
                const traceBtn = document.createElement('button');
                traceBtn.type = 'button';
                traceBtn.className = 'memory-pill-btn is-sm';
                traceBtn.textContent = tr('memory.actionWhyRemember', '为什么这么记？');
                traceBtn.addEventListener('click', function () { options.onTrace(point); });
                actions.appendChild(traceBtn);
            }
            if (typeof options.onCorrect === 'function') {
                const fixBtn = document.createElement('button');
                fixBtn.type = 'button';
                fixBtn.className = 'memory-pill-btn is-primary is-sm';
                fixBtn.textContent = tr('memory.starMapGoCorrect', '去校准');
                fixBtn.addEventListener('click', function () { options.onCorrect(point, fixBtn); });
                actions.appendChild(fixBtn);
            }
            detail.appendChild(actions);
        }

        function selectPoint(point) {
            selectedUid = point.uid;
            hoveredUid = null;
            tooltip.hidden = true;
            renderDetail(point);
            focused = true;
            moveCamera(focusOf(point));
        }

        function stopCamera() {
            if (cameraFrame !== null) window.cancelAnimationFrame(cameraFrame);
            cameraFrame = null;
        }

        // Ease to ``target``. Framing the whole map again drops a drag offset;
        // a map the user zoomed into keeps its zoom and centres on the star.
        function moveCamera(target) {
            stopCamera();
            const from = { x: focus.x, y: focus.y, t: focus.t, offsetX: offsetX, offsetY: offsetY };
            let toX = 0;
            let toY = 0;
            if (target.t && scale > 1) {
                const [w, h] = stageSize();
                const star = pointByUid[selectedUid];
                const pos = worldToStage(star.x, star.y, w, h, target);
                toX = -pos[0] * scale;
                toY = -pos[1] * scale;
            }
            // Unfocusing keeps the old focus point and only fades its pull.
            const toFocusX = target.t ? target.x : from.x;
            const toFocusY = target.t ? target.y : from.y;
            const startedAt = performance.now();

            function frame(now) {
                const progress = reducedMotion.matches
                    ? 1
                    : Math.max(0, Math.min(1, (now - startedAt) / FOCUS_DURATION_MS));
                const eased = 1 - Math.pow(1 - progress, 3);
                focus.x = from.x + (toFocusX - from.x) * eased;
                focus.y = from.y + (toFocusY - from.y) * eased;
                focus.t = from.t + (target.t - from.t) * eased;
                offsetX = from.offsetX + (toX - from.offsetX) * eased;
                offsetY = from.offsetY + (toY - from.offsetY) * eased;
                draw();
                cameraFrame = progress < 1 ? window.requestAnimationFrame(frame) : null;
            }
            frame(startedAt);
        }

        // Mouse interactions
        canvas.addEventListener('pointerdown', function (ev) {
            stopCamera();
            isDragging = true;
            dragMoved = false;
            dragStartX = ev.clientX;
            dragStartY = ev.clientY;
            dragOrigOffsetX = offsetX;
            dragOrigOffsetY = offsetY;
            if (canvas.setPointerCapture) {
                try { canvas.setPointerCapture(ev.pointerId); } catch (_e) {}
            }
        });

        canvas.addEventListener('pointermove', function (ev) {
            if (isDragging) {
                const dx = ev.clientX - dragStartX;
                const dy = ev.clientY - dragStartY;
                if (Math.hypot(dx, dy) > 4) dragMoved = true;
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
                if (hit) {
                    selectPoint(hit);
                }
            }
        });

        canvas.addEventListener('pointerleave', function () {
            isDragging = false;
            hoveredUid = null;
            tooltip.hidden = true;
            draw();
        });

        canvas.addEventListener('wheel', function (ev) {
            ev.preventDefault();
            stopCamera();
            const factor = ev.deltaY < 0 ? 1.15 : 0.87;
            scale = Math.max(0.6, Math.min(3.5, scale * factor));
            draw();
        }, { passive: false });

        resetBtn.addEventListener('click', function () {
            scale = 1.0;
            focused = false;
            moveCamera({ x: 0, y: 0, t: 0 });
        });

        renderDetail(selectedUid ? pointByUid[selectedUid] : null);
        window.requestAnimationFrame(draw);

        let ro = null;
        if (typeof ResizeObserver !== 'undefined') {
            ro = new ResizeObserver(function () { draw(); });
            ro.observe(stage);
        }
        const themeObserver = new MutationObserver(draw);
        themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

        return function unmount() {
            stopCamera();
            themeObserver.disconnect();
            if (ro) {
                ro.disconnect();
                ro = null;
            }
            return {
                selectedUid: selectedUid, focused: focused, scale: scale, offsetX: offsetX, offsetY: offsetY,
            };
        };
    }

    window.nekoMemoryStarMap = {
        mount: mount,
    };
})();
