/* MMD model and VMD animation delete modal controllers for model_manager. */
(function (root) {
    'use strict';

    function createModelManagerMmdDeleteModals(deps = {}) {
        const doc = deps.document || root.document;
        const win = deps.window || root;
        const requestHelper = deps.requestHelper
            || (typeof RequestHelper !== 'undefined' ? RequestHelper : root.RequestHelper);
        const showConfirmFn = deps.showConfirm
            || ((...args) => (typeof showConfirm === 'function' ? showConfirm : root.showConfirm)(...args));
        const showStatusFn = deps.showStatus || (() => {});
        const t = deps.t || ((_key, fallback) => fallback);
        const focusController = deps.focusController;
        const getMmdModelSelect = deps.getMmdModelSelect || (() => null);
        const getMmdAnimationSelect = deps.getMmdAnimationSelect || (() => null);
        const getPlayMmdAnimationBtn = deps.getPlayMmdAnimationBtn || (() => null);
        const getDeleteMmdAnimationBtn = deps.getDeleteMmdAnimationBtn || (() => null);
        const loadMMDModels = deps.loadMMDModels || (async () => {});
        const loadMMDAnimations = deps.loadMMDAnimations || (async () => {});
        const updateMMDAnimationSelectButtonText = deps.updateMMDAnimationSelectButtonText || (() => {});
        const updateMMDAnimationPlayButtonIcon = deps.updateMMDAnimationPlayButtonIcon || (() => {});
        const resetMmdPlaybackState = deps.resetMmdPlaybackState || (() => {});

        // 弹窗开着时也可能切语言：同时写上 data-i18n，由 updatePageTexts 重译，不用另挂监听
        function setLocalizedText(element, key, fallback, params) {
            element.textContent = t(key, fallback, params);
            element.setAttribute('data-i18n', key);
            if (params) element.setAttribute('data-i18n-params', JSON.stringify(params));
            else element.removeAttribute('data-i18n-params');
        }

        function showDeleteResult(message, successCount, failCount, unconfirmedCount) {
            if (unconfirmedCount) {
                const warning = t('live2d.deleteUnconfirmed', '有 {{count}} 项删除结果未确认，请先核对列表。', { count: unconfirmedCount });
                showStatusFn([message, warning].filter(Boolean).join(' '), 5000, 'warning');
            } else if (message) {
                const tone = !successCount ? 'error' : failCount ? 'warning' : 'ok';
                showStatusFn(message, 3000, tone);
            }
        }

        // ======================== MMD 模型删除 ========================

        const deleteMMDModelBtn = doc.getElementById('delete-mmd-model-btn');
        const deleteMMDModelModal = doc.getElementById('delete-mmd-model-modal');
        const mmdUserModelList = doc.getElementById('mmd-user-model-list');
        const confirmDeleteMMDBtn = doc.getElementById('confirm-delete-mmd-btn');
        const cancelDeleteMMDBtn = doc.getElementById('cancel-delete-mmd-btn');
        const closeDeleteMMDModal = doc.getElementById('close-delete-mmd-modal');
        const selectedDeleteMMDModels = new Set();
        let deleteMMDModelModalGeneration = 0;

        function showDeleteMMDModelModal() {
            if (deleteMMDModelModal) {
                deleteMMDModelModalGeneration++;
                deleteMMDModelModal.style.removeProperty('display');
                deleteMMDModelModal.classList.add('show');
                selectedDeleteMMDModels.clear();
                updateConfirmDeleteMMDButton();
                focusController?.openDeleteModalFocus(deleteMMDModelModal, deleteMMDModelBtn);
                loadMMDUserModels();
            }
        }

        function hideDeleteMMDModelModal() {
            if (deleteMMDModelModal) {
                const wasOpen = deleteMMDModelModal.classList.contains('show');
                deleteMMDModelModalGeneration++;
                deleteMMDModelModal.classList.remove('show');
                deleteMMDModelModal.style.removeProperty('display');
                selectedDeleteMMDModels.clear();
                focusController?.closeDeleteModalFocus(deleteMMDModelModal, deleteMMDModelBtn, wasOpen);
            }
        }

        function updateConfirmDeleteMMDButton() {
            if (confirmDeleteMMDBtn) {
                confirmDeleteMMDBtn.disabled = selectedDeleteMMDModels.size === 0;
                const count = selectedDeleteMMDModels.size;
                if (count > 0) {
                    setLocalizedText(confirmDeleteMMDBtn, 'live2d.mmdModel.deleteSelectedCount', `删除选中 (${count})`, { count });
                } else {
                    setLocalizedText(confirmDeleteMMDBtn, 'live2d.mmdModel.deleteSelected', '删除选中');
                }
            }
        }

        function showListMessage(list, key, fallback) {
            const message = doc.createElement('div');
            message.className = 'empty-message';
            setLocalizedText(message, key, fallback);
            list.innerHTML = '';
            list.appendChild(message);
        }

        async function loadMMDUserModels() {
            if (!mmdUserModelList) return;
            showListMessage(mmdUserModelList, 'common.loading', '加载中...');

            try {
                const data = await requestHelper.fetchJson('/api/model/mmd/models');
                const models = (data.success && Array.isArray(data.models)) ? data.models : [];
                const userModels = models.filter(m => m.location === 'user');

                if (userModels.length === 0) {
                    showListMessage(mmdUserModelList, 'live2d.mmdModel.noUserModels', '暂无可删除的用户MMD模型');
                    return;
                }

                mmdUserModelList.innerHTML = '';
                const mmdModelSelect = getMmdModelSelect();
                const currentMMDPath = mmdModelSelect ? mmdModelSelect.value : '';

                userModels.forEach(model => {
                    const item = doc.createElement('div');
                    item.className = 'model-item';
                    const isBound = currentMMDPath && currentMMDPath === model.url;

                    const checkbox = doc.createElement('input');
                    checkbox.type = 'checkbox';
                    checkbox.value = model.url;
                    checkbox.setAttribute('data-name', model.name);

                    const pawmark = doc.createElement('i');
                    pawmark.className = 'nk-pawmark';
                    pawmark.setAttribute('aria-hidden', 'true');

                    if (isBound) {
                        checkbox.disabled = true;
                        checkbox.title = t('live2d.cannotDeleteBoundModel', '无法删除当前正在使用的模型');
                        checkbox.setAttribute('data-i18n-title', 'live2d.cannotDeleteBoundModel');
                    }

                    checkbox.addEventListener('change', () => {
                        if (checkbox.checked) {
                            selectedDeleteMMDModels.add(model.url);
                            win.NekoUI?.flash?.(pawmark);
                        } else {
                            selectedDeleteMMDModels.delete(model.url);
                            win.NekoUI?.flashOff?.(pawmark);
                        }
                        updateConfirmDeleteMMDButton();
                    });

                    const label = doc.createElement('label');
                    const sizeKB = model.size ? `${(model.size / 1024).toFixed(0)} KB` : '';
                    label.textContent = `${model.name} (${model.filename}) ${sizeKB}`;
                    if (isBound) {
                        const inUse = doc.createElement('span');
                        setLocalizedText(inUse, 'live2d.modelInUse', '使用中');
                        label.append(' [', inUse, ']');
                    }

                    item.appendChild(checkbox);
                    item.appendChild(pawmark);
                    item.appendChild(label);
                    mmdUserModelList.appendChild(item);
                });
            } catch (error) {
                console.error('加载MMD用户模型列表失败:', error);
                showListMessage(mmdUserModelList, 'common.loadFailed', '加载失败');
            }
        }

        async function deleteSelectedMMDModels() {
            if (selectedDeleteMMDModels.size === 0) return;
            const generation = deleteMMDModelModalGeneration;

            const confirmDelete = await showConfirmFn(
                t(
                    'live2d.mmdModel.deleteConfirmMessage',
                    `确定要删除选中的 ${selectedDeleteMMDModels.size} 个MMD模型吗？模型文件夹（含纹理）将一并删除，此操作不可恢复。`,
                    { count: selectedDeleteMMDModels.size }
                ),
                t('live2d.mmdModel.deleteConfirmTitle', '删除MMD模型'),
                { danger: true }
            );
            if (!confirmDelete) {
                if (generation === deleteMMDModelModalGeneration) {
                    focusController?.syncDeleteModalFocusAfterConfirm(deleteMMDModelModal);
                }
                return;
            }

            if (confirmDeleteMMDBtn) {
                confirmDeleteMMDBtn.disabled = true;
                setLocalizedText(confirmDeleteMMDBtn, 'live2d.deleting', '删除中...');
            }

            let successCount = 0;
            let failCount = 0;
            let unconfirmedCount = 0;

            for (const modelUrl of selectedDeleteMMDModels) {
                try {
                    const result = await requestHelper.fetchJson('/api/model/mmd/model', {
                        method: 'DELETE',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ url: modelUrl })
                    });
                    if (result.success) {
                        successCount++;
                    } else {
                        console.error(`删除 MMD 模型失败: ${modelUrl}`, result.error);
                        failCount++;
                    }
                } catch (error) {
                    if (error?.writeUnconfirmed) {
                        unconfirmedCount++;
                        continue;
                    }
                    console.error(`删除 MMD 模型出错: ${modelUrl}`, error);
                    failCount++;
                }
            }

            selectedDeleteMMDModels.clear();
            updateConfirmDeleteMMDButton();
            await loadMMDUserModels();
            await loadMMDModels();

            let msg = '';
            if (successCount > 0) {
                msg = failCount > 0
                    ? t('live2d.mmdModel.deletePartialSuccess', `成功删除 ${successCount} 个MMD模型，${failCount} 个失败`, { count: successCount, failed: failCount })
                    : t('live2d.mmdModel.deleteSuccess', `成功删除 ${successCount} 个MMD模型`, { count: successCount });
            } else if (failCount > 0) {
                msg = t('live2d.mmdModel.deleteFailed', `删除失败: ${failCount} 个模型`, { count: failCount });
            }
            showDeleteResult(msg, successCount, failCount, unconfirmedCount);
            if (generation === deleteMMDModelModalGeneration) {
                focusController?.syncDeleteModalFocusAfterConfirm(deleteMMDModelModal);
            }
        }

        // ======================== MMD 动画删除 ========================

        const deleteMMDAnimationModal = doc.getElementById('delete-mmd-animation-modal');
        const mmdUserAnimationList = doc.getElementById('mmd-user-animation-list');
        const confirmDeleteMMDAnimationBtn = doc.getElementById('confirm-delete-mmd-animation-btn');
        const cancelDeleteMMDAnimationBtn = doc.getElementById('cancel-delete-mmd-animation-btn');
        const closeDeleteMMDAnimationModal = doc.getElementById('close-delete-mmd-animation-modal');
        const selectedDeleteMMDAnimations = new Set();
        let deleteMMDAnimationModalGeneration = 0;

        function showDeleteMMDAnimationModal() {
            if (deleteMMDAnimationModal) {
                deleteMMDAnimationModalGeneration++;
                deleteMMDAnimationModal.style.removeProperty('display');
                deleteMMDAnimationModal.classList.add('show');
                selectedDeleteMMDAnimations.clear();
                updateConfirmDeleteMMDAnimationButton();
                focusController?.openDeleteModalFocus(deleteMMDAnimationModal, getDeleteMmdAnimationBtn());
                loadMMDUserAnimations();
            }
        }

        function hideDeleteMMDAnimationModal() {
            if (deleteMMDAnimationModal) {
                const wasOpen = deleteMMDAnimationModal.classList.contains('show');
                deleteMMDAnimationModalGeneration++;
                deleteMMDAnimationModal.classList.remove('show');
                deleteMMDAnimationModal.style.removeProperty('display');
                selectedDeleteMMDAnimations.clear();
                focusController?.closeDeleteModalFocus(deleteMMDAnimationModal, getDeleteMmdAnimationBtn(), wasOpen);
            }
        }

        function updateConfirmDeleteMMDAnimationButton() {
            if (confirmDeleteMMDAnimationBtn) {
                confirmDeleteMMDAnimationBtn.disabled = selectedDeleteMMDAnimations.size === 0;
                const count = selectedDeleteMMDAnimations.size;
                if (count > 0) {
                    setLocalizedText(confirmDeleteMMDAnimationBtn, 'live2d.mmdAnimation.deleteSelectedCount', `删除选中 (${count})`, { count });
                } else {
                    setLocalizedText(confirmDeleteMMDAnimationBtn, 'live2d.mmdAnimation.deleteSelected', '删除选中');
                }
            }
        }

        async function loadMMDUserAnimations() {
            if (!mmdUserAnimationList) return;
            showListMessage(mmdUserAnimationList, 'common.loading', '加载中...');

            try {
                const data = await requestHelper.fetchJson('/api/model/mmd/animations/list');
                const animations = (data.success && Array.isArray(data.animations)) ? data.animations : [];

                if (animations.length === 0) {
                    showListMessage(mmdUserAnimationList, 'live2d.mmdAnimation.noUserAnimations', '暂无可删除的用户VMD动画');
                    return;
                }

                mmdUserAnimationList.innerHTML = '';

                animations.forEach(anim => {
                    const item = doc.createElement('div');
                    item.className = 'model-item';

                    const checkbox = doc.createElement('input');
                    checkbox.type = 'checkbox';
                    checkbox.value = anim.url;
                    checkbox.setAttribute('data-name', anim.name);

                    const pawmark = doc.createElement('i');
                    pawmark.className = 'nk-pawmark';
                    pawmark.setAttribute('aria-hidden', 'true');

                    checkbox.addEventListener('change', () => {
                        if (checkbox.checked) {
                            selectedDeleteMMDAnimations.add(anim.url);
                            win.NekoUI?.flash?.(pawmark);
                        } else {
                            selectedDeleteMMDAnimations.delete(anim.url);
                            win.NekoUI?.flashOff?.(pawmark);
                        }
                        updateConfirmDeleteMMDAnimationButton();
                    });

                    const label = doc.createElement('label');
                    label.textContent = `${anim.name} (${anim.filename})`;

                    item.appendChild(checkbox);
                    item.appendChild(pawmark);
                    item.appendChild(label);
                    mmdUserAnimationList.appendChild(item);
                });
            } catch (error) {
                console.error('加载VMD动画列表失败:', error);
                showListMessage(mmdUserAnimationList, 'common.loadFailed', '加载失败');
            }
        }

        async function deleteSelectedMMDAnimations() {
            if (selectedDeleteMMDAnimations.size === 0) return;
            const generation = deleteMMDAnimationModalGeneration;

            const confirmDelete = await showConfirmFn(
                t('live2d.mmdAnimation.deleteConfirmMessage', '确定要删除选中的 {{count}} 个VMD动画吗？此操作不可恢复。', { count: selectedDeleteMMDAnimations.size }),
                t('live2d.mmdAnimation.deleteConfirmTitle', '删除VMD动画'),
                { danger: true }
            );
            if (!confirmDelete) {
                if (generation === deleteMMDAnimationModalGeneration) {
                    focusController?.syncDeleteModalFocusAfterConfirm(deleteMMDAnimationModal);
                }
                return;
            }

            if (confirmDeleteMMDAnimationBtn) {
                confirmDeleteMMDAnimationBtn.disabled = true;
                setLocalizedText(confirmDeleteMMDAnimationBtn, 'live2d.mmdAnimation.deleting', '删除中...');
            }

            // 保存当前选择的动画URL，用于删除后恢复或重置
            const mmdAnimationSelect = getMmdAnimationSelect();
            const playMmdAnimationBtn = getPlayMmdAnimationBtn();
            const previousAnimUrl = mmdAnimationSelect ? mmdAnimationSelect.value : '';
            let wasCurrentAnimDeleted = false;

            let successCount = 0;
            let failCount = 0;
            let unconfirmedCount = 0;

            for (const animUrl of selectedDeleteMMDAnimations) {
                try {
                    const result = await requestHelper.fetchJson('/api/model/mmd/animation', {
                        method: 'DELETE',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ url: animUrl })
                    });
                    if (result.success) {
                        if (win.mmdManager && win.mmdManager.currentAnimationUrl === animUrl) {
                            win.mmdManager.stopAnimation();
                            resetMmdPlaybackState();
                            updateMMDAnimationPlayButtonIcon();
                            wasCurrentAnimDeleted = true;
                        }
                        successCount++;
                    } else {
                        console.error(`删除 VMD 动画失败: ${animUrl}`, result.error);
                        failCount++;
                    }
                } catch (error) {
                    if (error?.writeUnconfirmed) {
                        unconfirmedCount++;
                        continue;
                    }
                    console.error(`删除 VMD 动画出错: ${animUrl}`, error);
                    failCount++;
                }
            }

            selectedDeleteMMDAnimations.clear();
            updateConfirmDeleteMMDAnimationButton();
            await loadMMDUserAnimations();
            const refreshed = await loadMMDAnimations();

            // Only a successful, current catalog can establish that a motion is missing.
            if (refreshed === 'ready' && mmdAnimationSelect && previousAnimUrl) {
                const optionExists = Array.from(mmdAnimationSelect.options).some(opt => opt.value === previousAnimUrl);
                if (optionExists) {
                    // 动画仍然存在，恢复选择
                    mmdAnimationSelect.value = previousAnimUrl;
                    updateMMDAnimationSelectButtonText();
                } else {
                    // 动画已被删除，确保播放状态完全重置
                    if (!wasCurrentAnimDeleted && win.mmdManager) {
                        win.mmdManager.stopAnimation();
                    }
                    resetMmdPlaybackState();
                    updateMMDAnimationPlayButtonIcon();
                    if (playMmdAnimationBtn) playMmdAnimationBtn.disabled = true;
                }
            }

            let msg = '';
            if (successCount > 0) {
                msg = failCount > 0
                    ? t('live2d.mmdAnimation.deletePartialSuccess', '成功删除 {{count}} 个VMD动画，{{failed}} 个失败', { count: successCount, failed: failCount })
                    : t('live2d.mmdAnimation.deleteSuccess', '成功删除 {{count}} 个VMD动画', { count: successCount });
            } else if (failCount > 0) {
                msg = t('live2d.mmdAnimation.deleteFailed', '删除失败: {{count}} 个动画', { count: failCount });
            }
            showDeleteResult(msg, successCount, failCount, unconfirmedCount);
            if (generation === deleteMMDAnimationModalGeneration) {
                focusController?.syncDeleteModalFocusAfterConfirm(deleteMMDAnimationModal);
            }
        }

        function bindEvents() {
            if (deleteMMDModelBtn) {
                deleteMMDModelBtn.addEventListener('click', showDeleteMMDModelModal);
            }
            if (cancelDeleteMMDBtn) {
                cancelDeleteMMDBtn.addEventListener('click', hideDeleteMMDModelModal);
            }
            if (closeDeleteMMDModal) {
                closeDeleteMMDModal.addEventListener('click', hideDeleteMMDModelModal);
            }
            if (confirmDeleteMMDBtn) {
                confirmDeleteMMDBtn.addEventListener('click', deleteSelectedMMDModels);
            }
            if (deleteMMDModelModal) {
                deleteMMDModelModal.addEventListener('click', (e) => {
                    if (e.target === deleteMMDModelModal) {
                        hideDeleteMMDModelModal();
                    }
                });
            }

            const deleteMmdAnimationBtn = getDeleteMmdAnimationBtn();
            if (deleteMmdAnimationBtn) {
                deleteMmdAnimationBtn.addEventListener('click', showDeleteMMDAnimationModal);
            }
            if (cancelDeleteMMDAnimationBtn) {
                cancelDeleteMMDAnimationBtn.addEventListener('click', hideDeleteMMDAnimationModal);
            }
            if (closeDeleteMMDAnimationModal) {
                closeDeleteMMDAnimationModal.addEventListener('click', hideDeleteMMDAnimationModal);
            }
            if (confirmDeleteMMDAnimationBtn) {
                confirmDeleteMMDAnimationBtn.addEventListener('click', deleteSelectedMMDAnimations);
            }
            if (deleteMMDAnimationModal) {
                deleteMMDAnimationModal.addEventListener('click', (e) => {
                    if (e.target === deleteMMDAnimationModal) {
                        hideDeleteMMDAnimationModal();
                    }
                });
            }
        }

        return {
            deleteMMDModelModal,
            deleteMMDAnimationModal,
            showDeleteMMDModelModal,
            hideDeleteMMDModelModal,
            updateConfirmDeleteMMDButton,
            loadMMDUserModels,
            deleteSelectedMMDModels,
            showDeleteMMDAnimationModal,
            hideDeleteMMDAnimationModal,
            updateConfirmDeleteMMDAnimationButton,
            loadMMDUserAnimations,
            deleteSelectedMMDAnimations,
            bindEvents,
        };
    }

    root.createModelManagerMmdDeleteModals = createModelManagerMmdDeleteModals;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createModelManagerMmdDeleteModals };
    }
})(typeof window !== 'undefined' ? window : globalThis);
