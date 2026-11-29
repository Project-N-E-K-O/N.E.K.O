(function () {
    'use strict';

    const FOCUS_SCALE = 1.8;
    const FOCUS_DURATION_MS = 320;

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
        let closeLineage = null;
        detail.addEventListener('keydown', function (ev) {
            if (ev.key === 'Escape' && closeLineage) {
                ev.stopPropagation();
                closeLineage();
            }
        });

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
        let isDragging = false;
        let dragMoved = false;
        let dragStartX = 0;
        let dragStartY = 0;
        let dragOrigOffsetX = 0;
        let dragOrigOffsetY = 0;

        function projectionRadius(w, h) {
            return Math.max(40, Math.min(w, h) / 2 - 42);
        }

        function worldToScreen(wx, wy, w, h) {
            const r = projectionRadius(w, h);
            return [
                (w / 2) + offsetX + (wx * r * scale),
                (h / 2) + offsetY + (wy * r * scale),
            ];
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

            // Draw a sparse set of short links behind the active memory's connections.
            ambientEdges.forEach(function ([point, neighbor], index) {
                if (index % ambientEdgeStep !== 0 || point.uid === focusUid || neighbor.uid === focusUid) return;
                strokeLink(ctx, worldToScreen(point.x, point.y, w, h), worldToScreen(neighbor.x, neighbor.y, w, h),
                    hexToRgba(colorForCluster(point.cluster_id, dark), dark ? 0.24 : 0.26), 0.85);
            });

            const neighborSet = new Set();
            if (focusPoint && Array.isArray(focusPoint.neighbors)) {
                const p1 = worldToScreen(focusPoint.x, focusPoint.y, w, h);
                focusPoint.neighbors.forEach(function (nUid) {
                    const nb = pointByUid[nUid];
                    if (!nb || nUid === focusUid || neighborSet.has(nUid)) return;
                    neighborSet.add(nUid);
                    const p2 = worldToScreen(nb.x, nb.y, w, h);
                    const fromColor = colorForCluster(focusPoint.cluster_id, dark);
                    const toColor = colorForCluster(nb.cluster_id, dark);
                    let stroke = hexToRgba(fromColor, 0.74);
                    if (fromColor !== toColor) {
                        stroke = ctx.createLinearGradient(p1[0], p1[1], p2[0], p2[1]);
                        stroke.addColorStop(0, hexToRgba(fromColor, 0.78));
                        stroke.addColorStop(1, hexToRgba(toColor, 0.62));
                    }
                    strokeLink(ctx, p1, p2, stroke, 1.35);
                });
            }

            // Draw stars
            points.forEach(function (p) {
                const pos = worldToScreen(p.x, p.y, w, h);
                const isSelected = p.uid === selectedUid;
                const isHovered = p.uid === hoveredUid;
                const strength = Math.max(1, Math.min(3, Number(p.strength) || 1));
                const baseR = 1.7 + strength * 0.55;
                const r = isSelected ? baseR + 1.65 : (isHovered ? baseR + 1 : baseR);
                const col = colorForCluster(p.cluster_id, dark);
                const dimmed = focusPoint && !isSelected && !isHovered && !neighborSet.has(p.uid);

                ctx.beginPath();
                ctx.arc(pos[0], pos[1], r, 0, Math.PI * 2);
                ctx.fillStyle = hexToRgba(col, dimmed ? 0.60 : 0.98);
                ctx.fill();

                if (isSelected || isHovered || p.user_pinned) {
                    ctx.beginPath();
                    ctx.arc(pos[0], pos[1], r + (isSelected ? 3.5 : 2.4), 0, Math.PI * 2);
                    ctx.lineWidth = isSelected ? 1.35 : 0.85;
                    ctx.strokeStyle = hexToRgba(col, isSelected ? 0.90 : (isHovered ? 0.68 : 0.40));
                    ctx.stroke();
                }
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

        function showLineage(point, summaryBody, trigger, focus = true) {
            const summary = Array.from(detail.children);
            const scrollTop = summaryBody.scrollTop;
            const header = document.createElement('header');
            header.className = 'starmap-lineage-header';
            const back = document.createElement('button');
            back.type = 'button';
            back.className = 'memory-pill-btn is-sm starmap-lineage-back';
            back.textContent = tr('common.back', '返回');
            const heading = document.createElement('h4');
            heading.textContent = tr('memory.lineageDrawerTitle', '为什么 TA 会这么记？');
            header.append(back, heading);

            const story = document.createElement('div');
            story.className = 'starmap-detail-body starmap-lineage-story';
            story.tabIndex = 0;
            story.setAttribute('aria-label', heading.textContent);
            closeLineage = function () {
                closeLineage = null;
                detail.replaceChildren(...summary);
                summaryBody.scrollTop = scrollTop;
                trigger.focus({ preventScroll: true });
            };
            back.addEventListener('click', closeLineage);
            detail.replaceChildren(header, story);
            if (focus) back.focus({ preventScroll: true });
            options.onTrace(point, story);
        }

        function renderDetail(point, restoreView = null) {
            closeLineage = null;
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
            let traceBtn = null;

            if (point.id && typeof options.onTrace === 'function') {
                traceBtn = document.createElement('button');
                traceBtn.type = 'button';
                traceBtn.className = 'memory-pill-btn is-sm';
                traceBtn.textContent = tr('memory.actionWhyRemember', '为什么这么记？');
                traceBtn.addEventListener('click', function () { showLineage(point, body, traceBtn); });
                actions.appendChild(traceBtn);
            }
            if (typeof options.onCorrect === 'function') {
                const fixBtn = document.createElement('button');
                fixBtn.type = 'button';
                fixBtn.className = 'memory-pill-btn is-primary is-sm';
                fixBtn.textContent = tr('memory.starMapGoCorrect', '去校准');
                fixBtn.setAttribute('aria-haspopup', 'dialog');
                fixBtn.addEventListener('click', function () { options.onCorrect(point, fixBtn); });
                actions.appendChild(fixBtn);
            }
            detail.appendChild(actions);
            if (traceBtn && restoreView?.lineageOpen) {
                showLineage(point, body, traceBtn, restoreView.focusLineage);
            }
        }

        function selectPoint(point) {
            hoveredUid = null;
            tooltip.hidden = true;
            canvas.style.cursor = 'grab';
            selectedUid = point ? point.uid : null;
            renderDetail(point);
            if (point) focusCameraOn(point);
            else draw();
        }

        function stopCameraAnimation() {
            if (cameraFrame !== null) {
                window.cancelAnimationFrame(cameraFrame);
                cameraFrame = null;
            }
        }

        function focusCameraOn(point) {
            stopCameraAnimation();
            const startScale = scale;
            const startX = offsetX;
            const startY = offsetY;
            const targetScale = Math.max(startScale, FOCUS_SCALE);
            const startedAt = performance.now();

            function frame(now) {
                const progress = reducedMotion.matches
                    ? 1
                    : Math.max(0, Math.min(1, (now - startedAt) / FOCUS_DURATION_MS));
                const eased = 1 - (1 - progress) ** 3;
                const { w, h } = viewportSize();
                const targetRadius = projectionRadius(w, h) * targetScale;
                scale = startScale + (targetScale - startScale) * eased;
                offsetX = startX + (-point.x * targetRadius - startX) * eased;
                offsetY = startY + (-point.y * targetRadius - startY) * eased;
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
            stopCameraAnimation();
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
            const factor = ev.deltaY < 0 ? 1.15 : 0.87;
            scale = Math.max(0.6, Math.min(3.5, scale * factor));
            draw();
        }, { passive: false });

        resetBtn.addEventListener('click', function () {
            stopCameraAnimation();
            scale = 1.0;
            offsetX = 0;
            offsetY = 0;
            draw();
        });

        const selectedPoint = pointByUid[selectedUid] || null;
        renderDetail(selectedPoint, previousView);
        if (previousView?.resumeFocus) focusCameraOn(selectedPoint);
        else window.requestAnimationFrame(draw);

        let ro = null;
        if (typeof ResizeObserver !== 'undefined') {
            ro = new ResizeObserver(function () { draw(); });
            ro.observe(stage);
        }
        const themeObserver = new MutationObserver(draw);
        themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

        return function unmount() {
            const resumeFocus = cameraFrame !== null;
            stopCameraAnimation();
            themeObserver.disconnect();
            if (ro) {
                ro.disconnect();
                ro = null;
            }
            return {
                selectedUid, scale, offsetX, offsetY, resumeFocus,
                lineageOpen: Boolean(closeLineage),
                focusLineage: Boolean(closeLineage && detail.contains(document.activeElement)),
            };
        };
    }

    window.nekoMemoryStarMap = {
        mount: mount,
    };
})();
