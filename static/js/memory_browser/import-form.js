/* External import form, format picker and payload snapshots. The page owns the import transaction. */
(function (root) {
    'use strict';

    function createMemoryBrowserImportForm({
        window = root, document = window.document, getCurrentCatName, syncVisitMemoryTrigger, translate, setElementText, importExternalMemory,
    }) {
        // 「导入外部记忆」面板：来源格式那个下拉（样式库的工厂建的），选中的是什么问它要
        let externalImportFormat = null;
        // 按钮左边那一行现在写的是不是过程和结果；不是的时候写的是提示（还没选文件、点了以后会先给你看）
        let externalImportStatusKind = '';
        const EXTERNAL_IMPORT_FILE_ICON = [
            'M5 4.5A1.5 1.5 0 0 1 6.5 3H19v15H6.5A1.5 1.5 0 0 0 5 19.5v-15ZM5 19.5A1.5 1.5 0 0 0 6.5 21H19',
            'M12 7.5c.3 1.6 1.2 2.5 2.8 2.8-1.6.3-2.5 1.2-2.8 2.8-.3-1.6-1.2-2.5-2.8-2.8 1.6-.3 2.5-1.2 2.8-2.8Z'
        ];

        function setExternalImportStatus(message, kind) {
            const status = document.getElementById('external-memory-import-status');
            if (!status) return;
            externalImportStatusKind = message ? (kind || 'note') : '';
            status.textContent = message || (externalImportFiles().length
                ? translate('memory.externalImportReadyHint', '先给你看会导入几条，确认了才写进去')
                : translate('memory.externalImportNoSelection', '还没选文件'));
            status.className = 'external-memory-import-status' + (message && kind ? ' is-' + kind : '');
        }

        function externalImportFiles() {
            const input = document.getElementById('external-memory-files');
            return Array.from((input && input.files) || []);
        }

        function formatFileSize(bytes) {
            if (bytes < 1024 * 1024) return Math.max(1, Math.round(bytes / 1024)) + ' KB';
            return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
        }

        // 还没选：选文件的那一块；选好了：换成「选好了 N 个文件」和一份清单（名字太长的移上去滚动着露出后半截）
        function renderExternalImportFiles() {
            const files = externalImportFiles();
            const drop = document.getElementById('external-memory-drop');
            const picked = document.getElementById('external-memory-picked');
            const list = document.getElementById('external-memory-file-list');
            if (!drop || !picked || !list) return;
            drop.hidden = files.length > 0;
            picked.hidden = !files.length;
            setElementText('external-memory-selection', files.length
                ? translate('memory.externalImportPicked', '选好了 {{count}} 个文件', { count: files.length })
                : '');
            list.textContent = '';
            files.forEach(function (file) {
                const row = document.createElement('li');
                const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
                icon.setAttribute('class', 'nk-icon');
                icon.setAttribute('viewBox', '0 0 24 24');
                icon.setAttribute('aria-hidden', 'true');
                EXTERNAL_IMPORT_FILE_ICON.forEach(function (d) {
                    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
                    path.setAttribute('d', d);
                    icon.appendChild(path);
                });
                const name = document.createElement('span');
                name.className = 'memory-import-file-name';
                name.textContent = file.name;
                const size = document.createElement('span');
                size.className = 'memory-panel-note';
                size.textContent = formatFileSize(file.size);
                row.append(icon, name, size);
                list.appendChild(row);
                if (window.NekoUI && typeof window.NekoUI.attachMarquee === 'function') {
                    window.NekoUI.attachMarquee(name, row);
                }
            });
        }

        // 导给谁：她的小圆像。和页头下面那一条问的是同一处，没有图就是一颗星
        let externalImportFaceName = null;
        function renderExternalImportFace() {
            const face = document.getElementById('external-memory-face');
            const name = getCurrentCatName();
            if (!face || externalImportFaceName === name) return;
            externalImportFaceName = name;
            face.querySelector('img')?.remove();
            if (!name || !window.nekoMemoryHer || typeof window.nekoMemoryHer.image !== 'function') return;
            Promise.resolve(window.nekoMemoryHer.image(name)).then(function (url) {
                if (!url || externalImportFaceName !== name) return;
                const image = document.createElement('img');
                image.alt = '';
                image.draggable = false;
                image.addEventListener('error', function () { image.remove(); });
                image.src = url;
                face.appendChild(image);
            }).catch(function () {
                // 取不到图就留着那颗星
            });
        }

        // 换了语言：下拉框里显示的、按钮和提示里写的都重来一遍。正在说过程和结果的那一句不动
        function renderExternalImportPanel() {
            if (externalImportFormat) externalImportFormat.setValue(externalImportFormat.getValue());
            renderExternalImportFiles();
            updateExternalImportButton();
            if (!externalImportStatusKind) setExternalImportStatus('', '');
        }

        function initExternalImport() {
            const input = document.getElementById('external-memory-files');
            const drop = document.getElementById('external-memory-drop');
            const formatRow = document.getElementById('external-memory-format-row');
            if (formatRow && window.NekoUI && typeof window.NekoUI.createSelect === 'function') {
                externalImportFormat = window.NekoUI.createSelect({
                    options: [
                        { value: 'auto', label: '自动识别', labelKey: 'memory.externalImportAuto' },
                        { value: 'openclaw', label: 'OpenClaw' },
                        { value: 'hermes', label: 'Hermes' },
                        { value: 'molili', label: 'Molili' }
                    ],
                    value: 'auto',
                    ariaLabel: '来源格式',
                    ariaLabelKey: 'memory.externalImportFormat',
                    className: 'memory-import-format-select'
                });
                externalImportFormat.element.id = 'external-memory-format';
                formatRow.appendChild(externalImportFormat.element);
            }
            if (input) {
                ['external-memory-pick-btn', 'external-memory-repick-btn'].forEach(function (id) {
                    document.getElementById(id)?.addEventListener('click', function () { input.click(); });
                });
                input.addEventListener('change', function () {
                    const adrift = drop && drop.contains(document.activeElement);
                    setExternalImportStatus('', '');
                    renderExternalImportFiles();
                    updateExternalImportButton();
                    // 「选择文件」那一块换成了清单：焦点交给接下来要点的那一颗
                    if (adrift && externalImportFiles().length) {
                        document.getElementById('external-memory-import-btn')?.focus({ preventScroll: true });
                    }
                });
            }
            if (input && drop) {
                // 拖进来的文件和选的一样：交给同一个文件框，后面的检查都一样
                ['dragenter', 'dragover'].forEach(function (type) {
                    drop.addEventListener(type, function (event) {
                        event.preventDefault();
                        drop.classList.add('is-over');
                    });
                });
                drop.addEventListener('dragleave', function (event) {
                    if (!drop.contains(event.relatedTarget)) drop.classList.remove('is-over');
                });
                drop.addEventListener('drop', function (event) {
                    event.preventDefault();
                    drop.classList.remove('is-over');
                    if (window._memoryImportInProgress || !event.dataTransfer || !event.dataTransfer.files.length) return;
                    input.files = event.dataTransfer.files;
                    input.dispatchEvent(new window.Event('change', { bubbles: true }));
                });
            }
            document.getElementById('external-memory-import-btn')?.addEventListener('click', importExternalMemory);
            renderExternalImportPanel();
        }

        function updateExternalImportButton() {
            const currentCatName = getCurrentCatName();
            const input = document.getElementById('external-memory-files');
            const button = document.getElementById('external-memory-import-btn');
            const panelTrigger = document.getElementById('memory-import-trigger');
            if (panelTrigger) {
                panelTrigger.disabled = !currentCatName;
            }
            syncVisitMemoryTrigger();
            if (button) {
                // 导入进行中一律保持禁用——否则切角色 / 换文件会重新启用按钮，放行第二
                // 次导入去撞后端正在跑的 fold/CAS（Codex P2）。
                button.disabled = !!window._memoryImportInProgress
                    || !(currentCatName && input && input.files && input.files.length);
            }
            const label = button && button.querySelector('span');
            if (label) {
                label.textContent = currentCatName
                    ? translate('memory.externalImportAction', '导入到{{name}}', { name: currentCatName })
                    : translate('memory.openExternalImport', '导入记忆');
            }
            setElementText(
                'external-memory-target',
                currentCatName
                    ? translate('memory.externalImportTarget', '导给{{name}}', { name: currentCatName })
                    : translate('memory.externalImportSelectCharacter', '请先选择目标角色')
            );
            renderExternalImportFace();
        }

        function bytesToBase64(buffer) {
            const bytes = new Uint8Array(buffer);
            const chunkSize = 0x8000;
            let binary = '';
            for (let offset = 0; offset < bytes.length; offset += chunkSize) {
                binary += String.fromCharCode.apply(null, bytes.subarray(offset, offset + chunkSize));
            }
            return window.btoa(binary);
        }

        function getExternalImportRenderLanguage() {
            const language = (window.i18next && window.i18next.language)
                || (window.i18n && window.i18n.language)
                || '';
            return typeof language === 'string' ? language.trim() : '';
        }

        async function buildExternalImportPayload(targetCharacter) {
            const selected = externalImportFiles();
            const formatValue = externalImportFormat ? externalImportFormat.getValue() : 'auto';
            if (!targetCharacter) {
                throw new Error(translate('memory.externalImportSelectCharacter', 'Select a target character first.'));
            }
            if (!selected.length) {
                throw new Error(translate('memory.externalImportNoSelection', 'No files selected.'));
            }
            const zipFiles = selected.filter(file => /\.zip$/i.test(file.name));
            if (zipFiles.length) {
                if (selected.length !== 1) {
                    throw new Error(translate('memory.externalImportZipOnly', 'Choose one ZIP archive, or one or more Markdown files.'));
                }
                // 上限与后端 _decode_external_archive 的 archive_cap 对齐：auto/molili
                // 放行到 MAX_ZIP_BYTES（64 MiB，Molili 导出本体就带几 MB 图片附件），
                // 其余格式仍按 Markdown 预算 8 MiB。
                const zipCapBytes = (formatValue === 'molili' || formatValue === 'auto')
                    ? 64 * 1024 * 1024 : 8 * 1024 * 1024;
                if (zipFiles[0].size > zipCapBytes) {
                    throw new Error(translate('memory.externalImportTooLarge', 'The selected archive is too large.'));
                }
                const payload = {
                    character_name: targetCharacter,
                    source_format: formatValue,
                    archive_b64: bytesToBase64(await zipFiles[0].arrayBuffer())
                };
                return payload;
            }
            const files = [];
            let total = 0;
            for (const file of selected) {
                if (!/\.md$/i.test(file.name)) {
                    throw new Error(translate('memory.externalImportUnsupported', 'Only Markdown and ZIP files are supported.'));
                }
                total += file.size;
                if (file.size > 2 * 1024 * 1024 || total > 8 * 1024 * 1024) {
                    throw new Error(translate('memory.externalImportTooLarge', 'The selected files are too large.'));
                }
                files.push({
                    path: file.webkitRelativePath || file.name,
                    content: await file.text()
                });
            }
            const payload = {
                character_name: targetCharacter,
                source_format: formatValue,
                files: files
            };
            return payload;
        }

        function externalImportDayNotes(partial) {
            const notes = [];
            const failedDays = Number(partial && partial.failed_days) || 0;
            const oversizedDays = Number(partial && partial.oversized_days) || 0;
            if (failedDays > 0) {
                notes.push(translate('memory.externalImportFailedDaysNote',
                    '{{count}} of those journal days failed extraction and will be retried on the next import.',
                    { count: failedDays }));
            }
            if (oversizedDays > 0) {
                notes.push(translate('memory.externalImportOversizedDaysNote',
                    '{{count}} more journal days each exceed the single-import limit; split those days first.',
                    { count: oversizedDays }));
            }
            return notes.length ? ' ' + notes.join(' ') : '';
        }

        function freezeExternalImportChoices(frozen) {
            ['external-memory-files', 'external-memory-pick-btn', 'external-memory-repick-btn'].forEach(function (id) {
                const control = document.getElementById(id);
                if (control) control.disabled = frozen;
            });
            if (externalImportFormat) externalImportFormat.setDisabled(frozen);
        }

        return {
            setExternalImportStatus, renderExternalImportPanel, initExternalImport, updateExternalImportButton,
            getExternalImportRenderLanguage, buildExternalImportPayload, externalImportDayNotes, freezeExternalImportChoices,
        };
    }

    root.createMemoryBrowserImportForm = createMemoryBrowserImportForm;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createMemoryBrowserImportForm };
    }
})(typeof window !== 'undefined' ? window : globalThis);
