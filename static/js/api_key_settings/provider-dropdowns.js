/* Enhanced selects and the shared model picker menu behavior. */
(function (root) {
    'use strict';

    function createApiSettingsProviderDropdowns({
        window = root, document = window.document, BAILIAN_WORKSPACE_PROVIDER_SELECTS, updateBailianWorkspaceControls,
    }) {
        let providerDropdownHandlersBound = false;

        function getProviderDropdownPlaceholder(select) {
            const defaultText = '请选择服务商';
            const fallbackText = window.t ? window.t('api.providerSelectPlaceholder', defaultText) : defaultText;
            if (!select) return fallbackText;

            const label = select.id ? document.querySelector(`label[for="${select.id}"]`) : null;
            const labelText = label ? label.querySelector('span')?.textContent?.trim() : '';
            return labelText || fallbackText;
        }

        function closeProviderSelectDropdown(wrapper) {
            if (!wrapper) return;

            wrapper.classList.remove('open');

            // 服务商下拉只有 trigger 带 aria-expanded；模型 ID 选择器的输入框和按钮也带
            wrapper.querySelectorAll('[aria-expanded]').forEach(element => {
                element.setAttribute('aria-expanded', 'false');
            });
        }

        function closeAllProviderSelectDropdowns(exceptWrapper = null) {
            document.querySelectorAll('.api-provider-dropdown.open').forEach(wrapper => {
                if (wrapper !== exceptWrapper) {
                    closeProviderSelectDropdown(wrapper);
                }
            });
        }

        const PROVIDER_MENU_MAX_HEIGHT = 320;
        const PROVIDER_MENU_MIN_HEIGHT = 160;
        const PROVIDER_MENU_FLOOR_HEIGHT = 96;

        // The page's scroll area cuts off a menu that passes its lower edge. Keep the list within
        // the room below the field; open it upwards when that is too little and there is more above.
        // In a window so short that neither side will do, bring the field to the top edge first.
        // A list that still has to scroll ends in the middle of a row, so it never looks complete.
        // Call it with the menu already open: the rows are measured.
        function fitProviderSelectDropdownMenu(wrapper) {
            const list = wrapper.querySelector('.api-provider-dropdown-menu-scroll');
            const area = wrapper.closest('.container-content');
            if (!list || !area) return;
            const bounds = area.getBoundingClientRect();
            const measure = (clip) => {
                const field = wrapper.getBoundingClientRect();
                // The gap to the field plus some air; more where the area fades out at its edge.
                const reserve = (side) => (clip.includes(side) ? 40 : 20);
                return {
                    below: bounds.bottom - field.bottom - reserve('down'),
                    above: field.top - bounds.top - reserve('up'),
                };
            };
            let { below, above } = measure(area.dataset.aiClip || '');
            if (Math.max(below, above) < PROVIDER_MENU_MIN_HEIGHT) {
                area.scrollTop += measure('up down').above;
                ({ below, above } = measure('up down'));
            }
            const up = below < PROVIDER_MENU_MIN_HEIGHT && above > below;
            let height = Math.min(PROVIDER_MENU_MAX_HEIGHT, Math.max(PROVIDER_MENU_FLOOR_HEIGHT, up ? above : below));
            const [first, second] = list.children;
            if (second && list.scrollHeight > height) {
                const pitch = second.offsetTop - first.offsetTop;
                const halfRow = first.offsetTop + first.offsetHeight / 2;
                if (pitch > 0) height = halfRow + pitch * Math.floor((height - halfRow) / pitch);
            }
            wrapper.classList.toggle('opens-up', up);
            list.style.maxHeight = `${Math.floor(height)}px`;
        }

        function openProviderSelectDropdown(wrapper) {
            if (!wrapper || wrapper.classList.contains('disabled')) return;

            closeAllProviderSelectDropdowns(wrapper);
            wrapper.classList.add('open');
            fitProviderSelectDropdownMenu(wrapper);

            const trigger = wrapper.querySelector('.api-provider-dropdown-trigger');
            if (trigger) {
                trigger.setAttribute('aria-expanded', 'true');
            }
        }

        function buildProviderSelectDropdownMenu(select) {
            if (!select) return;

            const wrapper = select.closest('.api-provider-dropdown');
            const menu = wrapper ? wrapper.querySelector('.api-provider-dropdown-menu') : null;
            const menuScroll = menu ? menu.querySelector('.api-provider-dropdown-menu-scroll') : null;
            if (!wrapper || !menu || !menuScroll) return;

            // 菜单开着时切语言也会重建，焦点放回原来那一行
            const focusedIndex = Array.from(menuScroll.children || []).indexOf(document.activeElement);
            menuScroll.innerHTML = '';

            const options = Array.from(select.options);
            if (options.length === 0) {
                const emptyState = document.createElement('div');
                emptyState.className = 'api-provider-dropdown-empty';
                emptyState.textContent = window.t ? window.t('api.noOptionsAvailable', '暂无可选项') : '暂无可选项';
                menuScroll.appendChild(emptyState);
                return;
            }

            options.forEach(option => {
                const item = document.createElement('button');
                item.type = 'button';
                item.className = 'api-provider-dropdown-option';
                item.setAttribute('role', 'option');
                item.dataset.value = option.value;
                item.textContent = option.textContent;

                if (option.disabled) {
                    item.disabled = true;
                    item.setAttribute('aria-disabled', 'true');
                }

                item.addEventListener('click', event => {
                    event.preventDefault();

                    if (option.disabled || select.disabled) {
                        return;
                    }

                    select.value = option.value;
                    syncProviderSelectDropdowns(select);
                    select.dispatchEvent(new window.Event('change', { bubbles: true }));
                    closeProviderSelectDropdown(wrapper);
                    // Keep keyboard focus on the dropdown instead of losing it with the hidden menu.
                    wrapper.querySelector('.api-provider-dropdown-trigger')?.focus();
                });

                menuScroll.appendChild(item);
            });
            if (focusedIndex >= 0) menuScroll.children[focusedIndex]?.focus({ preventScroll: true });
        }

        function syncProviderSelectDropdowns(targetSelect = null, { rebuild = false } = {}) {
            // 下拉框被程序改值（加载配置、联动）时不会触发 change，这里顺手刷新 API Host 行。
            if (!targetSelect || BAILIAN_WORKSPACE_PROVIDER_SELECTS.includes(targetSelect.id)) {
                updateBailianWorkspaceControls();
            }
            const selects = targetSelect
                ? [targetSelect]
                : Array.from(document.querySelectorAll('.api-provider-select[data-dropdown-enhanced="true"]'));

            selects.forEach(select => {
                if (!select) return;

                const wrapper = select.closest('.api-provider-dropdown');
                const trigger = wrapper ? wrapper.querySelector('.api-provider-dropdown-trigger') : null;
                const current = wrapper ? wrapper.querySelector('.api-provider-dropdown-current') : null;
                const menu = wrapper ? wrapper.querySelector('.api-provider-dropdown-menu') : null;

                if (!wrapper || !trigger || !current || !menu) return;

                if (rebuild) {
                    buildProviderSelectDropdownMenu(select);
                }

                const selectedOption = select.options[select.selectedIndex] || null;
                const placeholder = getProviderDropdownPlaceholder(select);

                current.textContent = selectedOption ? selectedOption.textContent : placeholder;
                current.classList.toggle('placeholder', !selectedOption);
                // 没有标签文字的下拉用占位文字当读屏名称，跟着语言走
                if (trigger.hasAttribute('aria-label')) trigger.setAttribute('aria-label', placeholder);

                trigger.disabled = !!select.disabled;
                wrapper.classList.toggle('disabled', !!select.disabled);

                menu.querySelectorAll('.api-provider-dropdown-option').forEach(item => {
                    const isSelected = item.dataset.value === select.value;
                    item.classList.toggle('selected', isSelected);
                    item.setAttribute('aria-selected', isSelected ? 'true' : 'false');
                });

                if (select.disabled) {
                    closeProviderSelectDropdown(wrapper);
                }
            });
        }

        function bindProviderDropdownGlobalHandlers() {
            if (providerDropdownHandlersBound) return;

            document.addEventListener('click', event => {
                closeAllProviderSelectDropdowns(event.target.closest('.api-provider-dropdown'));
            });

            document.addEventListener('keydown', event => {
                if (event.key === 'Escape') {
                    closeAllProviderSelectDropdowns();
                }
            });

            window.addEventListener('localechange', () => syncProviderSelectDropdowns(null, { rebuild: true }));

            window.addEventListener('resize', () => {
                const focusedPicker = document.activeElement?.closest('.model-id-picker');
                closeAllProviderSelectDropdowns(focusedPicker);
            });

            providerDropdownHandlersBound = true;
        }

        function initProviderSelectDropdown(select) {
            if (!select || select.dataset.dropdownEnhanced === 'true') return;

            bindProviderDropdownGlobalHandlers();

            const wrapper = document.createElement('div');
            wrapper.className = 'api-provider-dropdown';

            select.parentNode.insertBefore(wrapper, select);
            wrapper.appendChild(select);

            const trigger = document.createElement('button');
            trigger.type = 'button';
            trigger.className = 'api-provider-dropdown-trigger';
            trigger.setAttribute('aria-haspopup', 'listbox');
            trigger.setAttribute('aria-expanded', 'false');
            trigger.setAttribute('aria-label', getProviderDropdownPlaceholder(select));
            // 下拉箭头是图标登记表的 chev-down：先写占位，登记表在就当场填上（不在时它加载完会自己填）
            trigger.innerHTML = '<span class="api-provider-dropdown-current"></span><svg class="nk-icon api-provider-dropdown-arrow" data-nk-icon="chev-down" aria-hidden="true"></svg>';
            if (window.NekoIcons && typeof window.NekoIcons.hydrate === 'function') window.NekoIcons.hydrate(trigger);

            const menu = document.createElement('div');
            menu.className = 'api-provider-dropdown-menu';
            menu.setAttribute('role', 'listbox');

            const menuScroll = document.createElement('div');
            menuScroll.className = 'api-provider-dropdown-menu-scroll';

            if (select.id) {
                menu.id = `${select.id}-menu`;
                trigger.id = `${select.id}-dropdown-trigger`;
                trigger.setAttribute('aria-controls', menu.id);
                // Name the button after its label and the current option, so screen readers
                // announce both; aria-label alone would hide the current value.
                const labelSpan = document.querySelector(`label[for="${select.id}"] span`);
                if (labelSpan) {
                    if (!labelSpan.id) labelSpan.id = `${select.id}-label-text`;
                    const current = trigger.querySelector('.api-provider-dropdown-current');
                    current.id = `${select.id}-dropdown-current`;
                    trigger.removeAttribute('aria-label');
                    trigger.setAttribute('aria-labelledby', `${labelSpan.id} ${current.id}`);
                }
            }

            menu.appendChild(menuScroll);
            wrapper.appendChild(trigger);
            wrapper.appendChild(menu);

            select.classList.add('is-enhanced');
            select.dataset.dropdownEnhanced = 'true';

            trigger.addEventListener('click', event => {
                event.preventDefault();

                if (wrapper.classList.contains('open')) {
                    closeProviderSelectDropdown(wrapper);
                } else {
                    openProviderSelectDropdown(wrapper);
                }
            });

            select.addEventListener('change', () => syncProviderSelectDropdowns(select));

            const observer = new window.MutationObserver(() => {
                syncProviderSelectDropdowns(select, { rebuild: true });
            });

            observer.observe(select, {
                childList: true,
                subtree: true,
                characterData: true,
                attributes: true,
                attributeFilter: ['disabled', 'label', 'value', 'selected']
            });

            syncProviderSelectDropdowns(select, { rebuild: true });
        }

        function initProviderSelectDropdowns() {
            document.querySelectorAll('.api-provider-select').forEach(initProviderSelectDropdown);
            syncProviderSelectDropdowns(null, { rebuild: true });
        }

        return {
            getProviderDropdownPlaceholder, openProviderSelectDropdown, buildProviderSelectDropdownMenu,
            closeProviderSelectDropdown, closeAllProviderSelectDropdowns, fitProviderSelectDropdownMenu,
            syncProviderSelectDropdowns, bindProviderDropdownGlobalHandlers,
            initProviderSelectDropdown, initProviderSelectDropdowns,
        };
    }

    root.createApiSettingsProviderDropdowns = createApiSettingsProviderDropdowns;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createApiSettingsProviderDropdowns };
    }
})(typeof window !== 'undefined' ? window : globalThis);
