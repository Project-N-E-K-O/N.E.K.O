
// ===== 全局错误捕获：在页面状态栏显示错误信息 =====
const _markGlobalStatusErrorDot = () => {
    window._nekoModelManagerStatusSeq = (window._nekoModelManagerStatusSeq || 0) + 1;
    const statusDiv = document.getElementById('status');
    if (statusDiv) {
        statusDiv.dataset.tone = 'error';
    }
    const dot = document.querySelector('#status .nk-status-dot');
    if (!dot) return;
    dot.classList.remove('nk-status-dot--ok', 'nk-status-dot--warn', 'nk-status-dot--primary');
    dot.classList.add('nk-status-dot--error');
};
const _showGlobalStatusError = (key, fallback, error) => {
    const statusSpan = document.getElementById('status-text');
    if (statusSpan) {
        // 这里可能比后面的脚本先执行到，翻译和写字的函数不一定已经加载
        const text = typeof modelManagerText === 'function' ? modelManagerText(key, fallback, { error }) : fallback;
        if (typeof window.writeModelManagerStatusText === 'function') {
            window.writeModelManagerStatusText(statusSpan, text);
        } else {
            statusSpan.removeAttribute('data-i18n');
            statusSpan.textContent = text;
            statusSpan.title = text;
        }
    }
    _markGlobalStatusErrorDot();
};
window.addEventListener('error', (event) => {
    // 忽略浏览器扩展/Electron IPC 的已知无害错误
    const msg = event.message || '';
    if (msg.includes('message channel closed') || msg.includes('Extension context invalidated')) return;
    console.error('[model_manager] 全局错误:', event.error || msg);
    _showGlobalStatusError('modelManager.initErrorStatus', `初始化错误: ${msg}`, msg);
});
window.addEventListener('unhandledrejection', (event) => {
    const reason = event.reason?.message || String(event.reason || '');
    // 忽略浏览器扩展/Electron IPC 的已知无害错误
    if (reason.includes('message channel closed') || reason.includes('Extension context invalidated')) return;
    console.error('[model_manager] 未处理的 Promise 拒绝:', event.reason);
    _showGlobalStatusError('modelManager.asyncErrorStatus', `异步错误: ${reason}`, reason);
});

// ===== 选项条统一管理器 =====
/**
 * 选项条统一管理器
 * 封装所有选项条的通用功能，减少重复代码
 */
class DropdownManager {
    static instances = [];

    /**
     * 占位项 = 只是提示文案、没有真实取值的那一条（"请先加载模型" / "没有动作"）。
     *
     * ⚠️ 判据是 `data-placeholder` 标记，不是显示文本。按文本判断只在**简体中文**
     * 界面下成立：这个项目支持 8 种语言，ja / ko / ru / es / pt 和 zh-TW 全部落空，
     * 占位项被当成可选项，用户能选中一条"请先加载模型"并触发一次空加载。
     * 生产侧用 DropdownManager.markAsPlaceholder() 打标记。
     *
     * 文本判断作为兜底保留：万一还有没迁过来的生产点，简中下不至于退化。
     * 但它只是兜底——新代码一律打标记，测试里有护栏扫源码。
     */
    static LEGACY_PLACEHOLDER_TEXTS = ['请先加载', '请选择', '没有', '加载中', '选择模型', 'Select'];

    static isPlaceholderOption(option) {
        if (!option) return false;
        if (option.dataset && option.dataset.placeholder === 'true') return true;
        if (option.value !== '') return false;
        const text = option.textContent || '';
        return DropdownManager.LEGACY_PLACEHOLDER_TEXTS.some((t) => text.includes(t));
    }

    /** 建占位 option 时调用；返回同一个 option，方便链式写法。 */
    static markAsPlaceholder(option) {
        if (option && option.dataset) option.dataset.placeholder = 'true';
        return option;
    }

    constructor(config) {
        this.config = {
            buttonId: config.buttonId,
            selectId: config.selectId,
            dropdownId: config.dropdownId,
            textSpanId: config.textSpanId,
            iconClass: config.iconClass,
            iconName: config.iconName,   // 登记表 static/avatar/avatar-ui-icons.js 里的名字
            defaultText: config.defaultText || '选择',
            defaultTextKey: config.defaultTextKey || null,  // i18n key for dynamic translation
            iconAlt: config.iconAlt || config.defaultText,
            iconAltKey: config.iconAltKey || null,  // i18n key for icon alt
            onChange: config.onChange || (() => { }),
            getText: config.getText || ((option) => {
                const key = option?.dataset?.i18n;
                if (key && window.t && typeof window.t === 'function') {
                    const translated = window.t(key);
                    if (translated && translated !== key) return translated;
                }
                return option.textContent;
            }),
            shouldSkipOption: config.shouldSkipOption || DropdownManager.isPlaceholderOption,
            disabled: config.disabled || false,
            ...config
        };

        this.button = document.getElementById(this.config.buttonId);
        this.select = document.getElementById(this.config.selectId);
        this.dropdown = document.getElementById(this.config.dropdownId);
        this.textSpan = null;

        if (!this.button) {
            console.warn(`[DropdownManager] Button not found: ${this.config.buttonId}`);
            return;
        }

        DropdownManager.instances.push(this);
        this.init();
    }

    init() {
        this.ensureButtonStructure();
        if (!this.config.disabled && this.select && this.dropdown) {
            this.initDropdown();
        }
        this.updateButtonText();
    }

    getDefaultLabel() {
        if (this.config.defaultTextKey && window.t && typeof window.t === 'function') {
            return window.t(this.config.defaultTextKey, this.config.defaultText);
        }
        return this.config.defaultText;
    }

    getIconAltText() {
        if (this.config.iconAltKey && window.t && typeof window.t === 'function') {
            return window.t(this.config.iconAltKey, this.config.iconAlt);
        }
        return this.config.iconAlt;
    }

    ensureButtonStructure() {
        this.textSpan = document.getElementById(this.config.textSpanId);
        const icon = this.button.querySelector(`.${this.config.iconClass}`);

        if (!this.textSpan || !icon) {
            const defaultText = this.getDefaultLabel();
            const icons = typeof window !== 'undefined' ? window.NekoIcons : null;
            const iconElement = icons && this.config.iconName
                ? icons.create(this.config.iconName, { className: `nk-icon--sm mm-lead-icon ${this.config.iconClass}` })
                : null;

            const textElement = document.createElement('span');
            textElement.className = 'round-stroke-text';
            textElement.id = this.config.textSpanId;
            textElement.textContent = defaultText;
            textElement.setAttribute('data-text', defaultText);

            if (iconElement) this.button.replaceChildren(iconElement, textElement);
            else this.button.replaceChildren(textElement);
            this.textSpan = textElement;
        }
    }

    updateButtonText() {
        if (!this.textSpan) {
            this.ensureButtonStructure();
            if (!this.textSpan) return;
        }

        const defaultText = this.getDefaultLabel();

        let text = defaultText;
        let fullText = null;

        // 如果配置了 alwaysShowDefault，始终显示默认文字
        if (this.config.alwaysShowDefault) {
            text = defaultText;
        } else if (this.select) {
            if (this.select.value) {
                const selectedOption = this.select.options[this.select.selectedIndex];
                if (selectedOption) {
                    text = this.config.getText(selectedOption);
                    fullText = text;
                }
            } else if (this.select.options.length > 0) {
                // 没有选择，但有选项：显示第一个“可显示”的选项
                // 这里不能简单跳过空值选项，否则会导致动作/表情在未选择时显示第一个文件名
                //（看起来像自动选中），而不是“增加动作/增加表情”。
                const firstDisplayOption = Array.from(this.select.options)
                    .find(opt => !this.config.shouldSkipOption(opt));
                if (firstDisplayOption) {
                    text = this.config.getText(firstDisplayOption);
                }
            }
        }

        const hasFullTextLabel = !!(fullText && fullText !== defaultText);
        const accessibleLabel = hasFullTextLabel ? fullText : this.getIconAltText();

        // 放整句，放不下时由 .round-stroke-text 按按钮的实际宽度省略；按字数截会把俄文、韩文这些窄字多截掉一半
        this.textSpan.textContent = text;
        this.textSpan.setAttribute('data-text', text);

        if (this.button) {
            this.button.title = accessibleLabel;
            this.button.setAttribute('aria-label', accessibleLabel);

            const imageIcon = this.button.querySelector('img');
            if (imageIcon) {
                imageIcon.alt = accessibleLabel;
                if (hasFullTextLabel) {
                    imageIcon.removeAttribute('data-i18n-alt');
                }
            }

            const svgIcon = this.button.querySelector('svg');
            if (svgIcon) {
                svgIcon.setAttribute('aria-label', accessibleLabel);
            }

            if (hasFullTextLabel) {
                this.button.removeAttribute('data-i18n-title');
                this.button.removeAttribute('data-i18n-aria');
            }
        }
    }

    getOptionItems() {
        if (!this.dropdown) return [];
        return Array.from(this.dropdown.querySelectorAll('.dropdown-item[role="option"]'));
    }

    focusOptionAt(items, index) {
        if (!Array.isArray(items) || items.length === 0) return null;
        const normalized = ((index % items.length) + items.length) % items.length;
        items.forEach((el, i) => {
            el.tabIndex = i === normalized ? 0 : -1;
        });
        const target = items[normalized];
        if (target && typeof target.focus === 'function') {
            target.focus({ preventScroll: true });
            if (typeof target.scrollIntoView === 'function') {
                target.scrollIntoView({ block: 'nearest' });
            }
        }
        return target;
    }

    getItemText(option) {
        const text = this.config.getText(option);
        // 有些选项的文字本身就是 i18n 键（包含点号，如 "live2d.addMotion"）
        if (typeof text === 'string' && text.includes('.') && !text.includes(' ')) {
            try {
                if (window.t && typeof window.t === 'function') {
                    return window.t(text) || text;
                }
            } catch (e) {
                // 翻译失败，继续使用原文本
            }
        }
        return text;
    }

    // 菜单开着时切语言：就地换字，不重建，键盘焦点和滚动位置都不动
    updateItemText() {
        if (!this.select) return;
        this.getOptionItems().forEach((item) => {
            const option = this.select.options[Number(item.dataset.optionIndex)];
            const textSpan = item.querySelector('.dropdown-item-text');
            if (!option || option.value !== item.dataset.value || !textSpan) return;
            const text = this.getItemText(option);
            textSpan.textContent = text;
            textSpan.setAttribute('data-text', text);
        });
    }

    updateDropdown() {
        if (!this.dropdown || !this.select) return;
        this.dropdown.innerHTML = '';

        const selectedOption = this.select.options[this.select.selectedIndex] || null;
        let hasFocusableOption = false;

        Array.from(this.select.options).forEach((option, optionIndex) => {
            if (this.config.shouldSkipOption(option)) return;

            const isSelected = option === selectedOption;
            const item = document.createElement('div');
            item.className = 'dropdown-item';
            item.dataset.value = option.value;
            item.dataset.optionIndex = String(optionIndex);
            item.setAttribute('role', 'option');
            item.setAttribute('aria-selected', isSelected ? 'true' : 'false');
            item.tabIndex = isSelected ? 0 : -1;
            if (isSelected) hasFocusableOption = true;
            if (option.dataset.itemId) {
                item.dataset.itemId = option.dataset.itemId;
            }

            const text = this.getItemText(option);

            // Steam 徽章放在最前面
            if (option.dataset.itemId) {
                const steamBadge = document.createElement('span');
                steamBadge.className = 'steam-badge';
                steamBadge.textContent = 'Steam';
                item.appendChild(steamBadge);
            }

            // 添加 VRM/MMD 子类型徽章
            const subType = option.getAttribute('data-sub-type');
            if (subType === 'vrm') {
                const badge = document.createElement('span');
                badge.className = 'vrm-badge';
                badge.textContent = 'VRM';
                item.appendChild(badge);
            } else if (subType === 'mmd') {
                const badge = document.createElement('span');
                badge.className = 'mmd-badge';
                badge.textContent = 'MMD';
                item.appendChild(badge);
            }

            const textSpan = document.createElement('span');
            textSpan.className = 'dropdown-item-text';
            textSpan.textContent = text;
            textSpan.setAttribute('data-text', text);
            item.appendChild(textSpan);

            item.addEventListener('click', (e) => {
                e.stopPropagation();
                this.selectItem(option.value, optionIndex, { restoreFocus: true });
            });
            this.dropdown.appendChild(item);
        });

        if (!hasFocusableOption) {
            const firstItem = this.dropdown.querySelector('.dropdown-item[role="option"]');
            if (firstItem) firstItem.tabIndex = 0;
        }
    }

    selectItem(value, optionIndex = -1, options = {}) {
        if (!this.select) return;
        if (Number.isInteger(optionIndex) && optionIndex >= 0 && optionIndex < this.select.options.length) {
            this.select.selectedIndex = optionIndex;
        } else {
            this.select.value = value;
        }
        this.select.dispatchEvent(new Event('change', { bubbles: true }));
        this.updateButtonText();
        this.hideDropdown({ restoreFocus: options?.restoreFocus === true });
        if (this.config.onChange) {
            this.config.onChange(value, this.select.options[this.select.selectedIndex]);
        }
    }

    static _externalHiders = [];

    static registerExternalHide(fn) {
        if (typeof fn === 'function' && !DropdownManager._externalHiders.includes(fn)) {
            DropdownManager._externalHiders.push(fn);
        }
    }

    static hideAll() {
        DropdownManager.instances.forEach(instance => { instance.hideDropdown(); });
        DropdownManager._externalHiders.forEach(fn => {
            try { fn(); } catch (_) { /* ignore */ }
        });
    }

    static updateAllButtonText() {
        DropdownManager.instances.forEach(instance => {
            instance.updateButtonText();
            instance.updateItemText();
        });
    }

    async showDropdown(options = {}) {
        if (!this.dropdown || this.config.disabled) return;

        // 在显示当前下拉菜单前，先隐藏并作废所有其他下拉菜单尚未完成的打开请求
        DropdownManager.hideAll();
        const openRequestSeq = (this._openRequestSeq || 0) + 1;
        this._openRequestSeq = openRequestSeq;

        // 如果有 onBeforeShow 回调，先执行它；等待期间若被关闭或被更新请求取代则放弃展开与聚焦
        if (typeof this.config.onBeforeShow === 'function') {
            await this.config.onBeforeShow();
            if (openRequestSeq !== this._openRequestSeq || !this.dropdown || this.config.disabled) {
                return;
            }
        }

        this.updateDropdown();
        this.dropdown.style.display = 'block';
        this.button?.parentElement?.classList.add('is-open');
        this.button?.setAttribute('aria-expanded', 'true');
        // 侧栏会裁切、会滚：菜单画到最上层，按按钮上下剩的高度封顶
        // 宽度跟着选项走，最窄和按钮一样
        this.dropdown.style.minWidth = `${this.button?.getBoundingClientRect().width || 0}px`;
        this._stopFloat = window.NekoUI?.floatMenu?.(this.dropdown, this.button, {
            maxHeight: 228,
            width: 'own',
            onLost: () => this.hideDropdown()
        }) || null;

        const isLegacyHidden = Boolean(this.button?.closest?.('.mm-legacy-type-bridge'));
        if (options?.focus !== false && !isLegacyHidden) {
            const items = this.getOptionItems();
            if (items.length > 0) {
                const focusTarget = options?.focusTarget || 'selected';
                let targetIndex = 0;
                if (focusTarget === 'last') {
                    targetIndex = items.length - 1;
                } else if (focusTarget === 'selected') {
                    const selectedIdx = items.findIndex((el) => el.getAttribute('aria-selected') === 'true');
                    targetIndex = selectedIdx >= 0 ? selectedIdx : 0;
                }
                this.focusOptionAt(items, targetIndex);
            }
        }

        // 检测是否显示滚动条
        this._scrollbarRafId = requestAnimationFrame(() => {
            if (this.dropdown && this.dropdown.style.display === 'block') {
                if (this.dropdown.scrollHeight > this.dropdown.clientHeight) {
                    this.dropdown.classList.add('has-scrollbar');
                } else {
                    this.dropdown.classList.remove('has-scrollbar');
                }
            }
        });
    }

    hideDropdown(options = {}) {
        this._openRequestSeq = (this._openRequestSeq || 0) + 1;
        if (this._scrollbarRafId) {
            cancelAnimationFrame(this._scrollbarRafId);
            this._scrollbarRafId = null;
        }
        const wasOpen = Boolean(this.dropdown && this.dropdown.style.display === 'block');
        this._stopFloat?.();
        this._stopFloat = null;
        if (this.dropdown) {
            this.dropdown.style.display = 'none';
            this.dropdown.style.minWidth = '';
            this.dropdown.classList.remove('has-scrollbar');
        }
        this.button?.parentElement?.classList.remove('is-open');
        this.button?.setAttribute('aria-expanded', 'false');
        if (
            options?.restoreFocus === true
            && wasOpen
            && this.button
            && !this.button.disabled
            && typeof this.button.focus === 'function'
        ) {
            this.button.focus({ preventScroll: true });
        }
    }

    async toggleDropdown() {
        if (this.config.disabled) return;
        const isVisible = this.dropdown && this.dropdown.style.display === 'block';
        if (isVisible) {
            this.hideDropdown({ restoreFocus: true });
        } else {
            await this.showDropdown();
        }
    }

    initDropdown() {
        if (!this.button || !this.dropdown) return;
        this.button.setAttribute('aria-haspopup', 'listbox');
        this.button.setAttribute('aria-expanded', 'false');
        if (this.dropdown.id) {
            this.button.setAttribute('aria-controls', this.dropdown.id);
        }
        this.dropdown.setAttribute('role', 'listbox');
        if (this.button.id) {
            this.dropdown.setAttribute('aria-labelledby', this.button.id);
        }

        this.button.addEventListener('click', (e) => {
            e.stopPropagation();
            if (this.button.disabled) {
                return;
            }
            this.toggleDropdown().catch(err => console.error('[DropdownManager] toggle failed:', err));
        });

        this.button.addEventListener('keydown', (e) => {
            if (this.button.disabled) return;
            const isVisible = this.dropdown && this.dropdown.style.display === 'block';
            if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                e.preventDefault();
                e.stopPropagation();
                if (isVisible) {
                    const items = this.getOptionItems();
                    this.focusOptionAt(items, e.key === 'ArrowUp' ? items.length - 1 : 0);
                } else {
                    this.showDropdown({ focusTarget: e.key === 'ArrowUp' ? 'last' : 'selected' })
                        .catch(err => console.error('[DropdownManager] keyboard open failed:', err));
                }
            } else if (e.key === 'Escape' && isVisible) {
                e.preventDefault();
                e.stopPropagation();
                this.hideDropdown({ restoreFocus: true });
            }
        });

        this.dropdown.addEventListener('keydown', (e) => {
            const items = this.getOptionItems();
            if (e.key === 'Escape') {
                e.preventDefault();
                e.stopPropagation();
                this.hideDropdown({ restoreFocus: true });
                return;
            }
            if (e.key === 'Tab') {
                this.hideDropdown({ restoreFocus: false });
                return;
            }
            if (!items.length) return;
            const activeIndex = items.indexOf(document.activeElement);
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                e.stopPropagation();
                this.focusOptionAt(items, activeIndex >= 0 ? activeIndex + 1 : 0);
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                e.stopPropagation();
                this.focusOptionAt(items, activeIndex >= 0 ? activeIndex - 1 : items.length - 1);
            } else if (e.key === 'Home') {
                e.preventDefault();
                e.stopPropagation();
                this.focusOptionAt(items, 0);
            } else if (e.key === 'End') {
                e.preventDefault();
                e.stopPropagation();
                this.focusOptionAt(items, items.length - 1);
            } else if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                e.stopPropagation();
                const target = activeIndex >= 0 ? items[activeIndex] : items.find((el) => el.tabIndex === 0) || items[0];
                if (target) {
                    const parsedIdx = Number(target.dataset.optionIndex);
                    this.selectItem(
                        target.dataset.value,
                        Number.isInteger(parsedIdx) ? parsedIdx : -1,
                        { restoreFocus: true }
                    );
                }
            }
        });

        document.addEventListener('click', (e) => {
            if (!this.button.contains(e.target) && !this.dropdown.contains(e.target)) {
                this.hideDropdown();
            }
        });
    }

    enable() {
        if (this.button) this.button.disabled = false;
        if (this.select) this.select.disabled = false;
    }

    disable() {
        if (this.button) this.button.disabled = true;
        if (this.select) this.select.disabled = true;
        this.hideDropdown();
    }
}
