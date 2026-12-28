/* VRM and MMD idle playback, loop listeners and fallback timers. */
(function (root) {
    'use strict';

    function createModelManagerIdleRotation({
        window = root, getVrmManager, getCurrentModelType, getCurrentLive3dSubType,
        isVrmAnimationPlaying, isMmdAnimationPlaying, getMmdIdlePlaying, setMmdIdlePlaying,
        getSelectedIdleAnimations, materialFade,
    }) {
        // stop() resolves a pending VRM fade. Invalidate its owner first so that
        // neither a resumed fade nor a late model load can restart a retired run.
        const failedVrmClips = new Set();
        const generations = { vrm: 0, mmd: 0 };
        const _idleRotationTimers = { vrm: null, mmd: null };
        const _idleRotationLast = { vrm: null, mmd: null };
        const _idleLoopCleanup = { vrm: null, mmd: null };
        // MMD 待机动作切换期间临时禁用物理，防止头发/裙摆因瞬时姿态跳变而飞甩。
        // MMD 无 crossfade（loadAnimation 一步落位），骨架会单帧跳变 → MMDPhysics 积分为冲击。
        // VRM 侧走 crossfade + 跨 clip 同半球对齐，骨骼每帧位移极小，SpringBone 无冲击，不走这条路径。
        const _idleMmdPhysicsRestoreTimer = { mmd: null };
        const _idleMmdPhysicsSavedState = { mmd: null };
        // VRM 待机动作 crossfade 时长（秒）。mixer 对每根骨做加权 slerp，把单帧姿态跳变稀释成
        // 逐帧小幅位移，避开 LookAt 奇点 / 四元数跨半球长路径 / 物理飞甩。
        // previousAction 的延迟 stop 已下沉到 vrm-animation.js `_playAction` 的每次 fadeOut，
        // 跟 idle/手动切换路径解耦，不在此处维护 pending 槽。
        //
        // 0.35s 选型理由：aa2458e 之后的保护（LookAt proxy 永久 no-op / _alignClipToCurrentPose
        // 跨 clip 同半球对齐）都是根因修复，与 fadeDuration 无关，窗口可自由放宽。配合下方
        // 视觉 fade：fade-in 在 ~370ms 完成，若 crossfade 仍取 0.15s（300ms 结束），用户第一眼
        // 看到的是已定格的新 pose —— 正是主诉「硬直」的来源。拉到 0.35s 让 fade-in 完成后仍有
        // ~130ms 可见 slerp 尾巴，用户看到的第一帧是「正在微动」而不是「突然定格」，才真正
        // 消除硬直感。再长（>0.6s）无视觉 fade 配合会暴露两段无关 pose 中间态的「融化感」。
        const IDLE_VRM_FADE_SEC = 0.35;

        // 待机动作切换的视觉渐隐渐显（material opacity），仅 VRM 使用。
        // 骨骼 crossfade 只平滑骨旋转，无法掩盖两段不相关待机 clip 之间的「pose 跳变感」
        // （用户主诉的 VRM 硬直），所以 VRM 叠一层 fade-out → 切换 → fade-in 遮盖过渡。
        //
        // MMD 不走 visual fade：OutlineEffect 把描边作为独立 pass 渲染，主材质 opacity 归零时
        // 描边仍全不透明，会出现「只剩描边」的视觉 bug；强制 transparent=true 还会让 MMDToonMaterial
        // 从不透明走 alpha blend 排序、face/hair/body 多层 z-sort 错乱。原本 MMD fade 要遮盖的
        // T-pose 闪帧已在 mmd-init.js 移除 stopAnimation 调用后根治（loadAnimation 内部的
        // skeleton.pose() → mixer.update(0) 是同步块，RAF 无法插入）。
        const IDLE_VRM_VISUAL_FADE_OUT_MS = 150;
        const IDLE_VRM_VISUAL_FADE_IN_MS = 220;
        const IDLE_MMD_PHYSICS_RESTORE_MS = 250;

        /** 清理 loop 事件监听器 */
        function _cleanupIdleLoopListener(type) {
            if (_idleLoopCleanup[type]) {
                _idleLoopCleanup[type]();
                _idleLoopCleanup[type] = null;
            }
        }

        /**
         * 冻结 MMD 物理以渡过待机动作切换。
         *
         * 【012 crossfade 后更新】：crossfade 系统提供骨骼级平滑混合，物理系统不再看到
         * 单帧大位移，因此 freeze/reset/unfreeze 机制不再需要。
         * 保留函数签名以兼容调用方，但内部改为 no-op。
         *
         * 旧行为（已移除）：禁用物理 → 250ms 后 physics.reset() → 恢复物理。
         * 问题：physics.reset() 清零惯性状态，反而导致物理跳变。
         */
        function _freezeMmdIdlePhysics() {
            // no-op: crossfade 的平滑骨骼混合不需要冻结物理
        }

        /**
         * 把 MMDPhysics 初始态对齐到当前骨架姿态，再按 savedState 恢复 enablePhysics。
         *
         * 【012 crossfade 后更新】：不再调用 physics.reset()。
         * crossfade 期间骨骼逐帧平滑变化，物理系统自然跟随，无需重置。
         * physics.reset() 会清零惯性状态导致跳变——正是我们要消除的问题。
         * 仅恢复 enablePhysics 状态（如果之前被冻结过）。
         */
        function _alignAndRestoreMmdIdlePhysics() {
            try {
                const mmd = window.mmdManager;
                // 恢复物理启用状态（兼容旧的 freeze 调用）
                if (_idleMmdPhysicsSavedState.mmd === true && mmd) {
                    mmd.enablePhysics = true;
                }
                _idleMmdPhysicsSavedState.mmd = null;
            } catch (err) {
                console.warn('[MMD IdleAnimation] 恢复物理失败:', err);
            }
        }

        /** 延迟恢复物理启用状态。
         * 【012 crossfade 后更新】：不再需要延迟——crossfade 是平滑的，
         * 但保留延迟机制以防万一（恢复 enablePhysics 是幂等的）。
         */
        function _scheduleRestoreMmdIdlePhysics() {
            if (_idleMmdPhysicsRestoreTimer.mmd) {
                window.clearTimeout(_idleMmdPhysicsRestoreTimer.mmd);
            }
            _idleMmdPhysicsRestoreTimer.mmd = window.setTimeout(() => {
                _idleMmdPhysicsRestoreTimer.mmd = null;
                _alignAndRestoreMmdIdlePhysics();
            }, IDLE_MMD_PHYSICS_RESTORE_MS);
        }

        /** 停止待机动作轮换 */
        function stopIdleRotation(type) {
            generations[type] += 1;
            if (type === 'vrm') failedVrmClips.clear();
            if (_idleRotationTimers[type]) {
                window.clearTimeout(_idleRotationTimers[type]);
                _idleRotationTimers[type] = null;
            }
            _cleanupIdleLoopListener(type);
            if (type === 'mmd') {
                // 若 MMD 物理仍处于冻结状态，立即对齐+恢复，避免跳过 physics.reset 直接开物理
                // 让旧模拟状态撞上新骨架姿态
                if (_idleMmdPhysicsRestoreTimer.mmd) {
                    window.clearTimeout(_idleMmdPhysicsRestoreTimer.mmd);
                    _idleMmdPhysicsRestoreTimer.mmd = null;
                }
                _alignAndRestoreMmdIdlePhysics();
            }
            // 若 _playIdleAnimation 被中途打断（用户手动切换动画/禁用轮换），
            // 材质可能停留在 opacity<1 的半透明状态。立即还原，避免模型永久半隐。
            materialFade.restore(type);
            _idleRotationLast[type] = null;
        }

        function _attachMmdIdleLoopListener() {
            const mixer = window.mmdManager?.animationModule?.mixer;
            if (!mixer) return false;

            const generation = generations.mmd;
            const handler = () => {
                if (generations.mmd !== generation) return;
                console.debug('[MMD IdleAnimation] 动画循环完成，切换下一个');
                _triggerIdleSwitch('mmd');
            };
            mixer.addEventListener('loop', handler);
            _idleLoopCleanup.mmd = () => mixer.removeEventListener('loop', handler);
            return true;
        }

        /** 启动/重启待机动作轮换 */
        function startIdleRotation(type, urls) {
            stopIdleRotation(type);
            if (!urls || urls.length === 0) return;

            const currentMmdIdleUrl = type === 'mmd' && !isMmdAnimationPlaying() && getMmdIdlePlaying()
                ? window.mmdManager?.currentAnimationUrl
                : null;

            if (type === 'mmd' && currentMmdIdleUrl && urls.includes(currentMmdIdleUrl)) {
                _idleRotationLast[type] = currentMmdIdleUrl;
                if (urls.length > 1) {
                    _attachMmdIdleLoopListener();
                    _scheduleNextIdle(type);
                }
                return;
            }

            // 立即播放一个（回退定时器和 loop 监听器在 await 成功后由 _playIdleAnimation 内部注册）
            const firstUrl = urls.length === 1 ? urls[0] : _pickRandomDifferent(urls, currentMmdIdleUrl);
            _playIdleAnimation(type, firstUrl);
            _idleRotationLast[type] = firstUrl;
        }

        /** 触发一次待机动作切换（loop 完成或回退定时器都走这里） */
        function _triggerIdleSwitch(type) {
            // 清理当前的定时器和 loop 监听器
            if (_idleRotationTimers[type]) {
                window.clearTimeout(_idleRotationTimers[type]);
                _idleRotationTimers[type] = null;
            }
            _cleanupIdleLoopListener(type);

            // 模式不匹配时停止轮换
            if (!_isIdleTypeActive(type)) return;

            // 重新获取当前已选列表（用户可能在期间改了勾选）
            const containerId = type === 'vrm' ? 'vrm-idle-animation-multiselect' : 'mmd-idle-animation-multiselect';
            const currentUrls = type === 'vrm' ? availableVrmClips() : getSelectedIdleAnimations(containerId);
            if (currentUrls.length < 2) return;

            const nextUrl = _pickRandomDifferent(currentUrls, _idleRotationLast[type]);
            _playIdleAnimation(type, nextUrl); // loop 监听器和回退定时器在 await 成功后注册
            _idleRotationLast[type] = nextUrl;
        }

        /** 设置回退定时器（仅当动画过长未触发 loop 事件时强制切换） */
        function _scheduleNextIdle(type) {
            if (_idleRotationTimers[type]) window.clearTimeout(_idleRotationTimers[type]);
            const generation = generations[type];
            _idleRotationTimers[type] = window.setTimeout(() => {
                if (generations[type] !== generation) return;
                console.debug(`[${type.toUpperCase()} IdleAnimation] 回退定时器触发，强制切换`);
                _triggerIdleSwitch(type);
            }, 20000);
        }

        function _pickRandomDifferent(urls, lastUrl) {
            if (urls.length <= 1) return urls[0] || null;
            const candidates = urls.filter(u => u !== lastUrl);
            return candidates[Math.floor(Math.random() * candidates.length)];
        }

        /** 检查当前模式是否匹配指定的 idle 类型 */
        function _isIdleTypeActive(type) {
            const currentLive3dSubType = getCurrentLive3dSubType();
            if (getCurrentModelType() !== 'live3d') return false;
            if (type === 'vrm') return !currentLive3dSubType || currentLive3dSubType === 'vrm';
            if (type === 'mmd') return currentLive3dSubType === 'mmd';
            return false;
        }

        function availableVrmClips() {
            return getSelectedIdleAnimations('vrm-idle-animation-multiselect').filter(url => !failedVrmClips.has(url));
        }

        async function _playIdleAnimation(type, url) {
            if (!url) return;
            // Guard: 当前模式不匹配时不播放
            if (!_isIdleTypeActive(type)) {
                console.debug(`[${type.toUpperCase()} IdleAnimation] 模式不匹配, 跳过播放`);
                stopIdleRotation(type);
                return;
            }
            // Guard: 用户正在手动播放非 idle 动画时不覆盖
            if (type === 'vrm' && isVrmAnimationPlaying()) return;
            if (type === 'mmd' && isMmdAnimationPlaying()) return;

            const generation = ++generations[type];
            const getManager = type === 'vrm' ? getVrmManager : () => window.mmdManager;
            const manager = getManager();
            const model = manager?.currentModel;
            const ownsRun = () => generation === generations[type];
            const ownsModel = () => manager === getManager() && model === manager?.currentModel;
            const canContinue = () => ownsRun() && ownsModel() && _isIdleTypeActive(type)
                && !(type === 'vrm' ? isVrmAnimationPlaying() : isMmdAnimationPlaying());

            // 播放新动画前先清理旧的 loop 监听器
            _cleanupIdleLoopListener(type);

            // VRM 侧：crossfade + 跨 clip 同半球对齐（_alignClipToCurrentPose）已经把骨骼
            // 逐帧位移稀释到无害范围，SpringBone/LookAt 都不会被单帧跳变激发，无需冻结物理。
            // MMD 侧：012 crossfade 系统同样提供骨骼级平滑混合，物理不再看到单帧跳变。
            // _freezeMmdIdlePhysics 已改为 no-op，保留调用以兼容流程。
            let mmdFrozen = false;
            if (type === 'mmd') {
                _freezeMmdIdlePhysics();
                mmdFrozen = true;
            }

            // 视觉渐隐：仅 VRM 走这条路径，遮盖两段待机 clip 姿态差异造成的「硬直」感
            // （mixer 0.35s slerp 视觉上仍突兀）。失败分支（guard return / model 未就绪）
            // 会在 finally 里 fade-in 还原，不留残影。
            //
            // MMD 不再走 visual fade：
            //   1. OutlineEffect 把描边作为独立 pass 用内部 outline material 渲染，不会跟着
            //      `mesh.material[i].opacity` 一起 fade，tween 到 0 时就会出现「只剩描边」的视觉 bug。
            //   2. 强制 `transparent=true` 会让 MMDToonMaterial 从不透明走 alpha blend 排序，
            //      face/hair/body 多层材质之间的 z-sort 会错乱。
            //   3. 原本这个 fade 要遮盖的 T-pose 闪帧，根源在主页面 _startMmdIdleRotation 调用
            //      `stopAnimation()`（skeleton.pose() → T-pose）后才 `await loadAnimation`；该问题
            //      已在 mmd-init.js 移除 stopAnimation 修复，loadAnimation 内部 pose() → mixer.update(0)
            //      是同步的，RAF 无法插入，不会暴露 T-pose。
            //   4. MMD 物理飞甩由 freeze → physics.reset → unfreeze 独立覆盖，与视觉 fade 无关。
            if (type === 'vrm') {
                await materialFade.fadeAlpha('vrm', 0, IDLE_VRM_VISUAL_FADE_OUT_MS);
            }

            let attemptedVrm = false;
            let played = false;
            try {
                if (!canContinue()) {
                    console.debug(`[${type.toUpperCase()} IdleAnimation] fade-out 期间被打断，跳过动画切换`);
                } else if (type === 'vrm') {
                    const vrmManager = manager;
                    if (vrmManager && vrmManager.animation && vrmManager.currentModel) {
                        // 不再先 stopVRMAAnimation（它会 0.5s fadeOut，过长且是为手动动画设计的），
                        // 改由 _playAction 的 crossfade 分支直接 fadeOut(old) + fadeIn(new)。
                        // previousAction 的延迟 stop 在 vrm-animation.js `_playAction` 内部按本次
                        // fadeDuration schedule，不再依赖 idle 轮换路径来 drain。
                        attemptedVrm = true;
                        const idlePlaybackStarted = await vrmManager.playVRMAAnimation(url, {
                            loop: true,
                            immediate: false,
                            fadeDuration: IDLE_VRM_FADE_SEC,
                            isIdle: true,
                            shouldStart: canContinue,
                        });
                        if (idlePlaybackStarted !== true) return;
                        if (!canContinue()) return;
                        played = true;
                        console.log('[VRM IdleAnimation] 待机动作已切换:', url.split('/').pop());

                        // 注册 loop 事件监听：动画一轮播完时自动切换。
                        // 仅响应当前 action 的 loop，忽略 fadeOut 中的旧 action（权重 0 也会触发 loop）。
                        const mixer = vrmManager.animation?.vrmaMixer;
                        if (mixer) {
                            const handler = (event) => {
                                if (!canContinue()) return;
                                const cur = vrmManager.animation?.currentAction;
                                if (cur && event.action !== cur) return;
                                console.debug('[VRM IdleAnimation] 动画循环完成，切换下一个');
                                _triggerIdleSwitch('vrm');
                            };
                            mixer.addEventListener('loop', handler);
                            _idleLoopCleanup['vrm'] = () => mixer.removeEventListener('loop', handler);
                        }

                        // 动画加载成功后再启动回退定时器（从实际播放开始计时）
                        const vrmUrls = availableVrmClips();
                        if (vrmUrls.length > 1) _scheduleNextIdle('vrm');
                    }
                } else {
                    if (manager && model) {
                        await manager.loadAnimation(url);
                        if (!canContinue()) return;
                        manager.playAnimation();
                        played = true;
                        setMmdIdlePlaying(true);
                        console.log('[MMD IdleAnimation] 待机动作已切换:', url.split('/').pop());

                        // 注册 loop 事件监听：动画一轮播完时自动切换
                        _attachMmdIdleLoopListener();

                        // 动画加载成功后再启动回退定时器（从实际播放开始计时）
                        const mmdUrls = getSelectedIdleAnimations('mmd-idle-animation-multiselect');
                        if (mmdUrls.length > 1) _scheduleNextIdle('mmd');
                    }
                }
            } catch (err) {
                console.warn(`[${type.toUpperCase()} IdleAnimation] 切换待机动作失败:`, err);
            } finally {
                if (mmdFrozen && ownsRun()) {
                    if (played) {
                        _scheduleRestoreMmdIdlePhysics();
                    } else {
                        // 切换未发生（模型未就绪等）：立即对齐+解冻，姿态没变则 physics.reset 基本 no-op
                        if (_idleMmdPhysicsRestoreTimer.mmd) {
                            window.clearTimeout(_idleMmdPhysicsRestoreTimer.mmd);
                            _idleMmdPhysicsRestoreTimer.mmd = null;
                        }
                        _alignAndRestoreMmdIdlePhysics();
                    }
                }

                // 视觉渐显：仅 VRM 走这条路径。playVRMAAnimation 已 await 返回，currentAction
                // 已是新 action，立即淡入即可。失败分支（played=false）也淡入还原，防止模型永久不可见。
                //
                // MMD 不走 visual fade（原因见 fade-out 处注释）。012 crossfade 系统提供骨骼级
                // 平滑混合，物理系统自然跟随，不需要 freeze/reset/unfreeze 也不需要视觉遮盖。
                if (type === 'vrm' && ownsRun()) {
                    if (ownsModel()) materialFade.fadeAlpha('vrm', 1, IDLE_VRM_VISUAL_FADE_IN_MS);
                    else materialFade.restore('vrm');
                    // Missing saved files stay checked. Try each at most once
                    // per rotation and never resume over a new model or manual clip.
                    if (attemptedVrm && !played && canContinue()) {
                        failedVrmClips.add(url);
                        const next = availableVrmClips()[0];
                        if (next) {
                            _idleRotationLast.vrm = next;
                            _playIdleAnimation('vrm', next);
                        }
                    }
                }
            }
        }

        return {
            startIdleRotation, stopIdleRotation,
        };
    }

    root.createModelManagerIdleRotation = createModelManagerIdleRotation;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createModelManagerIdleRotation };
    }
})(typeof window !== 'undefined' ? window : globalThis);
