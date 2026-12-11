(function () {
    'use strict';

    const FOCUS_SCALE = 1.4;
    const FOCUS_DURATION_MS = 320;
    // 画布四周留白：星点、星团名字和四边的渐隐都落在这一圈里。
    const STAGE_PAD_X = 56;
    const STAGE_PAD_Y = 46;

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

    function hexToRgba(hex, alpha) {
        const clean = hex.replace('#', '');
        const num = parseInt(clean, 16);
        const r = (num >> 16) & 255;
        const g = (num >> 8) & 255;
        const b = num & 255;
        return 'rgba(' + r + ',' + g + ',' + b + ',' + alpha + ')';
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
                '当更多日常对话沉淀成记忆，相近的回忆会在这里聚成星团。'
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

        mapColumn.appendChild(stage);
        layout.appendChild(mapColumn);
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
                legendItems.push({ button: pill, dot: dot, clusterId: c.id });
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
            mapColumn.appendChild(legend);
        }

        // Camera state
        const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
        const previousView = pointByUid[options.view?.selectedUid] ? options.view : null;
        let scale = previousView?.scale ?? 1.0;
        let offsetX = previousView?.offsetX ?? 0;
        let offsetY = previousView?.offsetY ?? 0;
        let cameraFrame = null;
        let hoveredUid = null;
        let selectedUid = previousView?.selectedUid ?? points[0]?.uid ?? null;
        // 首屏默认选中第一颗，但不算用户挑的：不放大，也不压暗别的星。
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

        function colorForCluster(cid, dark) {
            if (cid < 0) return dark ? '#64748b' : '#94a3b8';
            const pal = dark ? PALETTE_DARK : PALETTE_LIGHT;
            return pal[cid % pal.length] || (dark ? '#83d4fb' : '#277fae');
        }

        function viewportSize() {
            const rect = stage.getBoundingClientRect();
            return {
                w: Math.max(300, Math.round(rect.width || 560)),
                h: Math.max(260, Math.round(rect.height || 300)),
            };
        }

        function draw() {
            const { w, h } = viewportSize();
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
            ctx.clearRect(0, 0, w, h);
            ctx.lineCap = 'round';

            const dark = isDarkTheme();
            const focusUid = hoveredUid || selectedUid;
            const focusPoint = focusUid ? pointByUid[focusUid] : null;
            const selectedCluster = pointByUid[selectedUid]?.cluster_id;
            legendItems.forEach(function ({ button, dot, clusterId }) {
                dot.style.backgroundColor = colorForCluster(clusterId, dark);
                button.setAttribute('aria-pressed', String(clusterId === selectedCluster));
            });

            const screen = new Map(points.map(function (p) { return [p.uid, worldToScreen(p.x, p.y, w, h)]; }));

            drawClusterNames(ctx, screen, dark, w, h);

            // Draw a sparse set of short links behind the active memory's connections.
            ambientEdges.forEach(function ([point, neighbor], index) {
                if (index % ambientEdgeStep !== 0 || point.uid === focusUid || neighbor.uid === focusUid) return;
                const from = screen.get(point.uid);
                const to = screen.get(neighbor.uid);
                const color = colorForCluster(point.cluster_id, dark);
                strokeLink(ctx, from, to, linkGradient(ctx, from, to, color, color, dark ? 0.42 : 0.38), 1);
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

            // Draw stars
            points.forEach(function (p) {
                const pos = screen.get(p.uid);
                const isSelected = p.uid === selectedUid;
                const isHovered = p.uid === hoveredUid;
                const strength = Math.max(1, Math.min(3, Number(p.strength) || 1));
                const baseR = 1.4 + strength * 1.15;
                const r = isSelected ? baseR + 1.4 : (isHovered ? baseR + 0.8 : baseR);
                const col = colorForCluster(p.cluster_id, dark);
                const dimmed = focusPoint && (hoveredUid || picked)
                    && !isSelected && !isHovered && !neighborSet.has(p.uid);
                const alpha = dimmed ? 0.6 : 1;

                // 夜间是发光，日间是同色的浅晕；星级越高越亮。
                const glowR = r * (dark ? 4.2 : 3.2);
                const glow = ctx.createRadialGradient(pos[0], pos[1], r * 0.4, pos[0], pos[1], glowR);
                glow.addColorStop(0, hexToRgba(col, alpha * (0.2 + strength * 0.1)));
                glow.addColorStop(1, hexToRgba(col, 0));
                ctx.beginPath();
                ctx.arc(pos[0], pos[1], glowR, 0, Math.PI * 2);
                ctx.fillStyle = glow;
                ctx.fill();

                ctx.beginPath();
                ctx.arc(pos[0], pos[1], r, 0, Math.PI * 2);
                ctx.fillStyle = hexToRgba(col, alpha * 0.98);
                ctx.fill();

                if (isSelected || isHovered || p.user_pinned) {
                    ctx.beginPath();
                    ctx.arc(pos[0], pos[1], r + (isSelected ? 4.5 : 3), 0, Math.PI * 2);
                    ctx.lineWidth = isSelected ? 1.6 : 0.85;
                    ctx.strokeStyle = hexToRgba(col, isSelected ? 0.95 : (isHovered ? 0.68 : 0.4) * alpha);
                    ctx.stroke();
                }
            });

            ctx.restore();
        }

        // A quiet name by each cluster, gone once the user zooms in. Placed in the
        // middle, or just outside when stars already sit there.
        function drawClusterNames(ctx, screen, dark, w, h) {
            const alpha = Math.max(0, Math.min(1, 1 - (scale - 1) / 0.35));
            if (!alpha) return;
            const spots = Array.from(screen.values());
            ctx.font = '600 12px "Segoe UI", "Noto Sans SC", sans-serif';
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            clusters.forEach(function (c) {
                const members = points.filter(function (p) { return p.cluster_id === c.id; })
                    .map(function (p) { return screen.get(p.uid); });
                const inView = members.some(function (pos) {
                    return pos[0] > 0 && pos[0] < w && pos[1] > 0 && pos[1] < h;
                });
                if (!c.label || !inView) return;
                const xs = members.map(function (pos) { return pos[0]; });
                const ys = members.map(function (pos) { return pos[1]; });
                const half = ctx.measureText(c.label).width / 2;
                const x = Math.max(half + 10, Math.min(w - half - 10, (Math.min(...xs) + Math.max(...xs)) / 2));
                const middle = (Math.min(...ys) + Math.max(...ys)) / 2;
                const clear = function (y) {
                    return !spots.some(function (pos) {
                        return Math.abs(pos[0] - x) < half + 12 && Math.abs(pos[1] - y) < 20;
                    });
                };
                const y = [middle, Math.min(...ys) - 26, Math.max(...ys) + 26].find(clear) ?? Math.min(...ys) - 26;
                ctx.fillStyle = hexToRgba(colorForCluster(c.id, dark), alpha * 0.9);
                ctx.fillText(c.label, x, Math.max(14, Math.min(h - 14, y)));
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

            const body = document.createElement('div');
            body.className = 'starmap-detail-body';
            body.tabIndex = 0;
            const text = document.createElement('p');
            text.className = 'starmap-detail-text';
            text.textContent = point.text;
            body.appendChild(text);
            detail.appendChild(body);

            if (point.created_at) {
                const meta = document.createElement('div');
                meta.className = 'imprint-note-meta';
                meta.textContent = String(point.created_at).slice(0, 10);
                body.appendChild(meta);
            }

            // Related stars jump links
            const neighbors = (point.neighbors || [])
                .map(function (uid) { return pointByUid[uid]; })
                .filter(Boolean);
            if (neighbors.length) {
                const relTitle = document.createElement('div');
                relTitle.className = 'starmap-rel-title';
                relTitle.textContent = tr('memory.starMapRelatedStars', '与之相连的记忆');
                body.appendChild(relTitle);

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
                body.appendChild(relList);
            }

            const actions = document.createElement('div');
            actions.className = 'memory-card-actions';

            if (point.id && typeof options.onTrace === 'function') {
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
                fixBtn.addEventListener('click', function () { options.onCorrect(point); });
                actions.appendChild(fixBtn);
            }
            detail.appendChild(actions);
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
        }

        // Where the camera goes for a star: towards it, but only as far as its
        // whole cluster stays on the canvas.
        function cameraFor(point, w, h) {
            const roomX = Math.max(40, w / 2 - STAGE_PAD_X);
            const roomY = Math.max(40, h / 2 - STAGE_PAD_Y);
            const family = point.cluster_id < 0 ? [point]
                : points.filter(function (p) { return p.cluster_id === point.cluster_id; });
            const stars = family.map(function (p) { return worldToStage(p, w, h); });
            const star = worldToStage(point, w, h);
            const target = { scale: FOCUS_SCALE };
            const span = [0, 1].map(function (axis) {
                const values = stars.map(function (pos) { return pos[axis]; });
                return [Math.min(...values), Math.max(...values)];
            });
            [roomX, roomY].forEach(function (room, axis) {
                const size = span[axis][1] - span[axis][0];
                if (size > 0) target.scale = Math.min(target.scale, (room * 2) / size);
            });
            target.scale = Math.max(1, target.scale);
            [roomX, roomY].forEach(function (room, axis) {
                const low = -room - span[axis][0] * target.scale;
                const high = room - span[axis][1] * target.scale;
                target[axis ? 'y' : 'x'] = Math.max(Math.min(low, high), Math.min(Math.max(low, high), -star[axis] * target.scale));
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
                draw();
                cameraFrame = progress < 1 ? window.requestAnimationFrame(frame) : null;
            }

            if (reducedMotion.matches) {
                frame(startedAt);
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
                    dragOrigOffsetX = offsetX - dx;
                    dragOrigOffsetY = offsetY - dy;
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

        canvas.addEventListener('wheel', function (ev) {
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

        return function unmount() {
            stopCameraAnimation();
            themeObserver.disconnect();
            if (ro) {
                ro.disconnect();
                ro = null;
            }
            return {
                selectedUid, picked, tracking, scale, offsetX, offsetY,
            };
        };
    }

    window.nekoMemoryStarMap = {
        mount: mount,
    };
})();
