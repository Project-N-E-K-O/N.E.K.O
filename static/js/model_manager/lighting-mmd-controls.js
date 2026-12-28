/* VRM lighting/outline controls and MMD lighting/rendering settings for model_manager. */
(function (root) {
    'use strict';

    function createModelManagerLightingMmdControls(deps = {}) {
        const doc = deps.document || root.document;
        const win = deps.window || root;
        const storage = deps.localStorage || root.localStorage;
        const setTimer = deps.setTimeout || root.setTimeout.bind(root);
        const requestHelper = deps.requestHelper
            || (typeof RequestHelper !== 'undefined' ? RequestHelper : root.RequestHelper);
        const getVrmManager = deps.getVrmManager || (() => null);
        const getCurrentModelType = deps.getCurrentModelType || (() => '');
        const getCurrentLive3dSubType = deps.getCurrentLive3dSubType || (() => '');
        const getCharacterName = deps.getCharacterName || (async () => '');
        const updateMmdOutlineStatusText = deps.updateMmdOutlineStatusText || (() => {});

        // Match config/character_defaults.py without changing physics or idle motions.
        const defaultMmdControls = {
            lighting: { ambientIntensity: 3, ambientColor: '#aaaaaa', directionalIntensity: 2, directionalColor: '#ffffff' },
            rendering: { toneMapping: 7, exposure: 1, outline: true }
        };
        let internalMmdSettingsLoadPromise = null;
        const getMmdSettingsLoadPromise = deps.getMmdSettingsLoadPromise
            || (() => internalMmdSettingsLoadPromise);
        const setMmdSettingsLoadPromise = deps.setMmdSettingsLoadPromise
            || ((promise) => { internalMmdSettingsLoadPromise = promise; });

        const mmdAmbientIntensitySlider = deps.mmdAmbientIntensitySlider !== undefined
            ? deps.mmdAmbientIntensitySlider
            : doc.getElementById('mmd-ambient-intensity-slider');
        const mmdAmbientColorPicker = deps.mmdAmbientColorPicker !== undefined
            ? deps.mmdAmbientColorPicker
            : doc.getElementById('mmd-ambient-color-picker');
        const mmdDirectionalIntensitySlider = deps.mmdDirectionalIntensitySlider !== undefined
            ? deps.mmdDirectionalIntensitySlider
            : doc.getElementById('mmd-directional-intensity-slider');
        const mmdDirectionalColorPicker = deps.mmdDirectionalColorPicker !== undefined
            ? deps.mmdDirectionalColorPicker
            : doc.getElementById('mmd-directional-color-picker');
        const mmdTonemappingSelect = deps.mmdTonemappingSelect !== undefined
            ? deps.mmdTonemappingSelect
            : doc.getElementById('mmd-tonemapping-select');
        const mmdExposureSlider = deps.mmdExposureSlider !== undefined
            ? deps.mmdExposureSlider
            : doc.getElementById('mmd-exposure-slider');
        const mmdOutlineToggle = deps.mmdOutlineToggle !== undefined
            ? deps.mmdOutlineToggle
            : doc.getElementById('mmd-outline-toggle');

        // VRM 描边粗细 — 共用 helper
        function applyVrmOutlineWidth(scale) {
            const label = doc.getElementById('vrm-outline-width-value');
            if (label) label.textContent = scale.toFixed(2);
            const vrmManager = getVrmManager();
            if (vrmManager?.core?.applyOutlineWidth) {
                vrmManager.core.applyOutlineWidth(scale);
                return;
            }
            if (!vrmManager?.currentModel?.vrm?.scene) return;
            vrmManager.currentModel.vrm.scene.traverse((object) => {
                if (!object.isMesh && !object.isSkinnedMesh) return;
                const mats = Array.isArray(object.material) ? object.material : [object.material];
                mats.forEach(mat => {
                    if (!mat || !(mat._isOutline || mat.isOutline)) return;
                    if (mat._originalOutlineWidthFactor === undefined) {
                        mat._originalOutlineWidthFactor = mat.outlineWidthFactor !== undefined ? mat.outlineWidthFactor : 0.002;
                    }
                    if (mat.outlineWidthFactor !== undefined) {
                        mat.outlineWidthFactor = mat._originalOutlineWidthFactor * scale;
                        mat.needsUpdate = true;
                    }
                });
            });
        }

        function bindVrmLightingControls() {
            doc.getElementById('vrm-reset-lighting')?.addEventListener('click', () => {
                applyLightingValues({ outlineWidthScale: 1, ...win.VRM_DEFAULT_LIGHTING });
                win.hasUnsavedChanges = true;
            });
            // VRM 打光控制 (已简化)
            const ambientLightSlider = doc.getElementById('ambient-light-slider');
            const mainLightSlider = doc.getElementById('main-light-slider');
            const exposureSlider = doc.getElementById('exposure-slider');
            const tonemappingSelect = doc.getElementById('tonemapping-select');
            const ambientLightValue = doc.getElementById('ambient-light-value');
            const mainLightValue = doc.getElementById('main-light-value');
            const exposureValue = doc.getElementById('exposure-value');

            // 隐藏的辅助光控件 (保留引用以防报错，但不添加逻辑或保持静默)
            const fillLightSlider = doc.getElementById('fill-light-slider');
            const rimLightSlider = doc.getElementById('rim-light-slider');
            const topLightSlider = doc.getElementById('top-light-slider');
            const bottomLightSlider = doc.getElementById('bottom-light-slider');
            const fillLightValue = doc.getElementById('fill-light-value');
            const rimLightValue = doc.getElementById('rim-light-value');
            const topLightValue = doc.getElementById('top-light-value');
            const bottomLightValue = doc.getElementById('bottom-light-value');

            // 环境光滑块
            if (ambientLightSlider && ambientLightValue) {
                ambientLightSlider.addEventListener('input', (e) => {
                    const value = parseFloat(e.target.value);
                    ambientLightValue.textContent = value.toFixed(2);
                    const vrmManager = getVrmManager();
                    if (vrmManager && vrmManager.ambientLight) {
                        vrmManager.ambientLight.intensity = value;
                    }
                    win.hasUnsavedChanges = true;
                });
            }

            // 主光源滑块
            if (mainLightSlider && mainLightValue) {
                mainLightSlider.addEventListener('input', (e) => {
                    const value = parseFloat(e.target.value);
                    mainLightValue.textContent = value.toFixed(2);
                    const vrmManager = getVrmManager();
                    if (vrmManager && vrmManager.mainLight) {
                        vrmManager.mainLight.intensity = value;
                    }
                    win.hasUnsavedChanges = true;
                });
            }

            // 补光滑块
            if (fillLightSlider && fillLightValue) {
                fillLightSlider.addEventListener('input', (e) => {
                    const value = parseFloat(e.target.value);
                    fillLightValue.textContent = value.toFixed(2);
                    const vrmManager = getVrmManager();
                    if (vrmManager && vrmManager.fillLight) {
                        vrmManager.fillLight.intensity = value;
                    }
                });
            }

            // 轮廓光滑块
            if (rimLightSlider && rimLightValue) {
                rimLightSlider.addEventListener('input', (e) => {
                    const value = parseFloat(e.target.value);
                    rimLightValue.textContent = value.toFixed(2);
                    const vrmManager = getVrmManager();
                    if (vrmManager && vrmManager.rimLight) {
                        vrmManager.rimLight.intensity = value;
                    }
                });
            }

            // 顶光滑块
            if (topLightSlider && topLightValue) {
                topLightSlider.addEventListener('input', (e) => {
                    const value = parseFloat(e.target.value);
                    topLightValue.textContent = value.toFixed(2);
                    const vrmManager = getVrmManager();
                    if (vrmManager && vrmManager.topLight) {
                        vrmManager.topLight.intensity = value;
                    }
                });
            }

            // 底光滑块
            if (bottomLightSlider && bottomLightValue) {
                bottomLightSlider.addEventListener('input', (e) => {
                    const value = parseFloat(e.target.value);
                    bottomLightValue.textContent = value.toFixed(2);
                    const vrmManager = getVrmManager();
                    if (vrmManager && vrmManager.bottomLight) {
                        vrmManager.bottomLight.intensity = value;
                    }
                });
            }

            // 曝光滑块
            if (exposureSlider && exposureValue) {
                exposureSlider.addEventListener('input', (e) => {
                    const value = parseFloat(e.target.value);
                    exposureValue.textContent = value.toFixed(2);
                    const vrmManager = getVrmManager();
                    if (vrmManager && vrmManager.renderer) {
                        vrmManager.renderer.toneMappingExposure = value;
                    }
                    win.hasUnsavedChanges = true;
                });
            }

            // 色调映射选择器
            if (tonemappingSelect) {
                tonemappingSelect.addEventListener('change', (e) => {
                    const value = parseInt(e.target.value);
                    const vrmManager = getVrmManager();
                    if (vrmManager && vrmManager.renderer) {
                        vrmManager.renderer.toneMapping = value;
                        // 需要更新材质才能生效
                        if (vrmManager.currentModel?.vrm?.scene) {
                            vrmManager.currentModel.vrm.scene.traverse((obj) => {
                                if (obj.material) {
                                    obj.material.needsUpdate = true;
                                }
                            });
                        }
                    }
                    // 无色调映射时禁用曝光滑块
                    const isNoToneMapping = value === 0;
                    if (exposureSlider) {
                        exposureSlider.disabled = isNoToneMapping;
                        exposureSlider.style.opacity = isNoToneMapping ? '0.5' : '1';
                    }
                    if (exposureValue) {
                        exposureValue.style.opacity = isNoToneMapping ? '0.5' : '1';
                    }
                    win.hasUnsavedChanges = true;
                });
            }

            const vrmOutlineWidthSlider = doc.getElementById('vrm-outline-width-slider');
            if (vrmOutlineWidthSlider) {
                vrmOutlineWidthSlider.addEventListener('input', (e) => {
                    applyVrmOutlineWidth(parseFloat(e.target.value));
                    win.hasUnsavedChanges = true;
                });
            }
        }

        // ==================== MMD 控件事件绑定 ====================
        function setupMmdControlBindings() {
            doc.getElementById('mmd-reset-lighting')?.addEventListener('click', () => {
                loadMmdSettingsToUI(defaultMmdControls);
                // Reset explicitly chooses every default, even when already displayed.
                if (failedMmdLoad) failedMmdLoad.resetAll = true;
                applyMmdSettings();
                win.hasUnsavedChanges = true;
            });
            // --- MMD 光照 ---
            const mmdLightSliders = [
                { el: mmdAmbientIntensitySlider, field: 'ambientIntensity', valId: 'mmd-ambient-intensity-value', fmt: v => v.toFixed(1) },
                { el: mmdDirectionalIntensitySlider, field: 'directionalIntensity', valId: 'mmd-directional-intensity-value', fmt: v => v.toFixed(1) },
                { el: mmdExposureSlider, field: 'exposure', valId: 'mmd-exposure-value', fmt: v => v.toFixed(2) }
            ];
            mmdLightSliders.forEach(({ el, field, valId, fmt }) => {
                if (el) {
                    el.addEventListener('input', (e) => {
                        failedMmdLoad?.edited.add(field);
                        const v = parseFloat(e.target.value);
                        const valEl = doc.getElementById(valId);
                        if (valEl) valEl.textContent = fmt ? fmt(v) : v;
                        applyMmdSettings();
                        win.hasUnsavedChanges = true;
                    });
                }
            });

            // 颜色选择器
            [
                { el: mmdAmbientColorPicker, field: 'ambientColor', valId: 'mmd-ambient-color-value' },
                { el: mmdDirectionalColorPicker, field: 'directionalColor', valId: 'mmd-directional-color-value' }
            ].forEach(({ el, field, valId }) => {
                if (el) {
                    el.addEventListener('input', (e) => {
                        failedMmdLoad?.edited.add(field);
                        const valEl = doc.getElementById(valId);
                        if (valEl) valEl.textContent = e.target.value;
                        applyMmdSettings();
                        win.hasUnsavedChanges = true;
                    });
                }
            });

            // 色调映射
            if (mmdTonemappingSelect) {
                mmdTonemappingSelect.addEventListener('change', (e) => {
                    failedMmdLoad?.edited.add('toneMapping');
                    applyMmdSettings();
                    // 无色调映射时禁用曝光滑块
                    const value = parseInt(e.target.value);
                    const isNoToneMapping = value === 0;
                    if (mmdExposureSlider) {
                        mmdExposureSlider.disabled = isNoToneMapping;
                        mmdExposureSlider.style.opacity = isNoToneMapping ? '0.5' : '1';
                    }
                    const mmdExposureValue = doc.getElementById('mmd-exposure-value');
                    if (mmdExposureValue) {
                        mmdExposureValue.style.opacity = isNoToneMapping ? '0.5' : '1';
                    }
                    win.hasUnsavedChanges = true;
                });
            }

            // 描边开关
            if (mmdOutlineToggle) {
                mmdOutlineToggle.addEventListener('change', () => {
                    failedMmdLoad?.edited.add('outline');
                    updateMmdOutlineStatusText();
                    applyMmdSettings();
                    win.hasUnsavedChanges = true;
                });
            }

            // 像素比例、物理、鼠标跟踪 已移至 popup-ui 统一控制
        }

        // Save only controls populated for this window's card. The shared cache
        // may have been updated by another character, including during a load.
        let loadedMmdOwner = null;
        let failedMmdLoad = null;
        let activeMmdRequest = null;
        function getMmdSettingsUid(characterName) {
            return activeMmdRequest?.characterName === characterName ? activeMmdRequest.uid : null;
        }
        function collectMmdSettings(characterName) {
            if (characterName && loadedMmdOwner !== characterName) {
                throw new Error('MMD settings have not loaded for this character');
            }
            const uid = characterName && getMmdSettingsUid(characterName);
            return {
                ...(uid ? { expected_character_uid: uid } : {}),
                lighting: {
                    ambientIntensity: mmdAmbientIntensitySlider ? parseFloat(mmdAmbientIntensitySlider.value) : 3,
                    ambientColor: mmdAmbientColorPicker ? mmdAmbientColorPicker.value : '#aaaaaa',
                    directionalIntensity: mmdDirectionalIntensitySlider ? parseFloat(mmdDirectionalIntensitySlider.value) : 2,
                    directionalColor: mmdDirectionalColorPicker ? mmdDirectionalColorPicker.value : '#ffffff'
                },
                rendering: {
                    toneMapping: mmdTonemappingSelect ? parseInt(mmdTonemappingSelect.value) : 0,
                    exposure: mmdExposureSlider ? parseFloat(mmdExposureSlider.value) : 1.0,
                    outline: mmdOutlineToggle ? mmdOutlineToggle.checked : true
                }
                // physics 和 cursorFollow 由 popup-ui 统一控制，不在此收集
            };
        }

        function applyMmdSettings() {
            const settings = collectMmdSettings();
            if (win.mmdManager) {
                if (typeof win.mmdManager.applySettings === 'function') {
                    win.mmdManager.applySettings(settings);
                }
            }
            // Merge into existing localStorage to preserve popup-ui fields (physics, pixelRatio, cursorFollow)
            try {
                const existing = JSON.parse(storage.getItem('mmdSettings') || '{}');
                if (settings.lighting) existing.lighting = settings.lighting;
                if (settings.rendering) {
                    existing.rendering = Object.assign(existing.rendering || {}, settings.rendering);
                }
                storage.setItem('mmdSettings', JSON.stringify(existing));
            } catch (e) { /* ignore */ }
        }

        function loadMmdSettingsToUI(settings) {
            try {
                const s = settings ?? defaultMmdControls;
                if (s.lighting) {
                    if (mmdAmbientIntensitySlider && s.lighting.ambientIntensity != null) {
                        mmdAmbientIntensitySlider.value = s.lighting.ambientIntensity;
                        const el = doc.getElementById('mmd-ambient-intensity-value');
                        if (el) el.textContent = s.lighting.ambientIntensity.toFixed ? s.lighting.ambientIntensity.toFixed(1) : s.lighting.ambientIntensity;
                    }
                    if (mmdAmbientColorPicker && s.lighting.ambientColor) {
                        mmdAmbientColorPicker.value = s.lighting.ambientColor;
                        const el = doc.getElementById('mmd-ambient-color-value');
                        if (el) el.textContent = s.lighting.ambientColor;
                    }
                    if (mmdDirectionalIntensitySlider && s.lighting.directionalIntensity != null) {
                        mmdDirectionalIntensitySlider.value = s.lighting.directionalIntensity;
                        const el = doc.getElementById('mmd-directional-intensity-value');
                        if (el) el.textContent = s.lighting.directionalIntensity.toFixed ? s.lighting.directionalIntensity.toFixed(1) : s.lighting.directionalIntensity;
                    }
                    if (mmdDirectionalColorPicker && s.lighting.directionalColor) {
                        mmdDirectionalColorPicker.value = s.lighting.directionalColor;
                        const el = doc.getElementById('mmd-directional-color-value');
                        if (el) el.textContent = s.lighting.directionalColor;
                    }
                }
                if (s.rendering) {
                    if (mmdTonemappingSelect && s.rendering.toneMapping != null) {
                        // 统一使用数值类型，避免字符串和数字混用
                        const toneMappingValue = Number(s.rendering.toneMapping);
                        mmdTonemappingSelect.value = toneMappingValue.toString();
                        // 根据色调映射设置曝光滑块禁用状态
                        const isNoToneMapping = toneMappingValue === 0;
                        if (mmdExposureSlider) {
                            mmdExposureSlider.disabled = isNoToneMapping;
                            mmdExposureSlider.style.opacity = isNoToneMapping ? '0.5' : '1';
                        }
                        const mmdExposureValue = doc.getElementById('mmd-exposure-value');
                        if (mmdExposureValue) {
                            mmdExposureValue.style.opacity = isNoToneMapping ? '0.5' : '1';
                        }
                    }
                    if (mmdExposureSlider && s.rendering.exposure != null) {
                        mmdExposureSlider.value = s.rendering.exposure;
                        const el = doc.getElementById('mmd-exposure-value');
                        if (el) el.textContent = s.rendering.exposure.toFixed(2);
                    }
                    if (mmdOutlineToggle && s.rendering.outline != null) {
                        mmdOutlineToggle.checked = s.rendering.outline;
                        updateMmdOutlineStatusText();
                    }
                }
                // physics 和 cursorFollow 由 popup-ui 统一控制，不在此加载
                return true;
            } catch (e) {
                console.warn('[MMD Settings] 加载UI设置失败:', e);
                return false;
            }
        }

        // Retry only ordinary loads that displayed defaults. Failed cross-card
        // restores still require the full model and physics reload.
        async function retryMmdSettingsForSave(characterName, isCurrentPreview) {
            const failure = failedMmdLoad;
            if (!failure || failure.characterName !== characterName || failure.stale()) return;
            const result = await fetchMmdSettings(characterName, failure.uid);
            if (failure !== failedMmdLoad || failure.stale() || !isCurrentPreview()) return;
            if (!result?.settings.lighting || !result.settings.rendering) return;

            // Read after the request so edits made during the retry also win.
            const local = collectMmdSettings();
            const merged = {};
            for (const section of ['lighting', 'rendering']) {
                merged[section] = { ...defaultMmdControls[section], ...result.settings[section] };
                for (const [key, value] of Object.entries(local[section])) {
                    if (failure.resetAll || failure.edited.has(key)) {
                        merged[section][key] = value;
                    }
                }
            }
            if (!loadMmdSettingsToUI(merged)) {
                loadMmdSettingsToUI(local);
                return;
            }
            applyMmdSettings();
            activeMmdRequest.uid = result.uid;
            loadedMmdOwner = characterName;
            failedMmdLoad = null;
        }

        async function fetchMmdSettings(characterName, expectedUid, restoreOwner) {
            const result = await requestHelper.fetchJson(
                `/api/characters/catgirl/${encodeURIComponent(characterName)}/mmd_settings`
            );
            if (restoreOwner && result?.success &&
                (restoreOwner.name !== characterName || restoreOwner.uid !== (result.character_uid || null))) {
                restoreOwner.changed = true;
                return null;
            }
            if (!result?.success || !result.settings || (expectedUid && result.character_uid !== expectedUid)) return null;
            return { characterName, uid: result.character_uid, settings: result.settings };
        }

        /**
         * 从服务器加载MMD设置并应用到UI和场景
         * 在切换到MMD模式时调用
         * @returns {Promise} 设置加载完成的 Promise
         */
        function loadMmdSettingsFromServer({ ordinaryFor, restoreFor, isSuperseded = () => false, mmdSnapshot, expectedUid, restoreOwner } = {}) {
            if (isSuperseded()) return Promise.resolve(false);
            const existingPromise = getMmdSettingsLoadPromise();
            if (existingPromise && !restoreFor && !restoreOwner && activeMmdRequest && !activeMmdRequest.restoreFor &&
                activeMmdRequest.ordinaryFor === ordinaryFor && activeMmdRequest.uid === expectedUid &&
                !activeMmdRequest.isSuperseded()) {
                return existingPromise;
            }
            // Publish the new owner immediately. The old response and its delayed
            // scene update must not apply while the next load waits its turn.
            const request = { ordinaryFor, restoreFor, isSuperseded, characterName: restoreFor || ordinaryFor, uid: expectedUid };
            activeMmdRequest = request;
            const stale = () => request !== activeMmdRequest || isSuperseded();
            loadedMmdOwner = null;
            failedMmdLoad = null;
            const nextPromise = (async () => {
                let characterName = restoreFor || ordinaryFor;
                try {
                    if (existingPromise) {
                        await existingPromise;
                        if (stale()) return false;
                    }
                    // 优先使用 getCharacterName() 获取角色名，fallback 到 DOM
                    characterName ||= await getCharacterName();
                    if (!characterName) {
                        characterName = doc.getElementById('lanlan-name')?.textContent?.trim();
                    }
                    if (!characterName) return false;
                    request.characterName = characterName;
                    const result = await fetchMmdSettings(characterName, expectedUid, restoreOwner);
                    if (stale() || !result) return false;
                    request.uid = result.uid;
                    if (mmdSnapshot && (mmdSnapshot.characterName !== characterName || mmdSnapshot.uid !== result.uid ||
                        (mmdSnapshot.settings.physics?.enabled ?? true) !== (result.settings.physics?.enabled ?? true))) {
                        return false;
                    }
                    const settings = result.settings;
                    if (!settings.lighting || !settings.rendering) return false;
                    const restored = {
                        ...settings,
                        lighting: { ...defaultMmdControls.lighting, ...settings.lighting },
                        rendering: { ...defaultMmdControls.rendering, ...settings.rendering }
                    };
                    // applySettings can toggle the flag, but only loadModel creates the physics engine.
                    if (restoreFor && restored.physics?.enabled && !win.mmdManager?.currentModel?.physics) return false;
                    if (!loadMmdSettingsToUI(restored)) return false;
                    try {
                        storage.setItem('mmdSettings', JSON.stringify(restored));
                    } catch (error) {
                        if (restoreFor) throw error;
                        console.warn('[MMD Settings] Cannot cache settings', error);
                    }
                    if (restoreFor) {
                        win.mmdManager?.applySettings?.(restored);
                    } else {
                        // Apply only if this card still owns the controls after scene initialization.
                        setTimer(() => {
                            if (!stale() && loadedMmdOwner === characterName) applyMmdSettings();
                        }, 500);
                    }
                    loadedMmdOwner = characterName;
                    return true;
                } catch (e) {
                    console.warn('[MMD Settings] 加载角色设置失败:', e);
                    return false;
                } finally {
                    if (!restoreFor && !loadedMmdOwner && !stale()) {
                        if (loadMmdSettingsToUI(defaultMmdControls) && characterName) {
                            failedMmdLoad = { characterName, stale, edited: new Set(), uid: request.uid };
                        }
                    }
                }
            })().finally(() => {
                if (request === activeMmdRequest) setMmdSettingsLoadPromise(null);
            });
            setMmdSettingsLoadPromise(nextPromise);
            return nextPromise;
        }

        // 应用打光值到UI和场景
        function applyLightingValues(lighting, { requireReady = false } = {}) {
            // 【修复】非 VRM 子类型不应用 VRM 打光配置：
            // MMD 子类型时 switchModelDisplay 会跳过 VRM 初始化（避免 sister1.0 闪现），
            // 此时 vrmManager.ambientLight 等永远不存在，若继续执行会陷入每 100ms 的
            // setTimeout 重试循环，造成后台定时器长期挂起。
            if (getCurrentModelType() !== 'live3d' || getCurrentLive3dSubType() === 'mmd') {
                return;
            }
            const ui = {
                ambientLightSlider: doc.getElementById('ambient-light-slider'),
                mainLightSlider: doc.getElementById('main-light-slider'),
                exposureSlider: doc.getElementById('exposure-slider'),
                tonemappingSelect: doc.getElementById('tonemapping-select'),
                ambientLightValue: doc.getElementById('ambient-light-value'),
                mainLightValue: doc.getElementById('main-light-value'),
                exposureValue: doc.getElementById('exposure-value'),
                fillLightSlider: doc.getElementById('fill-light-slider'),
                rimLightSlider: doc.getElementById('rim-light-slider'),
                topLightSlider: doc.getElementById('top-light-slider'),
                bottomLightSlider: doc.getElementById('bottom-light-slider'),
                fillLightValue: doc.getElementById('fill-light-value'),
                rimLightValue: doc.getElementById('rim-light-value'),
                topLightValue: doc.getElementById('top-light-value'),
                bottomLightValue: doc.getElementById('bottom-light-value'),
                vrmOutlineWidthSlider: doc.getElementById('vrm-outline-width-slider')
            };

            const vrmManager = getVrmManager();
            // 确保光照已经初始化，如果没有则等待一小段时间
            if (!vrmManager?.ambientLight || !vrmManager?.mainLight || !vrmManager?.fillLight || !vrmManager?.rimLight) {
                if (requireReady) return false;
                // 如果光照未初始化，延迟重试
                setTimer(() => {
                    applyLightingValues(lighting);
                }, 100);
                return;
            }

            if (ui.ambientLightSlider && ui.ambientLightValue) {
                ui.ambientLightSlider.value = lighting.ambient;
                ui.ambientLightValue.textContent = lighting.ambient.toFixed(2);
                if (vrmManager.ambientLight) {
                    vrmManager.ambientLight.intensity = lighting.ambient;
                }
            }
            if (ui.mainLightSlider && ui.mainLightValue) {
                ui.mainLightSlider.value = lighting.main;
                ui.mainLightValue.textContent = lighting.main.toFixed(2);
                if (vrmManager.mainLight) {
                    vrmManager.mainLight.intensity = lighting.main;
                }
            }
            if (ui.fillLightSlider && ui.fillLightValue) {
                const fillValue = lighting.fill ?? 0.0;
                ui.fillLightSlider.value = fillValue;
                ui.fillLightValue.textContent = fillValue.toFixed(2);
                if (vrmManager.fillLight) {
                    vrmManager.fillLight.intensity = fillValue;
                }
            }
            if (ui.rimLightSlider && ui.rimLightValue) {
                const rimValue = lighting.rim ?? 0.0;
                ui.rimLightSlider.value = rimValue;
                ui.rimLightValue.textContent = rimValue.toFixed(2);
                if (vrmManager.rimLight) {
                    vrmManager.rimLight.intensity = rimValue;
                }
            }
            if (ui.topLightSlider && ui.topLightValue) {
                const topValue = lighting.top ?? 0.0;
                ui.topLightSlider.value = topValue;
                ui.topLightValue.textContent = topValue.toFixed(2);
                if (vrmManager.topLight) {
                    vrmManager.topLight.intensity = topValue;
                }
            }
            if (ui.bottomLightSlider && ui.bottomLightValue) {
                const bottomValue = lighting.bottom ?? 0.0;
                ui.bottomLightSlider.value = bottomValue;
                ui.bottomLightValue.textContent = bottomValue.toFixed(2);
                if (vrmManager.bottomLight) {
                    vrmManager.bottomLight.intensity = bottomValue;
                }
            }
            if (ui.exposureSlider && ui.exposureValue && lighting.exposure !== undefined) {
                ui.exposureSlider.value = lighting.exposure;
                ui.exposureValue.textContent = lighting.exposure.toFixed(2);
                if (vrmManager.renderer) {
                    vrmManager.renderer.toneMappingExposure = lighting.exposure;
                }
            }
            if (ui.tonemappingSelect && lighting.toneMapping !== undefined) {
                // 统一使用数值类型，避免字符串和数字混用
                const toneMappingValue = Number(lighting.toneMapping);
                ui.tonemappingSelect.value = toneMappingValue.toString();
                if (vrmManager.renderer) {
                    vrmManager.renderer.toneMapping = toneMappingValue;
                }
                // 根据色调映射设置曝光滑块禁用状态
                const isNoToneMapping = toneMappingValue === 0;
                if (ui.exposureSlider) {
                    ui.exposureSlider.disabled = isNoToneMapping;
                    ui.exposureSlider.style.opacity = isNoToneMapping ? '0.5' : '1';
                }
                if (ui.exposureValue) {
                    ui.exposureValue.style.opacity = isNoToneMapping ? '0.5' : '1';
                }
            }

            // 恢复描边粗细
            if (ui.vrmOutlineWidthSlider && lighting.outlineWidthScale !== undefined) {
                const scale = Number(lighting.outlineWidthScale);
                if (!Number.isNaN(scale)) {
                    ui.vrmOutlineWidthSlider.value = scale;
                    applyVrmOutlineWidth(scale);
                }
            }

            // 强制渲染一次，确保光照立即生效
            if (vrmManager?.renderer && vrmManager?.scene && vrmManager?.camera) {
                vrmManager.renderer.render(vrmManager.scene, vrmManager.camera);
            }
        }

        return {
            applyVrmOutlineWidth,
            bindVrmLightingControls,
            setupMmdControlBindings,
            collectMmdSettings,
            getMmdSettingsUid,
            retryMmdSettingsForSave,
            applyMmdSettings,
            loadMmdSettingsToUI,
            fetchMmdSettings,
            loadMmdSettingsFromServer,
            applyLightingValues,
        };
    }

    root.createModelManagerLightingMmdControls = createModelManagerLightingMmdControls;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createModelManagerLightingMmdControls };
    }
})(typeof window !== 'undefined' ? window : globalThis);
