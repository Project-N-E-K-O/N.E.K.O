(function () {
    'use strict';

    const SVG_NS = 'http://www.w3.org/2000/svg';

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

    function svgEl(tag, attrs, text) {
        const node = document.createElementNS(SVG_NS, tag);
        if (attrs) {
            Object.keys(attrs).forEach(function (k) {
                if (attrs[k] !== null && attrs[k] !== undefined) {
                    node.setAttribute(k, String(attrs[k]));
                }
            });
        }
        if (text !== undefined && text !== null) {
            node.textContent = String(text);
        }
        return node;
    }

    function computeConnectedSet(startId, edges) {
        const connectedNodes = new Set([startId]);
        const connectedEdges = new Set();

        // Traverse upstream (target === cur) and downstream (source === cur) separately
        const upQueue = [startId];
        const upVisited = new Set([startId]);
        while (upQueue.length) {
            const cur = upQueue.shift();
            edges.forEach(function (e, idx) {
                if (e.target === cur) {
                    connectedEdges.add(idx);
                    connectedNodes.add(e.source);
                    if (!upVisited.has(e.source)) {
                        upVisited.add(e.source);
                        upQueue.push(e.source);
                    }
                }
            });
        }

        const downQueue = [startId];
        const downVisited = new Set([startId]);
        while (downQueue.length) {
            const cur = downQueue.shift();
            edges.forEach(function (e, idx) {
                if (e.source === cur) {
                    connectedEdges.add(idx);
                    connectedNodes.add(e.target);
                    if (!downVisited.has(e.target)) {
                        downVisited.add(e.target);
                        downQueue.push(e.target);
                    }
                }
            });
        }

        return { nodes: connectedNodes, edges: connectedEdges };
    }

    function truncateLabel(str, maxChars) {
        const clean = String(str || '').replace(/\s+/g, ' ').trim();
        if (clean.length <= maxChars) return clean;
        return clean.slice(0, maxChars - 1) + '…';
    }

    function mount(container, graphData, callbacks) {
        if (!container) return;
        container.textContent = '';

        const cb = callbacks || {};
        const lanes = (graphData && Array.isArray(graphData.lanes))
            ? graphData.lanes
            : ['message', 'recent_memo', 'fact', 'reflection', 'persona_entry'];
        const nodes = (graphData && Array.isArray(graphData.nodes)) ? graphData.nodes : [];
        const edges = (graphData && Array.isArray(graphData.edges)) ? graphData.edges : [];

        if (!nodes.length) {
            const empty = document.createElement('p');
            empty.className = 'memory-dag-empty';
            empty.textContent = tr('memory.dagEmpty', '当前暂无可绘制的记忆因果节点。');
            container.appendChild(empty);
            return;
        }

        // 数据里用内部的叫法写「谁的」，画出来写「你」和她的名字；别的照原样
        const you = tr('memory.history.speakerUser', '你');
        const whoLabels = { master: you, user: you, human: you };
        const her = String((graphData && graphData.character_name) || '').trim();
        if (her) ['neko', 'ai', 'assistant'].forEach(function (name) { whoLabels[name] = her; });

        // 小字那一行：谁的 · 什么状态。原始对话的状态就是谁说的，不重复写
        function nodeMeta(node) {
            const entity = String(node.entity || '');
            const status = node.status === entity ? '' : String(node.status || '');
            const who = Object.hasOwn(whoLabels, entity) ? whoLabels[entity] : entity;
            return [who && truncateLabel(who, 10), status].filter(Boolean).join(' · ');
        }

        const laneLabels = {
            message: tr('memory.dagLane_message', '原始对话'),
            recent_memo: tr('memory.dagLane_recent_memo', '近期摘要'),
            fact: tr('memory.dagLane_fact', '提取事实'),
            reflection: tr('memory.dagLane_reflection', '归纳反思'),
            persona_entry: tr('memory.dagLane_persona_entry', '长期人设'),
        };

        const nodesByLane = {};
        lanes.forEach(function (lane) { nodesByLane[lane] = []; });
        nodes.forEach(function (n) {
            if (nodesByLane[n.lane]) {
                nodesByLane[n.lane].push(n);
            }
        });

        const maxRows = Math.max(
            2,
            lanes.reduce(function (acc, l) { return Math.max(acc, nodesByLane[l].length); }, 0)
        );
        const colW = 196;
        const colGap = 24;
        const padX = 16;
        const headerH = 34;
        const cardH = 44;
        const rowGap = 10;
        const svgW = padX * 2 + lanes.length * colW + (lanes.length - 1) * colGap;
        const svgH = headerH + 16 + maxRows * (cardH + rowGap) + 12;

        const posById = {};
        lanes.forEach(function (lane, colIdx) {
            const x = padX + colIdx * (colW + colGap);
            nodesByLane[lane].forEach(function (n, rowIdx) {
                const y = headerH + 10 + rowIdx * (cardH + rowGap);
                posById[n.id] = { x: x, y: y, cx: x + colW / 2, cy: y + cardH / 2, node: n };
            });
        });

        let selectedId = null;

        const scrollWrap = document.createElement('div');
        scrollWrap.className = 'memory-dag-scroll';

        const inspector = document.createElement('div');
        inspector.className = 'memory-dag-inspector';

        function nodeDisplayLabel(n) {
            if (!n) return '';
            if (n.label) return n.label;
            if (n.archived) return tr('memory.badgeArchived', '已归档');
            return n.raw_id || n.id || '';
        }

        function renderSvg() {
            scrollWrap.textContent = '';
            const svg = svgEl('svg', {
                class: 'memory-dag-svg',
                viewBox: '0 0 ' + svgW + ' ' + svgH,
                width: svgW,
                height: svgH,
                role: 'img',
                'aria-label': tr('memory.dagAriaLabel', '五泳道记忆因果图'),
            });

            const activeSet = selectedId ? computeConnectedSet(selectedId, edges) : null;

            // Lane headers & column backdrops
            lanes.forEach(function (lane, colIdx) {
                const x = padX + colIdx * (colW + colGap);
                svg.appendChild(svgEl('rect', {
                    x: x - 4,
                    y: 4,
                    width: colW + 8,
                    height: svgH - 8,
                    rx: 10,
                    class: 'memory-dag-lane-bg',
                }));
                svg.appendChild(svgEl('text', {
                    x: x + colW / 2,
                    y: 23,
                    'text-anchor': 'middle',
                    class: 'memory-dag-lane-title',
                }, (laneLabels[lane] || lane) + ' (' + nodesByLane[lane].length + ')'));
            });

            // Edges layer
            const edgeLayer = svgEl('g', { class: 'memory-dag-edges' });
            edges.forEach(function (e, idx) {
                const from = posById[e.source];
                const to = posById[e.target];
                if (!from || !to) return;
                const x1 = from.x + colW;
                const y1 = from.cy;
                const x2 = to.x;
                const y2 = to.cy;
                const midX = (x1 + x2) / 2;
                const d = 'M ' + x1 + ' ' + y1 + ' C ' + midX + ' ' + y1 + ', ' + midX + ' ' + y2 + ', ' + x2 + ' ' + y2;
                let cls = 'memory-dag-edge';
                if (e.inferred) cls += ' is-inferred';
                if (activeSet) {
                    cls += activeSet.edges.has(idx) ? ' is-active' : ' is-dimmed';
                }
                edgeLayer.appendChild(svgEl('path', { d: d, class: cls }));
            });
            svg.appendChild(edgeLayer);

            // Nodes layer
            const nodeLayer = svgEl('g', { class: 'memory-dag-nodes' });
            nodes.forEach(function (n) {
                const pos = posById[n.id];
                if (!pos) return;
                const isSelected = selectedId === n.id;
                const isDimmed = Boolean(activeSet && !activeSet.nodes.has(n.id));
                const displayLabel = nodeDisplayLabel(n);
                const g = svgEl('g', {
                    class: 'memory-dag-node'
                        + (isSelected ? ' is-selected' : '')
                        + (isDimmed ? ' is-dimmed' : ''),
                    tabindex: '0',
                    role: 'button',
                    'aria-label': displayLabel || n.id,
                    'data-dag-node-id': n.id,
                });
                g.appendChild(svgEl('rect', {
                    x: pos.x,
                    y: pos.y,
                    width: colW,
                    height: cardH,
                    rx: 8,
                    class: 'memory-dag-node-rect',
                }));
                g.appendChild(svgEl('rect', {
                    x: pos.x,
                    y: pos.y,
                    width: 4,
                    height: cardH,
                    rx: 2,
                    // 颜色归样式表：越往右（越接近她记住的）越深
                    class: 'memory-dag-node-mark',
                    'data-dag-lane': n.lane,
                }));
                g.appendChild(svgEl('text', {
                    x: pos.x + 12,
                    y: pos.y + 18,
                    class: 'memory-dag-node-text',
                }, truncateLabel(displayLabel, 14)));
                g.appendChild(svgEl('text', {
                    x: pos.x + 12,
                    y: pos.y + 34,
                    class: 'memory-dag-node-meta',
                }, nodeMeta(n)));

                function onSelect(restoreFocus) {
                    const targetId = n.id;
                    selectedId = (selectedId === targetId) ? null : targetId;
                    renderSvg();
                    renderInspector();
                    if (restoreFocus) {
                        const nextEl = scrollWrap.querySelector(
                            '[data-dag-node-id="' + targetId.replace(/"/g, '\\"') + '"]'
                        );
                        if (nextEl && typeof nextEl.focus === 'function') {
                            nextEl.focus();
                        }
                    }
                }
                g.addEventListener('click', function () { onSelect(false); });
                g.addEventListener('keydown', function (ev) {
                    if (ev.key === 'Enter' || ev.key === ' ') {
                        ev.preventDefault();
                        onSelect(true);
                    }
                });
                nodeLayer.appendChild(g);
            });
            svg.appendChild(nodeLayer);
            scrollWrap.appendChild(svg);
        }

        function renderInspector() {
            inspector.textContent = '';
            const chosen = selectedId && posById[selectedId] ? posById[selectedId].node : null;
            if (!chosen) {
                const hint = document.createElement('p');
                hint.className = 'memory-panel-hint';
                hint.textContent = tr(
                    'memory.dagSelectHint',
                    '点一个节点，亮出它的来龙去脉（共 {{nodes}} 个节点 · {{edges}} 条线）',
                    { nodes: nodes.length, edges: edges.length }
                );
                inspector.appendChild(hint);
                return;
            }
            // 点中的那一个：它在哪一列、写的是什么，右端是去看它来由的入口
            const kind = document.createElement('span');
            kind.className = 'memory-panel-note memory-dag-inspector-kind';
            kind.textContent = laneLabels[chosen.lane] || chosen.lane;
            const chosenLabel = nodeDisplayLabel(chosen);
            const text = document.createElement('p');
            text.className = 'memory-dag-inspector-text nk-voice';
            text.textContent = chosenLabel;
            inspector.append(kind, text);

            if (
                (chosen.kind === 'persona' || chosen.kind === 'reflection' || chosen.kind === 'fact')
                && typeof cb.onTrace === 'function'
            ) {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'nk-btn nk-btn--secondary nk-btn--sm';
                const label = document.createElement('span');
                label.textContent = tr('memory.actionWhyRemember', '为什么这么记？');
                btn.appendChild(label);
                btn.addEventListener('click', function () {
                    cb.onTrace({ kind: chosen.kind, id: chosen.raw_id, text: chosenLabel });
                });
                inspector.appendChild(btn);
            }
        }

        renderSvg();
        renderInspector();
        container.appendChild(scrollWrap);
        container.appendChild(inspector);
    }

    window.nekoMemoryDag = { mount: mount };
})();
