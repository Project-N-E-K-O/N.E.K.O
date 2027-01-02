/**
    * VRM Animation - VRM 模型动画播放功能
    *   功能:   
    *  - 播放 VRM 模型动画
    *  - 切换动画
    *  - 设置动画播放速度
    *  - 处理动画事件（如循环播放、淡入淡出）
    *  - 管理模型骨骼动画（如 SpringBone 恢复）
    *  - 同步口型动画（如 LipSync）
    *  - 处理模型碰撞（如防止模型穿透）
    */
   
// 确保 THREE 可用（使用 var 避免重复声明错误）
var THREE = (typeof window !== 'undefined' && window.THREE) || (typeof globalThis !== 'undefined' && globalThis.THREE) || null;

if (!THREE) {
    console.error('[VRM Animation] THREE.js 未加载，动画功能将不可用');
}
class VRMAnimation {
    static MAX_DELTA_THRESHOLD = 0.1;
    static DEFAULT_FRAME_DELTA = 0.016;
    static _animationModuleCache = null;
    static _normalizedRootWarningShown = false;

    // 五元音键表。真相源是 vrm-lipsync-formant.js 的 VOWEL_KEYS
    // （挂在 window.VRM_LIPSYNC_VOWEL_KEYS）；该脚本与本文件在 vrm-init.js 里
    // 并行加载、执行顺序不保证，故构造期用这份本地回退，运行期优先取共享表。
    // 两份内容必须一致，由 test_vowel_key_tables_agree 锁住。
    static FALLBACK_VOWEL_KEYS = Object.freeze(['aa', 'ee', 'ih', 'oh', 'ou']);

    /** 当前生效的五元音键表（共享表优先，回退到本地常量）。 */
    static get VOWEL_KEYS() {
        const shared = (typeof window !== 'undefined') ? window.VRM_LIPSYNC_VOWEL_KEYS : null;
        return (Array.isArray(shared) && shared.length === 5)
            ? shared
            : VRMAnimation.FALLBACK_VOWEL_KEYS;
    }

    constructor(manager) {
        this.manager = manager;
        this._disposed = false;
        this.vrmaMixer = null;
        this.currentAction = null;
        this.vrmaIsPlaying = false;
        this._loaderPromise = null;
        this._playRequestGeneration = 0;
        this._fadeTimer = null;
        this._springBoneRestoreTimer = null;
        // crossfade 时给每个 outgoing action schedule 的 stop 定时器。Set 允许
        // 多个 in-flight fadeOut 同时等待 stop，reset() 时统一清干净，防止
        // 重建 VRMAnimation 实例后残留回调打到旧 action。
        this._outgoingStopTimers = new Set();
        this.playbackSpeed = 1.0;
        this.skeletonHelper = null;
        this.debug = false;
        this.isIdleAnimation = false;  // 当前播放的是否为待机动画
        this.lipSyncActive = false;
        this.analyser = null;
        this.mouthExpressions = {};
        for (const vowel of VRMAnimation.FALLBACK_VOWEL_KEYS) this.mouthExpressions[vowel] = null;
        this.currentMouthWeight = 0;
        this.frequencyData = null;
        // 五元音共振峰口型分析器（FormantLipSyncAnalyzer）。startLipSync 时按 analyser
        // 惰性实例化；构造期不引用 window.FormantLipSyncAnalyzer，因为 vrm-init.js 的
        // 并行模块加载顺序不保证，运行期才安全。
        this._lipSyncAnalyzer = null;
        // _updateLipSync 每帧调 setValue，失败时用 console.warn 会刷屏。
        // 用 Set 记住已告警过的表情名，同名失败只打一次。
        this._lipSyncWarnedNames = new Set();
        this._boundsUpdateFrameCounter = 0;
        this._boundsUpdateInterval = 5;
        this._skinnedMeshes = [];
        this._cachedSceneUuid = null; // 跟踪缓存的 scene UUID，防止跨模型僵尸引用
    }

    /**
     * 检查回退文件是否存在（启动时自检）
     * @returns {Promise<boolean>} 文件是否存在
     */
    static async _checkFallbackFileExists() {
        const fallbackPath = '/static/libs/three-vrm-animation.module.js';
        try {
            const response = await fetch(fallbackPath, { method: 'HEAD' });
            return response.ok;
        } catch (e) {
            return false;
        }
    }

    /**
     * 获取 three-vrm-animation 模块（带缓存）
     * 使用 importmap 中的映射，确保与 @pixiv/three-vrm 使用相同的 three-vrm-core 版本
     * @returns {Promise<object>} three-vrm-animation 模块对象
     */
    static async _getAnimationModule() {
        if (VRMAnimation._animationModuleCache) {
            return VRMAnimation._animationModuleCache;
        }
        let primaryError = null;
        try {
            // 使用 importmap 中的映射，确保与 @pixiv/three-vrm 使用相同的 three-vrm-core 版本
            VRMAnimation._animationModuleCache = await import('@pixiv/three-vrm-animation');
            return VRMAnimation._animationModuleCache;
        } catch (error) {
            primaryError = error;
            console.warn('[VRM Animation] 无法导入 @pixiv/three-vrm-animation，请检查 importmap 配置:', error);
            // 如果 importmap 失败，回退到硬编码路径（兼容性处理）；在尝试导入前检查回退文件是否存在
            try {
                const fallbackExists = await VRMAnimation._checkFallbackFileExists();
                if (!fallbackExists) {
                    console.warn('[VRM Animation] 回退文件不存在: /static/libs/three-vrm-animation.module.js，请确保文件已正确部署');
                }
                VRMAnimation._animationModuleCache = await import('/static/libs/three-vrm-animation.module.js');
                return VRMAnimation._animationModuleCache;
            } catch (fallbackError) {
                // fallback 也失败，抛出包含两次错误的详细错误信息
                const combinedError = new Error(
                    `[VRM Animation] 无法导入动画模块：\n` +
                    `  主路径失败 (@pixiv/three-vrm-animation): ${primaryError?.message || primaryError}\n` +
                    `  回退路径失败 (/static/libs/three-vrm-animation.module.js): ${fallbackError?.message || fallbackError}\n` +
                    `请检查 importmap 配置或确保回退文件存在且路径正确。`
                );
                console.error(combinedError.message, { primaryError, fallbackError });
                VRMAnimation._animationModuleCache = null; // 清除缓存，允许重试
                throw combinedError;
            }
        }
    }

    _detectVRMVersion(vrm) {
        try {
            // vrm-core 已经基于 GLTF extensionsUsed 完成可靠判定；部分 VRM 1.0
            // 文件的 meta.version 可能是损坏字符串，不能在动画路径中再次误判。
            const coreVersion = String(this.manager?.core?.vrmVersion || '');
            if (coreVersion === '1.0' || coreVersion === '0.0') {
                return coreVersion;
            }
            if (vrm.meta) {
                if (vrm.meta.metaVersion !== undefined && vrm.meta.metaVersion !== null) {
                    const version = String(vrm.meta.metaVersion);
                    if (version === '1' || version === '1.0' || version.startsWith('1.')) {
                        return '1.0';
                    }
                    if (version === '0' || version === '0.0' || version.startsWith('0.')) {
                        return '0.0';
                    }
                }
                if (vrm.meta.vrmVersion) {
                    const version = String(vrm.meta.vrmVersion);
                    if (version.startsWith('1') || version.includes('1.0')) {
                        return '1.0';
                    }
                }
            }
            return '0.0';
        } catch (error) {
            return '0.0';
        }
    }

    update(delta, idleSpeed = 1) {
        const safeDelta = (delta <= 0 || delta > VRMAnimation.MAX_DELTA_THRESHOLD)
            ? VRMAnimation.DEFAULT_FRAME_DELTA
            : delta;

        if (this.vrmaIsPlaying && this.vrmaMixer) {
            // Fades use mixer time and must finish before the outgoing action's cleanup timer.
            if (this.currentAction) {
                this.currentAction.timeScale = this.playbackSpeed * (this.isIdleAnimation ? idleSpeed : 1);
            }
            this.vrmaMixer.update(safeDelta);
            this._refreshPoseAfterMixerUpdate();
        }
        if (this.lipSyncActive && this.analyser) {
            this._updateLipSync(safeDelta);
        } else {
            const model = this.manager.currentModel;
            const mouthOpen = window.appMutedLipSync?.mouthOpenFor('vrm', model);
            if (mouthOpen != null && model?.vrm?.expressionManager) {
                this._applyMouthOpen(model.vrm.expressionManager, mouthOpen);
            }
        }

        if (this.manager?.interaction && typeof this.manager.interaction.updateModelBoundsCache === 'function') {
            this._boundsUpdateFrameCounter++;
            if (this._boundsUpdateFrameCounter >= this._boundsUpdateInterval) {
                this._boundsUpdateFrameCounter = 0;
                this.manager.interaction.updateModelBoundsCache();
            }
        }
    }

    _refreshPoseAfterMixerUpdate(updateSkeletonHelper = false) {
        const vrm = this.manager.currentModel?.vrm;
        if (!vrm?.scene) return;

        if (this._cachedSceneUuid !== vrm.scene.uuid) {
            this._cacheSkinnedMeshes(vrm);
        }

        if (vrm.humanoid?.autoUpdateHumanBones) vrm.humanoid.update();

        vrm.scene.updateMatrixWorld(true);
        this._skinnedMeshes.forEach(mesh => {
            if (mesh.skeleton) {
                mesh.skeleton.update();
            }
        });

        if (updateSkeletonHelper && this.debug) this._updateSkeletonHelper();
    }

    seekTo(timeSeconds, options = {}) {
        const targetTime = Number(timeSeconds);
        if (!Number.isFinite(targetTime) || !this.vrmaMixer || !this.currentAction) {
            return false;
        }

        const nextPaused = typeof options?.paused === 'boolean'
            ? options.paused
            : this.currentAction.paused === true;
        const seekTime = Math.max(0, targetTime);
        try {
            this.currentAction.paused = false;
            this.currentAction.time = seekTime;
            this.vrmaMixer.update(0);
            this._refreshPoseAfterMixerUpdate(true);
        } finally {
            this.currentAction.paused = nextPaused;
        }
        return true;
    }

    async _initLoader() {
        if (this._loaderPromise) return this._loaderPromise;

        this._loaderPromise = (async () => {
            try {
                const { GLTFLoader } = await import('three/addons/loaders/GLTFLoader.js');
                const animationModule = await VRMAnimation._getAnimationModule();
                const { VRMAnimationLoaderPlugin } = animationModule;
                const loader = new GLTFLoader();
                loader.register((parser) => new VRMAnimationLoaderPlugin(parser));
                return loader;
            } catch (error) {
                console.error('[VRM Animation] 加载器初始化失败:', error);
                this._loaderPromise = null;
                throw error;
            }
        })();
        return await this._loaderPromise;
    }

    /**
     * Local VRM animation URL for the request only; mirrors MMDCore.toRequestUrl.
     * Animation lists and character config keep raw file names (the identity that
     * saved idle selections are matched by), so '#', '?' and '%' must be escaped
     * here or the browser reads them as URL syntax. Valid %XX runs are decoded once
     * first, so an already-encoded path is not encoded twice.
     * Trade-off: a file literally named with a valid escape (e.g. 'a%23b.vrma')
     * is read as that escape; such names did not load before this either.
     *
     * Lists only return names ending in the file extension, so a value ending in
     * it is a raw name throughout ('a?.vrma' escapes the '?'). Otherwise a '?' or
     * '#' right after the last extension starts a query / fragment that saved
     * config may carry ('wait03.vrma.gz?legacy=1'); it is kept as URL syntax. A tail
     * that itself ends in the extension ('x.vrma?src=a.vrma') is read as part of the name.
     */
    static toRequestUrl(vrmaUrl) {
        if (typeof vrmaUrl !== 'string') return vrmaUrl;
        const paths = window.VRM_PATHS || {};
        const prefixes = ['/user_vrm/', '/static/vrm/', '/workshop/'];
        for (const prefix of [paths.user_vrm, paths.static_vrm]) {
            if (typeof prefix === 'string' && prefix.startsWith('/')) prefixes.push(prefix.replace(/\/*$/, '/'));
        }
        if (!prefixes.some(prefix => vrmaUrl.startsWith(prefix))) return vrmaUrl;
        let path = vrmaUrl;
        let suffix = '';
        if (!/\.(?:vrma\.gz|vrma|vrm)$/i.test(vrmaUrl)) {
            const match = vrmaUrl.match(/^(.*\.(?:vrma\.gz|vrma|vrm))([?#].*)$/is);
            if (match) [, path, suffix] = match;
        }
        return path.split('/').map(segment => encodeURIComponent(
            segment.replace(/(?:%[0-9a-f]{2})+/gi, encoded => {
                try { return decodeURIComponent(encoded); }
                catch (_) { return encoded; }
            })
        )).join('/') + suffix;
    }

    async _loadVRMAGltf(loader, vrmaPath) {
        const requestUrl = VRMAnimation.toRequestUrl(vrmaPath);
        if (!/\.vrma\.gz(?:$|[?#])/i.test(String(requestUrl || ''))) {
            return await loader.loadAsync(requestUrl);
        }

        // Revalidate replaced user assets while allowing unchanged built-ins to
        // reuse the browser cache instead of downloading on every playback.
        const response = await fetch(requestUrl, { cache: 'no-cache' });
        if (!response.ok) {
            throw new Error(`压缩动画加载失败: HTTP ${response.status}`);
        }

        let decoded = await response.arrayBuffer();
        const bytes = new Uint8Array(decoded);
        // 某些反向代理会根据 Content-Encoding 自动解压；只有仍带 gzip magic
        // 的响应才在浏览器中再次解压，避免 double-decompression。
        if (bytes.length >= 2 && bytes[0] === 0x1f && bytes[1] === 0x8b) {
            if (typeof DecompressionStream !== 'function') {
                throw new Error('当前运行环境不支持 gzip 动作解压');
            }
            const stream = new Blob([decoded]).stream().pipeThrough(new DecompressionStream('gzip'));
            decoded = await new Response(stream).arrayBuffer();
        }

        const pageUrl = typeof document !== 'undefined' && document.baseURI
            ? document.baseURI
            : window.location.href;
        const resourcePath = new URL('.', new URL(requestUrl, pageUrl)).href;
        return await loader.parseAsync(decoded, resourcePath);
    }

    _cleanupOldMixer(vrm) {
        // 只清理通用 animationMixer；vrmaMixer 由 _createAndConfigureAction 管理（复用 / 重建）
        if (this.manager.animationMixer) {
            this.manager.animationMixer.stopAllAction();
            if (vrm?.scene) {
                this.manager.animationMixer.uncacheRoot(vrm.scene);
            }
            this.manager.animationMixer = null;
        }
    }

    _ensureNormalizedRootInScene(vrm, vrmVersion) {
        const normalizedRoot = vrm.humanoid?._normalizedHumanBones?.root;
        if (!normalizedRoot) return;

        if (vrmVersion === '1.0') {
            if (!vrm.scene.getObjectByName(normalizedRoot.name)) {
                vrm.scene.add(normalizedRoot);
            }
            if (vrm.humanoid.autoUpdateHumanBones !== true) {
                vrm.humanoid.autoUpdateHumanBones = true;
            }
        } else {
            if (!vrm.scene.getObjectByName(normalizedRoot.name)) {
                vrm.scene.add(normalizedRoot);
            }
        }
    }

    async _createLookAtProxy(vrm) {
        if (!vrm.lookAt) return;
        let proxy = vrm.scene.getObjectByName('lookAtQuaternionProxy');
        if (!proxy) {
            const animationModule = await VRMAnimation._getAnimationModule();
            const { VRMLookAtQuaternionProxy } = animationModule;
            proxy = new VRMLookAtQuaternionProxy(vrm.lookAt);
            proxy.name = 'lookAtQuaternionProxy';
            vrm.scene.add(proxy);
        }
        // 用基于前向向量的稳定提取替换 proxy 的 Euler 拆分（shadow 原型方法）。
        //
        // 原实现：setFromQuaternion(q, 'YXZ') → Euler → yaw = y, pitch = x。
        //   pitch ≈ ±π/2 附近 YXZ 拆分退化（Euler 矩阵奇异），yaw 由退化矩阵任意
        //   输出 → 眼球奇点甩动。
        //
        // 新实现：把 proxy.quaternion 作用于本地 -Z（VRM 头部前方），从结果向量
        //   提取 pitch=asin(fy), yaw=atan2(-fx, -fz)。
        //   对无 roll 的 LookAt quaternion（authored gaze 的标准形态）与 Euler YXZ
        //   数学上完全等价——Y 旋转给 yaw，X 旋转给 pitch，Z 旋转(roll)在 YXZ
        //   里被塞进 euler.z 被 proxy 忽略，forward-vector 提取同样忽略 roll
        //   （绕前向轴的旋转不改变前向）。
        //   关键区别：pitch=±π/2 时 asin 域边界稳定返回 π/2，atan2(0,0)=0 给
        //   出明确的 yaw=0 回退，而不是退化 YXZ 的任意值。
        //
        // 不再用 no-op：no-op 会静默丢弃 VRMA 文件里 authored 的 LookAt quaternion
        // 轨道（createVRMAnimationClip 把它们映射到 proxy.quaternion），影响
        // 手动播放的带 gaze 动画的正常表现（Project-N-E-K-O/N.E.K.O#772 Codex P1）。
        if (!Object.prototype.hasOwnProperty.call(proxy, '_applyToLookAt')) {
            const RAD2DEG = 180 / Math.PI;
            proxy._applyToLookAt = function () {
                const q = this.quaternion;
                const x = q.x, y = q.y, z = q.z, w = q.w;
                // forward = q * (0,0,-1) * q⁻¹，展开后的分量
                const fx = -2 * (x * z + w * y);
                const fy =  2 * (w * x - y * z);
                const fz =  2 * (x * x + y * y) - 1;
                // asin 定义域 [-1, 1]，浮点积累可能越界，clamp 防 NaN
                const cy = fy > 1 ? 1 : (fy < -1 ? -1 : fy);
                this.vrmLookAt.pitch = Math.asin(cy) * RAD2DEG;
                this.vrmLookAt.yaw = Math.atan2(-fx, -fz) * RAD2DEG;
            };
        }
    }

    async _createAndValidateAnimationClip(vrmAnimation, vrm) {
        const animationModule = await VRMAnimation._getAnimationModule();
        const { createVRMAnimationClip } = animationModule;

        let clip;
        try {
            clip = createVRMAnimationClip(vrmAnimation, vrm);
        } catch (clipError) {
            console.error('[VRM Animation] createVRMAnimationClip 抛出异常:', clipError);
            const errorMsg = window.t ? window.t('vrm.error.animationClipError', { error: clipError.message }) : `创建动画 Clip 时出错: ${clipError.message}`;
            throw new Error(errorMsg);
        }

        if (!clip || !clip.tracks || clip.tracks.length === 0) {
            console.error('[VRM Animation] 创建的动画 Clip 没有有效的轨道');
            console.error('[VRM Animation] Clip 信息:', {
                name: clip?.name,
                duration: clip?.duration,
                tracksCount: clip?.tracks?.length,
                tracks: clip?.tracks?.map(t => t.name)
            });
            const errorMsg = window.t ? window.t('vrm.error.animationClipNoBones') : '动画 Clip 创建失败：没有找到匹配的骨骼';
            throw new Error(errorMsg);
        }

        return clip;
    }

    _stripRootTranslationTracks(clip, vrm) {
        if (!clip?.tracks) return;
        const rootNames = /^(?:normalized[_ .])?(?:hips|reference|root)$/i;
        const hipsName = vrm?.humanoid?.getNormalizedBoneNode?.('hips')?.name;
        const before = clip.tracks.length;
        clip.tracks = clip.tracks.filter((track) => {
            const parts = String(track.name || '').split('.');
            const property = parts.pop();
            const nodeName = parts.join('.');
            return !(property === 'position' && (nodeName === hipsName || rootNames.test(nodeName)));
        });
        if (clip.tracks.length !== before) {
            console.debug('[VRM Animation] 已移除根平移轨道，避免与桌宠场景位移叠加:', before - clip.tracks.length);
        }
    }

    _assertAnimationTrackCoverage(clip, vrm) {
        const root = vrm?.humanoid?._normalizedHumanBones?.root || vrm?.scene;
        if (!root || !clip?.tracks) return;
        const names = new Set();
        for (const track of clip.tracks) {
            const nodeName = String(track.name || '').split('.').slice(0, -1).join('.');
            if (!nodeName) continue;
            const plainName = nodeName.replace(/^Normalized_/, '');
            const candidates = [nodeName, plainName, `Normalized_${plainName}`];
            if (candidates.some(name => root.getObjectByName?.(name))) names.add(nodeName);
        }
        const rotationTrackCount = clip.tracks.filter(track => /\.(quaternion|rotation)$/.test(String(track.name))).length;
        const minimum = Math.min(8, Math.max(3, rotationTrackCount));
        if (names.size < minimum) {
            throw new Error(`VRMA 骨骼轨道匹配不足（${names.size}/${minimum}），跳过动作以避免 T-pose`);
        }
    }

    /**
     * 把新 clip 每条 QuaternionKeyframeTrack 的关键帧整体翻到当前骨骼姿态的同半球。
     * crossfade 期间 mixer 在"旧 clip 当前采样"和"新 clip 第 0 帧"之间做加权 slerp；
     * 若两者 dot < 0，slerp 会取反向长路径——即使两个旋转在 3D 空间里完全相同，
     * 视觉上就是骨骼绕反向轴甩一大圈再归位（偶发脖子折 90° 甩几圈的根因）。
     * _normalizeQuaternionTrackSigns 只解决单 clip 内部相邻帧的符号一致性，解决不了跨 clip。
     * 这里用 "新 clip 首帧 vs 骨骼当前 quaternion" 的 dot 决定是否整条轨道翻号；
     * 翻号不改变旋转本身（q 与 -q 等价），只改变插值路径。
     * 必须在 _normalizeQuaternionTrackSigns 之后调用——那一步保证 clip 内部自洽，
     * 所以整条翻号不会破坏内部相邻帧的同半球关系。
     */
    _alignClipToCurrentPose(clip) {
        const THREE = window.THREE;
        if (!clip?.tracks || !THREE?.QuaternionKeyframeTrack) return;
        // 优先使用当前 mixer 的根节点查找骨骼，确保对齐四元数读取的是当前动画姿态。
        // mixer 通常以 vrm.scene 为根，因此这里不能假设一定是 normalizedRoot。
        // 但 `lookAtQuaternionProxy` 是挂在 vrm.scene 直下的 sibling，不在
        // normalizedRoot 树里——此时回退到 vrm.scene.getObjectByName 才能
        // 拿到 proxy.quaternion 做同半球对齐，否则 authored LookAt 轨道
        // 在 crossfade 时仍可能走长路径（CodeRabbit on PR #772）。
        const root = this.vrmaMixer?.getRoot?.() || this.manager?.currentModel?.vrm?.scene;
        if (!root || typeof root.getObjectByName !== 'function') return;
        const scene = this.manager?.currentModel?.vrm?.scene;
        const stride = 4;
        for (const track of clip.tracks) {
            if (!(track instanceof THREE.QuaternionKeyframeTrack)) continue;
            const boneName = track.name.split('.')[0];
            let bone = root.getObjectByName(boneName);
            if (!bone && scene && scene !== root) {
                bone = scene.getObjectByName(boneName);
            }
            const bq = bone?.quaternion;
            if (!bq) continue;
            const v = track.values;
            if (!v || v.length < stride) continue;
            const dot = bq.x * v[0] + bq.y * v[1] + bq.z * v[2] + bq.w * v[3];
            if (dot < 0) {
                for (let i = 0; i < v.length; i++) {
                    v[i] = -v[i];
                }
            }
        }
    }

    /**
     * 把 clip 里每条 QuaternionKeyframeTrack 的相邻关键帧翻到同一半球（dot >= 0）。
     * slerpFlat 成对处理能自洽，但链式经过 3+ 关键帧或配合 LookAt 的 Euler 拆分时，
     * 偶尔会被反向四元数骗出长路径 / 奇点甩动（表现为脖子折 90 度甩几圈后自愈）。
     * 同一旋转的 q 和 -q 在表现上等价，翻符号是无副作用的防御。
     */
    _normalizeQuaternionTrackSigns(clip) {
        const THREE = window.THREE;
        if (!clip?.tracks || !THREE?.QuaternionKeyframeTrack) return;
        const stride = 4;
        for (const track of clip.tracks) {
            if (!(track instanceof THREE.QuaternionKeyframeTrack)) continue;
            const v = track.values;
            if (!v || v.length < stride * 2) continue;
            for (let i = stride; i < v.length; i += stride) {
                const dot =
                    v[i - 4] * v[i] +
                    v[i - 3] * v[i + 1] +
                    v[i - 2] * v[i + 2] +
                    v[i - 1] * v[i + 3];
                if (dot < 0) {
                    v[i]     = -v[i];
                    v[i + 1] = -v[i + 1];
                    v[i + 2] = -v[i + 2];
                    v[i + 3] = -v[i + 3];
                }
            }
        }
    }

    _findBestMixerRoot(vrm, clip) {
        let mixerRoot = vrm.scene;
        const sampleTracks = clip.tracks.slice(0, 10);
        let foundCount = 0;
        sampleTracks.forEach(track => {
            const boneName = track.name.split('.')[0];
            const bone = mixerRoot.getObjectByName(boneName);
            if (bone) foundCount++;
        });

        let bestRoot = mixerRoot;
        let bestMatchCount = foundCount;

        const sceneMatchCount = sampleTracks.filter(track => {
            const boneName = track.name.split('.')[0];
            return !!vrm.scene.getObjectByName(boneName);
        }).length;
        if (sceneMatchCount > bestMatchCount) {
            bestRoot = vrm.scene;
            bestMatchCount = sceneMatchCount;
        }

        const normalizedRoot = vrm.humanoid?._normalizedHumanBones?.root;
        if (normalizedRoot) {
            if (!vrm.scene.getObjectByName(normalizedRoot.name)) {
                vrm.scene.add(normalizedRoot);
            }
            const normalizedMatchCount = sampleTracks.filter(track => {
                const boneName = track.name.split('.')[0];
                return !!normalizedRoot.getObjectByName(boneName);
            }).length;
            // 只有 normalizedRoot 明确匹配更多骨骼轨道时才选它。平局保留
            // vrm.scene，确保同一 clip 中的表情和 LookAt sibling 也能绑定。
            if (normalizedMatchCount > bestMatchCount) {
                bestRoot = normalizedRoot;
                bestMatchCount = normalizedMatchCount;
            }
        } else {
            if (!VRMAnimation._normalizedRootWarningShown) {
                console.warn('[VRM Animation] _normalizedHumanBones.root 不可用，使用 vrm.scene 作为动画根节点。如果动画播放异常，可能是 three-vrm 版本升级导致的。');
                VRMAnimation._normalizedRootWarningShown = true;
            }
        }

        if (bestRoot !== mixerRoot) {
            mixerRoot = bestRoot;
        }
        return mixerRoot;
    }

    _createAndConfigureAction(clip, mixerRoot, options) {
        const existingRoot = this.vrmaMixer ? this.vrmaMixer.getRoot() : null;

        if (this.vrmaMixer && existingRoot === mixerRoot) {
            // mixer root 相同 → 复用 mixer，保留 currentAction 供 _playAction crossfade
        } else {
            // mixer root 变了或首次创建 → 必须重建 mixer
            if (this.vrmaMixer) {
                this.vrmaMixer.stopAllAction();
                if (existingRoot) {
                    this.vrmaMixer.uncacheRoot(existingRoot);
                }
            }
            this.currentAction = null;
            this.vrmaIsPlaying = false;
            this.vrmaMixer = new window.THREE.AnimationMixer(mixerRoot);
        }
        const newAction = this.vrmaMixer.clipAction(clip);
        if (!newAction) {
            const root = this.vrmaMixer.getRoot();
            if (root) {
                this.vrmaMixer.uncacheRoot(root);
            }
            this.vrmaMixer = null;
            const errorMsg = window.t ? window.t('vrm.error.cannotCreateAnimationAction') : '无法创建动画动作';
            throw new Error(errorMsg);
        }

        newAction.enabled = true;
        newAction.setLoop(options.loop ? window.THREE.LoopRepeat : window.THREE.LoopOnce);
        newAction.clampWhenFinished = true;
        this.playbackSpeed = (options.timeScale !== undefined) ? options.timeScale : 1.0;
        newAction.timeScale = this.playbackSpeed;

        return newAction;
    }

    _releaseMixerAction(action, mixer = this.vrmaMixer) {
        if (!action || !mixer) return;
        const clip = typeof action.getClip === 'function' ? action.getClip() : null;
        const root = typeof action.getRoot === 'function' ? action.getRoot() : mixer.getRoot();
        try {
            action.stop();
        } catch (e) {
            // action 可能已随 root 一起清理；释放路径必须保持幂等。
        }
        if (!clip) return;
        try {
            mixer.uncacheAction(clip, root || undefined);
        } catch (e) {
            // mixer 已重建或 dispose 时，旧 root 的 reset() 会负责最终清理。
        }
    }

    _playAction(newAction, options, vrm) {
        if (!this.vrmaMixer) {
            console.error('[VRM Animation] _playAction: vrmaMixer 未初始化');
            return;
        }

        const fadeDuration = options.fadeDuration !== undefined ? options.fadeDuration : 0.4;
        const isImmediate = options.immediate === true;

        if (isImmediate) {
            if (this.currentAction && this.currentAction !== newAction) {
                this._releaseMixerAction(this.currentAction, this.vrmaMixer);
            }
            newAction.reset();
            newAction.enabled = true;
            newAction.play();
            this.vrmaMixer.update(0);
            if (vrm.scene) {
                vrm.scene.updateMatrixWorld(true);
            }
        } else {
            if (this.currentAction && this.currentAction !== newAction) {
                this.vrmaMixer.update(0);
                if (vrm.scene) vrm.scene.updateMatrixWorld(true);
                // fadeOut 只把 weight 归零，action 本身仍在 mixer 的 _actions 列表里
                // 以 weight=0 的状态持续 update。如果不 stop，后续每次 _playAction 都
                // 会让残留 action 越堆越多（idle ↔ manual VRMA 反复切换尤其明显）。
                // 这里按本次 fadeDuration schedule 一个与 action 绑定的 stop，
                // 跟调用方（idle/manual）解耦——任何 VRMA 播放路径都能正确收尾
                // （Project-N-E-K-O/N.E.K.O#772 Codex P2）。
                const outgoing = this.currentAction;
                const outgoingMixer = this.vrmaMixer;
                outgoing.fadeOut(fadeDuration);
                const stopDelayMs = Math.ceil(fadeDuration * 1000) + 50;
                // 定时器登记到 _outgoingStopTimers，reset() 统一清——防止
                // 实例 dispose 后回调仍打到已释放的 action（CodeRabbit on PR #772）。
                let timerId;
                timerId = setTimeout(() => {
                    this._outgoingStopTimers.delete(timerId);
                    if (this._disposed) return;
                    try {
                        // 只有当 outgoing 已经不是当前 action 时才 stop，避免把同一
                        // action 反复切入/切出时误杀正在 fadeIn 的自己。
                        if (this.currentAction !== outgoing) {
                            this._releaseMixerAction(outgoing, outgoingMixer);
                        }
                    } catch (e) {
                        // action 可能已被 mixer 清理；stop 幂等，忽略异常
                    }
                }, stopDelayMs);
                this._outgoingStopTimers.add(timerId);
                newAction.enabled = true;
                if (options.noReset) {
                    newAction.fadeIn(fadeDuration).play();
                } else {
                    newAction.reset().fadeIn(fadeDuration).play();
                }
            } else {
                newAction.enabled = true;
                newAction.reset().fadeIn(fadeDuration).play();
            }
        }

        this.currentAction = newAction;
        this.vrmaIsPlaying = true;

        if (newAction.paused) {
            newAction.play();
        }

        this.vrmaMixer.update(0.001);

        this._refreshPoseAfterMixerUpdate(true);
    }

    /**
     * 缓存场景中的 SkinnedMesh 引用，避免每帧遍历场景
     * @param {Object} vrm - VRM 模型实例
     */
    _cacheSkinnedMeshes(vrm) {
        this._skinnedMeshes = [];
        if (vrm?.scene) {
            // 更新缓存的 scene UUID，用于检测 scene 变化
            this._cachedSceneUuid = vrm.scene.uuid;
            vrm.scene.traverse((object) => {
                if (object.isSkinnedMesh && object.skeleton) {
                    this._skinnedMeshes.push(object);
                }
            });
        } else {
            this._cachedSceneUuid = null;
        }
    }

    async playVRMAAnimation(vrmaPath, options = {}) {
        const requestGeneration = ++this._playRequestGeneration;
        const shouldApply = typeof options.shouldApply === 'function'
            ? options.shouldApply : function () { return true; };
        // 调用方自带的最后一刻闸门（点唱机换歌会作废上一条动画请求）。它必须和
        // generation 一起进 requestIsCurrent：只在末尾查的话，isIdleAnimation 和
        // _createAndConfigureAction 已经先动过共享状态/mixer 了。
        const shouldStart = typeof options.shouldStart === 'function'
            ? options.shouldStart : function () { return true; };
        const requestIsCurrent = () => requestGeneration === this._playRequestGeneration
            && shouldApply() && shouldStart();
        const abortStaleRequest = () => {
            if (requestIsCurrent()) return false;
            if (requestGeneration === this._playRequestGeneration && !this.currentAction) {
                this._restorePhysics();
            }
            return true;
        };
        const vrm = this.manager.currentModel?.vrm;
        if (!vrm) {
            const error = new Error('没有加载的 VRM 模型');
            console.error('[VRM Animation]', error.message);
            throw error;
        }

        // 检查是否需要重建缓存：缓存为空、scene 不存在、或 scene UUID 变化（防止僵尸引用）
        if (this._skinnedMeshes.length === 0 || !vrm.scene || this._cachedSceneUuid !== vrm.scene.uuid) {
            this._cacheSkinnedMeshes(vrm);
        }

        try {
            if (abortStaleRequest()) return false;
            // 清除上一次 stopVRMAAnimation 的 fadeOut 定时器，防止它在新动画播放后误杀 action
            if (this._fadeTimer) {
                clearTimeout(this._fadeTimer);
                this._fadeTimer = null;
            }

            this._cleanupOldMixer(vrm);
            const loader = await this._initLoader();
            if (abortStaleRequest()) return false;
            const gltf = await this._loadVRMAGltf(loader, vrmaPath);
            if (abortStaleRequest()) return false;
            const vrmAnimations = gltf.userData?.vrmAnimations;
            if (!vrmAnimations || vrmAnimations.length === 0) {
                const error = new Error('动画文件加载成功，但没有找到 VRM 动画数据');
                console.error('[VRM Animation]', error.message);
                throw error;
            }

            const vrmAnimation = vrmAnimations[0];
            const vrmVersion = this._detectVRMVersion(vrm);
            this._ensureNormalizedRootInScene(vrm, vrmVersion);
            await this._createLookAtProxy(vrm);
            if (abortStaleRequest()) return false;
            const clip = await this._createAndValidateAnimationClip(vrmAnimation, vrm);
            if (abortStaleRequest()) return false;
            // VRM 0/1 都保留 createVRMAnimationClip 的 Normalized_* 骨骼轨道名。
            // 引导移动由 vrm-interaction 控制 scene.position，避免根平移叠加。
            // 普通动画保留 authored 平移，否则坐姿/躺姿等动作会丢失髋部高度。
            if (options.movement === true) {
                this._stripRootTranslationTracks(clip, vrm);
            }
            // 普通动作不使用名称数量阈值：three-vrm 的 Normalized_* / VRM0 映射
            // 可能让静态节点名检查产生误判；移动动作在下方额外验证绑定覆盖。
            this._normalizeQuaternionTrackSigns(clip);
            // 跨 clip 同半球对齐：必须在 _normalizeQuaternionTrackSigns 之后、
            // _createAndConfigureAction 之前。此刻 vrmaMixer 上仍是上一条 action 在跑，
            // 骨骼 quaternion 反映当前姿态；后续 _playAction 的 crossfade slerp 才能走最短路径。
            this._alignClipToCurrentPose(clip);

            const mixerRoot = this._findBestMixerRoot(vrm, clip);
            // 移动动作必须至少绑定到一组人形旋转轨道；否则 AnimationMixer 仍可能
            // 创建 action，但实际没有骨骼目标，后续 humanoid 同步会把模型留在 T-pose。
            // 绑定不足时直接拒绝本次 VRMA，由交互层保留纯位置移动。
            if (options.movement === true) {
                this._assertAnimationTrackCoverage(clip, vrm);
            }
            // three-vrm 的 VRMHumanoid.update() 在内部要求
            // autoUpdateHumanBones=true；VRM 1.0 的 normalized 骨骼必须保持自动同步，
            // 否则 mixer 虽然有轨道，实际渲染骨骼仍会停在 T-pose。
            if (vrm?.humanoid) {
                vrm.humanoid.autoUpdateHumanBones = true;
            }
            const newAction = this._createAndConfigureAction(clip, mixerRoot, options);
            if (abortStaleRequest()) {
                this._releaseMixerAction(newAction, this.vrmaMixer);
                return false;
            }
            // 新 action 已验证并准备播放后才提交播放分类。
            this.isIdleAnimation = !!options.isIdle;
            this._playAction(newAction, options, vrm);
            if (typeof options.onStarted === 'function') options.onStarted(newAction);
            return true;

        } catch (error) {
            console.error('[VRM Animation] 播放失败:', error);
            this.vrmaIsPlaying = !!this.currentAction;
            if (!this.currentAction) this._restorePhysics();
            throw error;
        }
    }

    stopVRMAAnimation({ expectedAction = null, preservePending = false } = {}) {
        if (expectedAction && this.currentAction !== expectedAction) return false;
        // A stop must also cancel a request that is still fetching/parsing and
        // has not created currentAction yet. Direct callers do not provide the
        // motion player's shouldApply guard, so generation is the shared gate.
        if (!preservePending || !expectedAction) this._playRequestGeneration += 1;
        if (this._fadeTimer) {
            clearTimeout(this._fadeTimer);
            this._fadeTimer = null;
        }
        if (this._springBoneRestoreTimer) {
            clearTimeout(this._springBoneRestoreTimer);
            this._springBoneRestoreTimer = null;
        }

        if (this.currentAction) {
            // paused action 上 fadeOut 无效（mixer 不 update paused action 的权重），
            // 直接立即清理，避免 500ms 后骨骼硬跳到 rest pose
            if (this.currentAction.paused) {
                this._releaseMixerAction(this.currentAction, this.vrmaMixer);
                this.currentAction = null;
                this.vrmaIsPlaying = false;
                this.isIdleAnimation = false;
                this._restorePhysics();
            } else {
                // 捕获要停止的 action，防止竞态条件（新 action 可能在定时器回调执行前启动）
                const actionAtStop = this.currentAction;
                this.currentAction.fadeOut(0.5);

                this._fadeTimer = setTimeout(() => {
                    if (this._disposed) return;
                    // 只有当 currentAction 仍然是 actionAtStop 时才执行清理（防止取消新启动的 action）
                    if (this.currentAction === actionAtStop) {
                        this._releaseMixerAction(actionAtStop, this.vrmaMixer);
                        this.currentAction = null;
                        this.vrmaIsPlaying = false;
                        this.isIdleAnimation = false;
                        this._fadeTimer = null;

                        // 动画停止后恢复物理
                        this._springBoneRestoreTimer = setTimeout(() => {
                            if (this.currentAction === null) {
                                this._restorePhysics();
                            }
                            this._springBoneRestoreTimer = null;
                        }, 100);
                    } else {
                        this._fadeTimer = null;
                    }
                }, 500);
            }
        } else {
            if (this.vrmaMixer) {
                this.vrmaMixer.stopAllAction();
                const root = this.vrmaMixer.getRoot();
                if (root) this.vrmaMixer.uncacheRoot(root);
            }
            this.vrmaIsPlaying = false;
            this.isIdleAnimation = false;
            this._restorePhysics();
        }
    }

    /**
     * 恢复物理系统并正确初始化 SpringBone
     * 在动画停止后调用
     */
    _restorePhysics() {
        if (!this.manager) return;

        const vrm = this.manager.currentModel?.vrm;

        // 恢复 autoUpdateHumanBones = true，让 vrm.update() 恢复正常的 humanoid 更新
        if (vrm?.humanoid) {
            vrm.humanoid.autoUpdateHumanBones = true;
        }

        // 方案3：不调用 reset() 和 setInitState()
        // 让 SpringBone 保持当前状态继续运行物理
    }

    toggleDebug() {
        this.debug = !this.debug;
        if (this.debug) {
            this._updateSkeletonHelper();
        } else {
            if (this.skeletonHelper) {
                this.manager.scene.remove(this.skeletonHelper);
                this.skeletonHelper = null;
            }
        }
    }

    _updateSkeletonHelper() {
        const vrm = this.manager.currentModel?.vrm;
        if (!vrm || !this.manager.scene) return;

        if (this.skeletonHelper) this.manager.scene.remove(this.skeletonHelper);

        this.skeletonHelper = new window.THREE.SkeletonHelper(vrm.scene);
        this.skeletonHelper.visible = true;
        this.manager.scene.add(this.skeletonHelper);
    }

    startLipSync(analyser) {
        this.analyser = analyser;
        this.lipSyncActive = true;
        // 清空一次性告警记录：换模型或重新开始 lip sync 时，允许新会话重新告警一次。
        this._lipSyncWarnedNames.clear();
        this.updateMouthExpressionMapping();
        // 惰性实例化共振峰分析器；类缺失（旧缓存页面未加载新脚本）时降级为 null，
        // _updateLipSync 会回退到旧的单通道音量驱动，保证向后兼容。
        // 构造/换绑一律包 try/catch：与 mmd-animation.startLipSync 对偶——分析器
        // 是锦上添花，任何异常都只该让口型退回旧路径，绝不能从 startLipSync 抛出去
        // 打断调用它的 scheduleAudioChunks（那会连带跳过本次音频块的排程记账）。
        if (analyser && typeof window !== 'undefined' && typeof window.FormantLipSyncAnalyzer === 'function') {
            try {
                if (!this._lipSyncAnalyzer) {
                    this._lipSyncAnalyzer = new window.FormantLipSyncAnalyzer(analyser);
                } else {
                    this._lipSyncAnalyzer.attach(analyser);
                    this._lipSyncAnalyzer.reset();
                }
            } catch (e) {
                console.warn('[VRM LipSync] FormantLipSyncAnalyzer 初始化失败，回退单通道口型', e);
                this._lipSyncAnalyzer = null;
            }
        } else {
            this._lipSyncAnalyzer = null;
        }
        if (this.analyser) {
            this.frequencyData = new Uint8Array(this.analyser.frequencyBinCount);
        } else {
            console.debug('[VRM LipSync] analyser为空，口型同步将不可用');
        }
    }
    stopLipSync() {
        this.lipSyncActive = false;
        this.resetMouthExpressions();
        this.analyser = null;
        if (this._lipSyncAnalyzer) {
            this._lipSyncAnalyzer.reset();
        }
        this.currentMouthWeight = 0;
    }
    updateMouthExpressionMapping() {
        const vrm = this.manager.currentModel?.vrm;
        if (!vrm?.expressionManager) return;

        let expressionNames = [];
        const exprs = vrm.expressionManager.expressions;
        if (exprs instanceof Map) {
            expressionNames = Array.from(exprs.keys());
        } else if (Array.isArray(exprs)) {
            expressionNames = exprs.map(e => e.expressionName || e.name || e.presetName).filter(n => n);
        } else if (typeof exprs === 'object') {
            expressionNames = Object.keys(exprs);
        }

        // 先清空再枚举。VRMManager 只在 this.animation 为空时才 new（vrm-manager.js
        // 的 _initModules），换模型复用同一个实例并重调本方法，而下面只在匹配成功时
        // 落值。不清的话，新模型没匹配上的元音会留着上一个模型的表情名，
        // _mouthExpressionName 拿到一个非空的陈旧名字就不会回退到 VRM 预设名——
        // setValue 打在新模型不存在的表情上被静默忽略，那个元音彻底不动。
        // 陈旧值比空值更糟，正是因为空值还能回退。
        for (const vowel of VRMAnimation.VOWEL_KEYS) this.mouthExpressions[vowel] = null;

        VRMAnimation.VOWEL_KEYS.forEach(vowel => {
            const match = expressionNames.find(name => name.toLowerCase() === vowel || name.toLowerCase().includes(vowel));
            if (match) this.mouthExpressions[vowel] = match;
        });

    }
    /**
     * 某元音本帧该写哪个表情名。
     *
     * updateMouthExpressionMapping 只在匹配成功时落映射，模型的 expressions
     * 结构不被它那三个分支识别时会一个都匹配不上；这时回退到 VRM 预设名本身
     * （'aa'/'ih'/…），与旧单通道路径的 `this.mouthExpressions.aa || 'aa'` 同源。
     *
     * 写入与清零必须共用这一个解析：清零侧若仍按"映射为空就跳过"处理，回退写进去
     * 的那些表情就没人清，stopLipSync 之后嘴型会卡在最后一帧。
     */
    _mouthExpressionName(vowel) {
        return this.mouthExpressions[vowel] || vowel;
    }

    resetMouthExpressions() {
        const vrm = this.manager.currentModel?.vrm;
        if (!vrm?.expressionManager) return;

        for (const vowel of VRMAnimation.VOWEL_KEYS) {
            const name = this._mouthExpressionName(vowel);
            try {
                vrm.expressionManager.setValue(name, 0);
            } catch (e) {
                console.warn(`[VRM LipSync] 重置表情失败: ${name}`, e);
            }
        }
    }
    _updateLipSync(delta) {
        if (!this.manager.currentModel?.vrm?.expressionManager) return;
        if (!this.analyser) return;

        const expressionManager = this.manager.currentModel.vrm.expressionManager;

        // 优先走五元音共振峰路径：分析器可用时，嘴不仅会"开多大"还会"开成什么形状"。
        if (this._lipSyncAnalyzer) {
            this._updateLipSyncFormant(expressionManager, delta);
            return;
        }

        // ---- 回退路径：旧的单通道音量驱动（仅写 aa）----
        // 当 FormantLipSyncAnalyzer 未加载（旧缓存页面）时保持原有行为，保证向后兼容。
        if (!this.frequencyData || this.frequencyData.length !== this.analyser.frequencyBinCount) {
            this.frequencyData = new Uint8Array(this.analyser.frequencyBinCount);
        }
        this.analyser.getByteFrequencyData(this.frequencyData);

        let lowFreqEnergy = 0;
        let midFreqEnergy = 0;
        const lowEnd = Math.floor(this.frequencyData.length * 0.1);
        const midEnd = Math.floor(this.frequencyData.length * 0.3);

        for (let i = 0; i < lowEnd; i++) lowFreqEnergy += this.frequencyData[i];
        for (let i = lowEnd; i < midEnd; i++) midFreqEnergy += this.frequencyData[i];

        lowFreqEnergy /= (lowEnd || 1);
        midFreqEnergy /= ((midEnd - lowEnd) || 1);

        const volume = Math.max(lowFreqEnergy, midFreqEnergy * 0.5);
        const targetWeight = Math.min(1.0, volume / 128.0);

        this.currentMouthWeight += (targetWeight - this.currentMouthWeight) * (12.0 * delta);
        this._applyMouthOpen(expressionManager, Math.max(0, this.currentMouthWeight));
    }

    _applyMouthOpen(expressionManager, mouthOpen) {
        const mouthOpenName = this._mouthExpressionName('aa');

        // 待机 VRMA 的 mixer.update 可能在本帧已写入 ih/ou/ee/oh 等口型轨道；
        // _updateLipSync 在 mixer 之后执行，但只覆盖 aa，剩余四个元音残留会与 aa
        // 叠加成混合口型。这里在写入 aa 之前先把其他口型表情置 0，确保语音口型同步
        // 期间嘴部完全由 lip sync 驱动，不被待机动作的口型轨道影响。
        for (const vowel of VRMAnimation.VOWEL_KEYS) {
            if (vowel === 'aa') continue;
            const name = this._mouthExpressionName(vowel);
            try {
                expressionManager.setValue(name, 0);
            } catch (e) {
                if (!this._lipSyncWarnedNames.has(name)) {
                    this._lipSyncWarnedNames.add(name);
                    console.warn(`[VRM LipSync] 重置口型表情失败: ${name}`, e);
                }
            }
        }

        try {
            expressionManager.setValue(mouthOpenName, mouthOpen);
        } catch (e) {
            if (!this._lipSyncWarnedNames.has(mouthOpenName)) {
                this._lipSyncWarnedNames.add(mouthOpenName);
                console.warn(`[VRM LipSync] 设置表情失败: ${mouthOpenName}`, e);
            }
        }
    }

    /**
     * 五元音共振峰口型驱动。由 FormantLipSyncAnalyzer 产出限幅、平滑后的
     * 五元音目标权重，这里负责写入对应 blendshape。
     *
     * 与旧单通道路径不同，这里五个元音每帧都被显式写入（含 0），因此天然
     * 覆盖了待机 VRMA 可能残留的口型轨道，无需单独的"先清零"步骤——
     * 未激活的元音本帧目标就是 0。
     */
    _updateLipSyncFormant(expressionManager, delta) {
        const weights = this._lipSyncAnalyzer.update(delta);

        for (const vowel of VRMAnimation.VOWEL_KEYS) {
            // 与 resetMouthExpressions 共用同一个名字解析——写入集必须等于清零集。
            const name = this._mouthExpressionName(vowel);
            const target = weights[vowel] ?? 0;
            try {
                expressionManager.setValue(name, target);
            } catch (e) {
                if (!this._lipSyncWarnedNames.has(name)) {
                    this._lipSyncWarnedNames.add(name);
                    console.warn(`[VRM LipSync] 设置口型表情失败: ${name}`, e);
                }
            }
        }
    }

    reset() {
        if (this._fadeTimer) {
            clearTimeout(this._fadeTimer);
            this._fadeTimer = null;
        }
        if (this._springBoneRestoreTimer) {
            clearTimeout(this._springBoneRestoreTimer);
            this._springBoneRestoreTimer = null;
        }
        if (this._outgoingStopTimers && this._outgoingStopTimers.size > 0) {
            for (const id of this._outgoingStopTimers) clearTimeout(id);
            this._outgoingStopTimers.clear();
        }

        this._skinnedMeshes = [];
        this._cachedSceneUuid = null;

        if (this.vrmaMixer) {
            this.vrmaMixer.stopAllAction();
            const root = this.vrmaMixer.getRoot();
            if (root) {
                this.vrmaMixer.uncacheRoot(root);
            }
            this.vrmaMixer = null;
        }

        this.currentAction = null;
        this.vrmaIsPlaying = false;
        this.isIdleAnimation = false;
    }

    dispose() {
        this._disposed = true;
        this.reset();
        this.stopLipSync();
        if (this.skeletonHelper) {
            this.manager.scene.remove(this.skeletonHelper);
            this.skeletonHelper = null;
        }
    }
}

window.VRMAnimation = VRMAnimation;
