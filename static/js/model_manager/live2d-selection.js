/* Live2D selection, exact Workshop paths and restoration across model types. */
(function (root) {
    'use strict';

    function createModelManagerLive2DSelection({
        window = root, document = window.document, modelSelect, getAvailableModels, getCurrentModelType,
        updateLive2DModelDropdown, updateLive2DModelSelectButtonText, dispatchModelManagerChange,
    }) {
        const LAST_LIVE2D_MODEL_SELECTION_KEY = 'lastLive2DModelSelection';
        let lastLive2DModelSelection = null;

        function normalizeLive2DSelectionPath(value) {
            let normalized = String(value || '').trim().replace(/\\/g, '/').split(/[?#]/, 1)[0];
            try {
                normalized = decodeURIComponent(normalized);
            } catch (_) {
                // 保留无法解码的原始路径
            }
            return normalized;
        }

        function live2DStoredPath(value) {
            // Keep the quoted Workshop URL. Selection matching may decode a copy,
            // but the file-list request must still decode that quoted path only once.
            return String(value || '').trim().replace(/\\/g, '/').split(/[?#]/, 1)[0];
        }

        function normalizeLive2DSelectionSource(value, path = '') {
            const source = String(value || '').trim().toLowerCase();
            if (source === 'static' || source === 'builtin') return 'builtin';
            if (source === 'documents' || source === 'user_mods' || source === 'local' || source === 'local_imported') {
                return 'local_imported';
            }
            if (source === 'workshop' || source === 'steam_workshop') return 'steam_workshop';
            if (source === 'manual_external') return source;

            const normalizedPath = normalizeLive2DSelectionPath(path);
            if (normalizedPath.startsWith('/workshop/')) return 'steam_workshop';
            if (normalizedPath.startsWith('/static/')) return 'builtin';
            if (normalizedPath.startsWith('/user_live2d/') || normalizedPath.startsWith('/user_live2d_local/')) {
                return 'local_imported';
            }
            if (/^https?:\/\//i.test(normalizedPath)) return 'manual_external';
            return '';
        }

        function getLive2DModelSelection(model) {
            if (!model) return null;
            const path = normalizeLive2DSelectionPath(model.path || model.url || '');
            return {
                item_id: String(model.item_id || '').trim(),
                path,
                source: normalizeLive2DSelectionSource(model.source, path),
                name: String(model.name || '').trim(),
            };
        }

        function getLive2DOptionSelection(option) {
            if (!option || option.dataset.modelType !== 'live2d') return null;
            const path = normalizeLive2DSelectionPath(option.dataset.modelPath || '');
            return {
                item_id: String(option.dataset.itemId || '').trim(),
                path,
                source: normalizeLive2DSelectionSource(option.dataset.modelSource, path),
                name: String(option.dataset.modelName || option.value || '').trim(),
            };
        }

        // 按 item_id → 路径 → 来源+名称 → 唯一名称恢复，避免同名模型误选。
        function findLive2DSelectionMatch(candidates, selection, getSelection) {
            if (!selection) return null;
            const target = {
                item_id: String(selection.item_id || '').trim(),
                path: normalizeLive2DSelectionPath(selection.path || ''),
                source: normalizeLive2DSelectionSource(selection.source, selection.path),
                name: String(selection.name || '').trim(),
            };
            const entries = Array.from(candidates || [])
                .map(candidate => ({ candidate, binding: getSelection(candidate) }))
                .filter(entry => entry.binding);
            const uniqueMatch = predicate => {
                const matches = entries.filter(entry => predicate(entry.binding));
                return matches.length === 1 ? matches[0].candidate : null;
            };

            if (target.item_id) {
                const itemMatches = entries.filter(entry => entry.binding.item_id === target.item_id);
                if (itemMatches.length === 1) return itemMatches[0].candidate;
                if (itemMatches.length > 1 && target.path) {
                    const pathMatch = itemMatches.find(entry => entry.binding.path === target.path);
                    if (pathMatch) return pathMatch.candidate;
                }
            }
            if (target.path) {
                const pathMatch = uniqueMatch(binding => binding.path === target.path);
                if (pathMatch) return pathMatch;
            }
            if (target.source && target.name) {
                const sourceMatch = uniqueMatch(binding => binding.source === target.source && binding.name === target.name);
                if (sourceMatch) return sourceMatch;
            }
            if (target.name) {
                return uniqueMatch(binding => binding.name === target.name);
            }
            return null;
        }

        function readRememberedLive2DSelection() {
            if (lastLive2DModelSelection) return lastLive2DModelSelection;
            try {
                lastLive2DModelSelection = JSON.parse(window.localStorage.getItem(LAST_LIVE2D_MODEL_SELECTION_KEY) || 'null');
            } catch (_) {
                lastLive2DModelSelection = null;
            }
            return lastLive2DModelSelection;
        }

        function rememberLive2DSelection(selection, characterName = '', options = {}) {
            if (!selection) return;
            const normalized = {
                item_id: String(selection.item_id || '').trim(),
                path: live2DStoredPath(selection.path || ''),
                source: normalizeLive2DSelectionSource(selection.source, selection.path),
                name: String(selection.name || '').trim(),
                character_name: String(characterName || selection.character_name || '').trim(),
            };
            if (!normalized.item_id && !normalized.path && !normalized.name) return;

            const previous = readRememberedLive2DSelection();
            if (previous && normalized.path
                && normalizeLive2DSelectionPath(previous.path) === normalizeLive2DSelectionPath(normalized.path)) {
                // An exact Workshop entry is restored with an empty item_id. Do not
                // refill the catalog row's item ID, or a later mode switch reloads the item default.
                if (!options.keepEmptyItemId) {
                    normalized.item_id = normalized.item_id || String(previous.item_id || '').trim();
                }
                normalized.source = normalized.source || normalizeLive2DSelectionSource(previous.source, previous.path);
                normalized.name = normalized.name || String(previous.name || '').trim();
                normalized.character_name = normalized.character_name || String(previous.character_name || '').trim();
            }
            lastLive2DModelSelection = normalized;
            try {
                window.localStorage.setItem(LAST_LIVE2D_MODEL_SELECTION_KEY, JSON.stringify(normalized));
            } catch (_) {
                // localStorage 不可用时仍保留本次页面会话内的选择
            }
        }

        function findLive2DOptionBySelection(selection) {
            return findLive2DSelectionMatch(modelSelect?.options, selection, getLive2DOptionSelection);
        }

        function findLive2DModelBySelection(selection) {
            return findLive2DSelectionMatch(getAvailableModels(), selection, getLive2DModelSelection);
        }

        function isWorkshopLive2DPath(path) {
            const stored = live2DStoredPath(path);
            return stored.startsWith('/workshop/')
                || normalizeLive2DSelectionPath(stored).startsWith('/workshop/');
        }

        function isExactLive2DEntrySelection(selection) {
            // Only a saved Workshop entry is identified by path alone. Local and
            // builtin relative saves still need the unique-name fallback.
            return Boolean(
                selection
                && String(selection.path || '').trim()
                && !String(selection.item_id || '').trim()
                && isWorkshopLive2DPath(selection.path)
            );
        }

        function live2DSelectionForMatch(selection, storedPath = '') {
            if (!selection) return selection;
            return {
                ...selection,
                path: live2DStoredPath(storedPath || selection.path || ''),
            };
        }

        function findExactLive2DPathMatch(candidates, selection, getSelection) {
            if (!selection) return null;
            const path = normalizeLive2DSelectionPath(selection.path || '');
            if (!path) return null;
            const matches = Array.from(candidates || []).filter(candidate => {
                const binding = getSelection(candidate);
                return binding && binding.path === path;
            });
            return matches.length === 1 ? matches[0] : null;
        }

        function findLive2DOptionForSelection(selection) {
            // A saved Workshop entry with an empty item_id is identified by path.
            // Folder-name fallback can otherwise select another item's Nested/runtime model.
            if (isExactLive2DEntrySelection(selection)) {
                return findExactLive2DPathMatch(modelSelect?.options, selection, getLive2DOptionSelection);
            }
            return findLive2DOptionBySelection(selection);
        }

        function findLive2DModelForSelection(selection) {
            if (isExactLive2DEntrySelection(selection)) {
                return findExactLive2DPathMatch(getAvailableModels(), selection, getLive2DModelSelection);
            }
            return findLive2DModelBySelection(selection);
        }

        function selectLive2DOption(option) {
            if (!option || !modelSelect) return false;
            const index = Array.from(modelSelect.options).indexOf(option);
            if (index < 0) return false;
            modelSelect.selectedIndex = index;
            return true;
        }

        function rememberSelectedLive2DModel(option, characterName = '') {
            const optionSelection = getLive2DOptionSelection(option);
            const model = findLive2DModelBySelection(live2DSelectionForMatch(optionSelection, option?.dataset?.modelPath));
            const selection = getLive2DModelSelection(model) || optionSelection;
            if (model && model.path) selection.path = live2DStoredPath(model.path);
            rememberLive2DSelection(selection, characterName);
        }

        function rememberDormantLive2DModelFromCharacterConfig(catgirlConfig, characterName) {
            const configuredLive2D = catgirlConfig?._reserved?.avatar?.live2d ?? catgirlConfig?.live2d;
            const storedPath = live2DStoredPath(
                configuredLive2D && typeof configuredLive2D === 'object'
                    ? configuredLive2D.model_path
                    : configuredLive2D
            );
            const configuredPath = normalizeLive2DSelectionPath(storedPath);
            if (!configuredPath) return;

            // asset_source / asset_source_id 属于当前激活模型，保存 PNGTuber 后已不再代表休眠的 Live2D。
            const matchedModel = findLive2DModelBySelection({ path: storedPath });
            if (matchedModel) {
                const selection = getLive2DModelSelection(matchedModel);
                if (matchedModel.path) selection.path = live2DStoredPath(matchedModel.path);
                rememberLive2DSelection(selection, characterName);
                return;
            }
            const filename = configuredPath.split('/').pop() || '';
            rememberLive2DSelection({
                path: storedPath,
                name: filename.replace(/\.model3\.json$/i, ''),
            }, characterName);
        }

        function ensureLive2DOptionForModel(model) {
            const selection = getLive2DModelSelection(model);
            if (!selection || !selection.path || !modelSelect) return null;
            // Change handling looks up availableModels. A catalog-omitted saved entry
            // must be registered there as well as in the dropdown, or restore returns early.
            const storedPath = live2DStoredPath(model.path || selection.path);
            const matchSelection = live2DSelectionForMatch(selection, storedPath);
            // Relative dormant paths cannot be loaded as Workshop entries.
            if (!storedPath.startsWith('/workshop/') && isExactLive2DEntrySelection(matchSelection)) {
                return findLive2DOptionForSelection(matchSelection);
            }
            if (!findLive2DModelForSelection(matchSelection)) {
                const availableModels = getAvailableModels();
                availableModels.push({
                    name: selection.name || model.name || storedPath.split('/').pop(),
                    display_name: model.display_name || selection.name,
                    path: storedPath,
                    source: selection.source || model.source,
                    item_id: selection.item_id,
                    model_workshop: model.model_workshop,
                });
            }
            const existing = findLive2DOptionForSelection(matchSelection);
            if (existing) return existing;
            const option = createLive2DModelOption({
                name: selection.name || model.name || storedPath.split('/').pop(),
                display_name: model.display_name || selection.name,
                path: storedPath,
                source: selection.source || model.source,
                item_id: selection.item_id,
                model_workshop: model.model_workshop,
            });
            modelSelect.appendChild(option);
            return option;
        }

        function createLive2DModelOption(model) {
            const option = document.createElement('option');
            const selection = getLive2DModelSelection(model);
            option.value = selection.name;
            // Live2D display_name also disambiguates ordinary and Steam duplicates.
            // The native value/path/item_id remain separate from this backend label.
            option.textContent = model.display_name || selection.name;
            option.setAttribute('data-model-type', 'live2d');
            option.dataset.modelName = selection.name;
            // Keep the same quoted path the catalog and remembered selection use.
            // Matching and the exact-entry restore guard both decode this value once.
            option.dataset.modelPath = live2DStoredPath(model.path || selection.path);
            option.dataset.modelSource = selection.source;
            if (selection.item_id) option.dataset.itemId = selection.item_id;
            // Local installation identity is separate from the existing Steam item ID.
            if (model.model_workshop?.install_id) option.dataset.workshopInstallId = model.model_workshop.install_id;
            return option;
        }

        async function reloadSelectedLive2DModelAfterModeSwitch() {
            if (getCurrentModelType() !== 'live2d' || !modelSelect) return;

            const rememberedSelection = readRememberedLive2DSelection();
            let selectedOption = findLive2DOptionForSelection(rememberedSelection);
            // Catalog listing can omit a nested saved entry when a root model exists.
            // Restore that exact path instead of falling back to the first catalog row.
            if (!selectedOption && rememberedSelection && rememberedSelection.path) {
                selectedOption = ensureLive2DOptionForModel(rememberedSelection);
            }
            if (!selectedOption) {
                selectedOption = Array.from(modelSelect.options).find(option => option.dataset.modelType === 'live2d');
            }
            if (!selectedOption) return;
            selectLive2DOption(selectedOption);

            if (typeof updateLive2DModelDropdown === 'function') {
                updateLive2DModelDropdown();
            }
            if (typeof updateLive2DModelSelectButtonText === 'function') {
                updateLive2DModelSelectButtonText();
            }

            dispatchModelManagerChange(modelSelect, { suppress: true });
        }

        return {
            normalizeLive2DSelectionPath, live2DStoredPath, getLive2DModelSelection, getLive2DOptionSelection,
            readRememberedLive2DSelection, rememberLive2DSelection, rememberSelectedLive2DModel,
            rememberDormantLive2DModelFromCharacterConfig, live2DSelectionForMatch, findLive2DModelBySelection,
            findLive2DOptionForSelection, selectLive2DOption, createLive2DModelOption, ensureLive2DOptionForModel,
            reloadSelectedLive2DModelAfterModeSwitch,
        };
    }

    root.createModelManagerLive2DSelection = createModelManagerLive2DSelection;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createModelManagerLive2DSelection };
    }
})(typeof window !== 'undefined' ? window : globalThis);
