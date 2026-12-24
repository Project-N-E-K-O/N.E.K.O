/* Idle material snapshots, cancellable fades and opacity restoration. */
(function (root) {
    'use strict';

    function createModelManagerIdleMaterialFade({
        window = root, getVrmManager,
    }) {
        const _idleFadeState = { vrm: null, mmd: null };

        // ═══════════════════ 待机动作视觉渐隐渐显 ═══════════════════
        // 每个材质保存 {mat, origOpacity, origTransparent}，tween 期间临时翻 transparent=true
        // 让 opacity 真正生效；结束在 alpha=1 时还原 transparent，避免 MToon/MMDToonShader
        // 长期开 transparent 后的 z-sort 混乱。按 scene root uuid 验证材质身份，模型换装时
        // 旧快照自动作废（避免 setOpacity 打到已 dispose 的材质）。
        function _getFadeSceneRootUuid(type) {
            if (type === 'vrm') return getVrmManager()?.currentModel?.vrm?.scene?.uuid || null;
            if (type === 'mmd') return window.mmdManager?.currentModel?.mesh?.uuid || null;
            return null;
        }

        function _collectFadeMaterials(type) {
            const mats = [];
            if (type === 'vrm') {
                const scene = getVrmManager()?.currentModel?.vrm?.scene;
                if (!scene) return mats;
                scene.traverse(obj => {
                    if (!obj.material) return;
                    const arr = Array.isArray(obj.material) ? obj.material : [obj.material];
                    for (const m of arr) {
                        if (m && typeof m.opacity === 'number') mats.push(m);
                    }
                });
            } else if (type === 'mmd') {
                const mesh = window.mmdManager?.currentModel?.mesh;
                if (!mesh || !mesh.material) return mats;
                const arr = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
                for (const m of arr) {
                    if (m && typeof m.opacity === 'number') mats.push(m);
                }
            }
            return mats;
        }

        // 同时取消：rAF tween / 延迟 fade-in setTimeout / 未决的 _fadeAlpha Promise。
        //
        // 关键点：不 resolve pendingResolve 的话，上一轮 `await _fadeAlpha(...)` 会
        // 永远挂住，调用方（_playIdleAnimation）的 try/finally 永远不执行 → MMD
        // 物理冻结无法恢复 / loop 监听器无法注册 / 回退定时器无法启动（Codex PR#774 P1）。
        // 延迟 fade-in 的 setTimeout 若不清，过期回调会在下一轮 fade-out 期间触发
        // `_fadeAlpha(type, 1, ...)`，cancel 当前 tween 并让新 await 挂住（Codex PR#774 P2）。
        function _cancelFadeTween(type) {
            const st = _idleFadeState[type];
            if (!st) return;
            if (st.rafId) {
                window.cancelAnimationFrame(st.rafId);
                st.rafId = null;
            }
            if (st.delayTimerId) {
                window.clearTimeout(st.delayTimerId);
                st.delayTimerId = null;
            }
            if (st.pendingResolve) {
                const r = st.pendingResolve;
                st.pendingResolve = null;
                try { r(); } catch (_) { /* resolve 不应抛，防御性忽略 */ }
            }
        }

        function _ensureFadeState(type) {
            const rootUuid = _getFadeSceneRootUuid(type);
            if (!rootUuid) return null;

            const existing = _idleFadeState[type];
            if (existing && existing.rootUuid === rootUuid && existing.targets.length > 0) {
                return existing;
            }
            // 根节点换了（模型切换）：丢弃旧快照，旧材质已随旧 scene 一起释放
            if (existing) _cancelFadeTween(type);

            const mats = _collectFadeMaterials(type);
            if (mats.length === 0) return null;

            _idleFadeState[type] = {
                rootUuid,
                rafId: null,
                targets: mats.map(m => ({
                    mat: m,
                    origOpacity: m.opacity,
                    origTransparent: m.transparent,
                })),
            };
            return _idleFadeState[type];
        }

        /** 立即把所有材质还原到原始 opacity/transparent，清空快照。 */
        function _restoreFadeMaterials(type) {
            _cancelFadeTween(type);
            const st = _idleFadeState[type];
            if (!st) return;
            for (const t of st.targets) {
                if (!t.mat) continue;
                try {
                    t.mat.opacity = t.origOpacity;
                    t.mat.transparent = t.origTransparent;
                } catch (_) { /* 材质已 dispose，忽略 */ }
            }
            _idleFadeState[type] = null;
        }

        /**
         * 把指定模型的材质 opacity 在 durationMs 内 tween 到 toAlpha * origOpacity。
         * toAlpha: 0 = 完全不可见，1 = 还原原始 opacity。
         * 到达 alpha=1 时自动还原 transparent 标志，避免长期开 transparent 导致的 z-sort 问题。
         * 返回 Promise，tween 完成或被取消时都会 resolve（被 `_cancelFadeTween` 取消时
         * 由 cancel 端 drain pendingResolve，防止 await 挂住调用方的 try/finally）。
         */
        function _fadeAlpha(type, toAlpha, durationMs) {
            return new Promise(resolve => {
                const state = _ensureFadeState(type);
                if (!state) { resolve(); return; }
                // 先 cancel 上一次（包括 drain 其 pendingResolve），再把自己的 resolve 装进 state
                _cancelFadeTween(type);
                state.pendingResolve = resolve;

                // tween 期间强制 transparent=true，否则 opacity 在不透明材质上无视觉效果
                for (const t of state.targets) {
                    if (t.mat && !t.mat.transparent) t.mat.transparent = true;
                }

                const startTs = window.performance.now();
                const startAlphas = state.targets.map(t =>
                    (t.mat && t.origOpacity > 0) ? Math.max(0, Math.min(1, t.mat.opacity / t.origOpacity)) : 0
                );

                const safeDur = Math.max(1, durationMs);
                const step = (now) => {
                    const elapsed = now - startTs;
                    const p = Math.min(1, elapsed / safeDur);
                    // ease-in-out cubic
                    const eased = p < 0.5
                        ? 4 * p * p * p
                        : 1 - Math.pow(-2 * p + 2, 3) / 2;

                    for (let i = 0; i < state.targets.length; i++) {
                        const t = state.targets[i];
                        if (!t.mat) continue;
                        const a = startAlphas[i] + (toAlpha - startAlphas[i]) * eased;
                        const clamped = Math.max(0, Math.min(1, a));
                        try { t.mat.opacity = t.origOpacity * clamped; } catch (_) {}
                    }

                    if (p < 1) {
                        state.rafId = window.requestAnimationFrame(step);
                    } else {
                        state.rafId = null;
                        // 先把 pendingResolve 摘下来再做 restore（_restoreFadeMaterials 会调
                        // _cancelFadeTween，若 pendingResolve 还在 state 上会被再 resolve 一次
                        // —— Promise 第二次 resolve 是 no-op，但避免顺序混乱更清楚）
                        state.pendingResolve = null;
                        if (toAlpha >= 1) {
                            // 完全不透明：还原 transparent，清空快照，下次 fade 重新 ensure
                            _restoreFadeMaterials(type);
                        }
                        resolve();
                    }
                };
                state.rafId = window.requestAnimationFrame(step);
            });
        }

        return {
            fadeAlpha: _fadeAlpha, restore: _restoreFadeMaterials,
        };
    }

    root.createModelManagerIdleMaterialFade = createModelManagerIdleMaterialFade;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createModelManagerIdleMaterialFade };
    }
})(typeof window !== 'undefined' ? window : globalThis);
