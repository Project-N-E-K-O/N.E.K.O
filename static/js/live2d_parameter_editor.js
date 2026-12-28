let currentStatusI18nSpec = null;
let initialParametersListHTML = '';

function triggerEmptyGroupConfetti(container) {
    const colors = [
        'var(--nk-lit-a)',
        'var(--nk-lit-b)',
        'var(--nk-pink)',
        'var(--nk-primary)',
        'var(--nk-star)'
    ];
    const shapes = ['circle', 'square', 'triangle'];

    for (let i = 0; i < 30; i++) {
        setTimeout(() => {
            const confetti = document.createElement('div');
            confetti.className = 'confetti';

            const color = colors[Math.floor(Math.random() * colors.length)];
            const shape = shapes[Math.floor(Math.random() * shapes.length)];
            const size = Math.random() * 8 + 6;

            confetti.style.left = Math.random() * 100 + '%';
            confetti.style.top = Math.random() * 30 + '%';
            confetti.style.width = size + 'px';
            confetti.style.height = size + 'px';
            confetti.style.backgroundColor = color;

            if (shape === 'circle') {
                confetti.style.borderRadius = '50%';
            } else if (shape === 'triangle') {
                confetti.style.width = '0';
                confetti.style.height = '0';
                confetti.style.backgroundColor = 'transparent';
                confetti.style.borderLeft = size / 2 + 'px solid transparent';
                confetti.style.borderRight = size / 2 + 'px solid transparent';
                confetti.style.borderBottom = size + 'px solid ' + color;
            }

            container.appendChild(confetti);

            requestAnimationFrame(() => {
                confetti.classList.add('active');
            });

            setTimeout(() => {
                confetti.remove();
            }, 1000);
        }, i * 30);
    }
}

function bindEmptyGroupPlaceholder() {
    const emptyGroup = document.querySelector('.parameter-group-empty');
    const emptyHeader = document.querySelector('.group-header-empty');
    const emptyHintText = document.querySelector('.empty-hint-text');
    const confettiContainer = document.querySelector('.confetti-container');

    if (!emptyGroup || !emptyHeader || emptyHeader.dataset.emptyBound === '1') return;
    emptyHeader.dataset.emptyBound = '1';

    let hintTextTimer = null;
    let hintClassTimer = null;

    const toggleEmptyGroup = () => {
        const wasExpanded = emptyGroup.classList.contains('expanded');
        emptyGroup.classList.toggle('expanded');
        emptyHeader.setAttribute('aria-expanded', !wasExpanded);

        if (emptyHintText) {
            if (hintTextTimer) {
                clearTimeout(hintTextTimer);
                hintTextTimer = null;
            }
            if (hintClassTimer) {
                clearTimeout(hintClassTimer);
                hintClassTimer = null;
            }

            if (!wasExpanded) {
                emptyHintText.classList.add('flash');
                hintTextTimer = setTimeout(() => {
                    if (emptyGroup.classList.contains('expanded')) {
                        emptyHintText.textContent = translateEditor('live2d.parameterEditor.foundYou', '你找到我了！');
                    }
                    hintTextTimer = null;
                }, 150);
                hintClassTimer = setTimeout(() => {
                    emptyHintText.classList.remove('flash');
                    hintClassTimer = null;
                }, 500);

                if (confettiContainer) {
                    triggerEmptyGroupConfetti(confettiContainer);
                }
            } else {
                emptyHintText.classList.remove('flash');
                emptyHintText.textContent = translateEditor('live2d.parameterEditor.emptyHint', '里面什么也没有！');
            }
        }
    };

    emptyHeader.addEventListener('click', toggleEmptyGroup);
    emptyHeader.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            toggleEmptyGroup();
        }
    });
}

// 等待i18next初始化完成并更新页面文本
function updatePageTranslations() {
    // 先保护需要特殊处理的元素，临时移除data-i18n属性
    const emptyHeaderText = document.querySelector('.parameter-group-empty .group-header-text');
    const emptyI18nKey = emptyHeaderText ? emptyHeaderText.getAttribute('data-i18n') : null;

    if (emptyHeaderText && emptyI18nKey) {
        emptyHeaderText.removeAttribute('data-i18n');
    }

    // 更新所有带有data-i18n属性的元素（现在status-text有data-i18n，但status本身没有）
    if (window.updatePageTexts && typeof window.updatePageTexts === 'function') {
        window.updatePageTexts();
    } else if (window.t && typeof window.t === 'function') {
        // 手动更新所有data-i18n元素
        document.querySelectorAll('[data-i18n]').forEach(el => {
            const key = el.getAttribute('data-i18n');
            if (key) {
                try {
                    const translated = window.t(key);
                    if (translated !== key && el.textContent !== translated) {
                        el.textContent = translated;
                    }
                } catch (e) {
                    console.warn('翻译失败:', key, e);
                }
            }
        });
    }

    // 更新所有 round-stroke-text 元素的 data-text 属性（用于 CSS 伪元素显示）
    document.querySelectorAll('.round-stroke-text[data-i18n]').forEach(el => {
        const key = el.getAttribute('data-i18n');
        if (key && window.t && typeof window.t === 'function') {
            try {
                const translated = window.t(key);
                if (translated && translated !== key) {
                    el.setAttribute('data-text', translated);
                    el.textContent = translated;
                }
            } catch (e) {
                console.warn('更新 data-text 失败:', key, e);
            }
        }
    });

    // 恢复emptyHeaderText的data-i18n属性
    if (emptyHeaderText && emptyI18nKey) {
        emptyHeaderText.setAttribute('data-i18n', emptyI18nKey);
        const translated = window.t ? window.t(emptyI18nKey) : emptyI18nKey;
        if (translated && translated !== emptyI18nKey && emptyHeaderText.textContent !== translated) {
            emptyHeaderText.textContent = translated;
        }
    }

    refreshCurrentStatusTranslation();
}

// 监听i18next初始化完成事件
document.addEventListener('DOMContentLoaded', function () {
    if (parametersList && !initialParametersListHTML) {
        initialParametersListHTML = parametersList.innerHTML;
    }
    // 立即尝试更新一次
    updatePageTranslations();

    // 空状态下拉框展开/折叠事件
    bindEmptyGroupPlaceholder();

    // 监听语言变化事件
    window.addEventListener('localechange', function () {
        updatePageTranslations();
        updateModelSelectButtonText();
        updateModelDropdown();
        updateModelPlaceholder();
        if (live2dModel && !isLoadingModel && lastRenderedParamLocale !== null && getCurrentUiLocale() !== lastRenderedParamLocale) {
            displayParameters({ preserveSelection: true });
        }
    });

    // 延迟更新（等待i18next完全初始化）
    setTimeout(updatePageTranslations, 500);
    setTimeout(updatePageTranslations, 1000);
});

let live2dModel = null;
let currentModelInfo = null;
let parameterInfo = null;
let parameterGroups = {};
// 独立编辑草稿：只由用户操作更新，避免 motion/物理/呼吸的瞬时值混入保存结果。
let draftParameters = {};
let draftParameterIndexes = {};
let parameterCatalog = [];
let parameterCatalogByIndex = new Map();

// 加载状态与串行切换队列，防止并发调用 live2dManager.loadModel 触发锁冲突或旧加载回写覆盖舞台
let isLoadingModel = false;
let activeLoadTask = null;
let activeLoadingModelName = null;
let activePreStageAbortController = null;
let queuedModelName = null;

// 参数名称中文翻译映射
const parameterNameTranslations = {
    // 面部
    'Angle_X': '头部左右旋转',
    'Angle_Y': '头部上下旋转',
    'Angle_Z': '头部左右倾斜',
    'Blush': '脸颊红晕',
    'Face Ink_Display': '面部墨水显示',

    // 眼睛
    'Eye L_Open': '左眼开合',
    'Eye L_Smile': '左眼微笑',
    'Eye L_Deformation': '左眼变形',
    'Eye R_Open': '右眼开合',
    'Eye R_Smile': '右眼微笑',
    'Eye R_Deformation': '右眼变形',
    'Eyeballs_X': '眼球左右',
    'Eyeballs_Y': '眼球上下',
    'Eyeballs_Shrink': '眼球缩放',
    'Eyes_Effect': '眼睛特效',

    // 眉毛
    'Eyebrow L_Y': '左眉上下',
    'Eyebrow R_Y': '右眉上下',
    'Eyebrow L_X': '左眉左右',
    'Eyebrow R_X': '右眉左右',
    'Eyebrow L_Angle': '左眉角度',
    'Eyebrow R_Angle': '右眉角度',
    'Eyebrow L_Form': '左眉形状',
    'Eyebrow R_Form': '右眉形状',

    // 嘴巴
    'Mouth_Open_Y': '嘴巴开合',
    'Mouth_Form': '嘴巴形状',
    'Mouth_X': '嘴巴左右',
    'Mouth_Y': '嘴巴上下',
    'Mouth_Smile': '嘴巴微笑',
    'Mouth_Pucker': '嘴巴撅起',
    'Mouth_Stretch': '嘴巴拉伸',
    'Mouth_Shrug': '嘴巴耸肩',
    'Mouth_Left': '嘴巴左移',
    'Mouth_Right': '嘴巴右移',

    // 手臂
    'Arm L A_Shoulder Rotation': '左臂A_肩膀旋转',
    'Arm L A_Elbow Rotation': '左臂A_手肘旋转',
    'Arm L A_Wrist Rotation': '左臂A_手腕旋转',
    'Arm R A_Shoulder Rotation': '右臂A_肩膀旋转',
    'Arm R A_Elbow Rotation': '右臂A_手肘旋转',
    'Arm R A_Wrist Rotation': '右臂A_手腕旋转',
    'Arm L B_Shoulder Rotation': '左臂B_肩膀旋转',
    'Arm L B_Elbow Rotation': '左臂B_手肘旋转',
    'Arm L B_Wrist Rotation': '左臂B_手腕旋转',
    'Arm R B_Shoulder Rotation': '右臂B_肩膀旋转',
    'Arm R B_Elbow Rotation': '右臂B_手肘旋转',
    'Arm R B_Wrist Rotation': '右臂B_手腕旋转',
    'Hand L A': '左手A',
    'Hand R A': '右手A',
    'Hand L B': '左手B',
    'Hand R B': '右手B',
    'Wand Rotation': '法杖旋转',
    'Dropping Ink': '滴落墨水',
    'Dropping Ink_Rotation': '滴落墨水旋转',
    'Dropping Ink_Display': '滴落墨水显示',
    'Hat Deformation': '帽子变形',
    'Arm R B_Arm Y': '右臂B_手臂Y',

    // 身体
    'Body_Angle_X': '身体左右旋转',
    'Body_Angle_Y': '身体上下旋转',
    'Body_Angle_Z': '身体左右倾斜',
    'Body_Scale_X': '身体横向缩放',
    'Body_Scale_Y': '身体纵向缩放',
    'Shoulder L_Y': '左肩上下',
    'Shoulder R_Y': '右肩上下',

    // 嘴巴（口型）
    'A': '口型A',
    'I': '口型I',
    'U': '口型U',
    'E': '口型E',
    'O': '口型O',
    'Mouth Corner Upward': '嘴角上扬',
    'Mouth Corner Downward': '嘴角下扬',
    'Pouting Mouth': '嘟嘴',
    'Pouting Mouth Line': '嘟嘴线条',

    // 头发
    'Hair': '头发',
    'Hair_Front': '前发',
    'Hair_Back': '后发',
    'Hair_Side': '侧发',

    // 其他
    'Overall': '整体',
    'Sway': '摇摆',
    'Heart': '心形',
    'Ink': '墨水',
    'Explosion': '爆炸',
    'Rabbit': '兔子',
    'Aura': '光环',
    'Light': '光线',
    'Overall Effect': '整体特效',
    'Overall Color': '整体颜色',
    'Overall Color 2': '整体颜色2'
};

// 判断参数是否重要（用于外观定制）
function isParameterImportant(paramId, paramName) {
    const nameLower = (paramName || paramId || '').toLowerCase();
    const idLower = (paramId || '').toLowerCase();

    // 不重要的参数（技术/动画参数，应该隐藏）
    const unimportantPatterns = [
        // 头部/身体角度（用于动画，不是外观）
        'angle_x', 'angle_y', 'angle_z',
        'body rotation', 'body_angle',
        // 口型参数（用于语音同步）
        '^a$', '^i$', '^u$', '^e$', '^o$',
        // 呼吸等动画参数
        'breath',
        // 手臂旋转（用于动画姿态，不是外观定制）
        'arm.*rotation', 'shoulder.*rotation', 'elbow.*rotation', 'wrist.*rotation',
        // 特效参数（除非是外观相关的）
        'ink.*rotation', 'dropping ink.*rotation', 'wand.*rotation',
        'explosion', 'rabbit', 'aura', 'light',
        // 技术参数
        'paramall', 'paramallx', 'paramally',
        // 位置参数
        'position', 'scale'
    ];

    // 检查是否匹配不重要模式
    for (const pattern of unimportantPatterns) {
        const regex = new RegExp(pattern, 'i');
        if (regex.test(nameLower) || regex.test(idLower)) {
            return false;
        }
    }
    // 不匹配则默认显示（包括未知参数）
    return true;
}

// 获取参数的中文名称
function getParameterChineseName(englishName) {
    // 规范化输入，防止 null/undefined 调用字符串方法
    const safeName = englishName ? String(englishName) : '';

    // 直接匹配
    if (parameterNameTranslations[safeName]) {
        return parameterNameTranslations[safeName];
    }

    // 转义正则特殊字符
    const escapeRegex = (str) => str.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

    // 部分匹配（处理带前缀的情况）
    for (const [key, value] of Object.entries(parameterNameTranslations)) {
        // 跳过长度小于2的键，避免单字母误匹配
        if (key.length < 2) continue;
        
        // 使用单词边界匹配，避免子字符串误匹配（如 "A" 匹配 "Angle"）
        const regex = new RegExp('\\b' + escapeRegex(key) + '\\b', 'i');
        if (regex.test(safeName)) {
            return value;
        }
    }

    // 智能翻译常见单词
    let translated = safeName;
    
    // 使用单词边界匹配，确保只替换完整的单词
    const wordReplace = (text, eng, chi) => {
        return text.replace(new RegExp('\\b' + escapeRegex(eng) + '\\b', 'gi'), chi);
    };

    translated = wordReplace(translated, 'Eye L', '左眼');
    translated = wordReplace(translated, 'Eye R', '右眼');
    translated = wordReplace(translated, 'Arm L', '左臂');
    translated = wordReplace(translated, 'Arm R', '右臂');
    translated = wordReplace(translated, 'Hand L', '左手');
    translated = wordReplace(translated, 'Hand R', '右手');
    translated = wordReplace(translated, 'Eyebrow L', '左眉');
    translated = wordReplace(translated, 'Eyebrow R', '右眉');
    translated = wordReplace(translated, 'Rotation', '旋转');
    translated = wordReplace(translated, 'Angle', '角度');
    translated = wordReplace(translated, 'Scale', '缩放');
    translated = wordReplace(translated, 'Open', '开合');
    translated = wordReplace(translated, 'Smile', '微笑');
    translated = wordReplace(translated, 'Form', '形状');
    translated = wordReplace(translated, 'Deformation', '变形');
    translated = wordReplace(translated, 'Shoulder', '肩膀');
    translated = wordReplace(translated, 'Elbow', '手肘');
    translated = wordReplace(translated, 'Wrist', '手腕');
    translated = wordReplace(translated, 'Body', '身体');
    translated = wordReplace(translated, 'Hair', '头发');
    translated = wordReplace(translated, 'Mouth', '嘴巴');
    translated = wordReplace(translated, 'Face', '面部');
    translated = wordReplace(translated, 'Effect', '特效');
    translated = wordReplace(translated, 'Color', '颜色');

    // 处理嘴型 A/I/U/E/O，使用单词边界和分组
    translated = translated.replace(/\b(A|I|U|E|O)\b/gi, (match) => {
        const mouthMap = { 'A': '啊', 'I': '一', 'U': '五', 'E': '额', 'O': '哦' };
        return mouthMap[match.toUpperCase()] || match;
    });

    translated = translated.replace(/_/g, ' ');

    return translated || safeName;
}

const modelSelect = document.getElementById('model-select');
const modelSelectWrapper = document.getElementById('model-select-wrapper');
let modelSelectBtn = document.getElementById('model-select-btn');
let modelSelectText = document.getElementById('model-select-text');
const modelDropdown = document.getElementById('model-dropdown');
const parametersList = document.getElementById('parameters-list');
if (parametersList && !initialParametersListHTML) {
    initialParametersListHTML = parametersList.innerHTML;
}
const parametersListHeaderText = document.querySelector('.parameters-list-header-text');
const parameterCategoryBar = document.getElementById('parameter-category-bar');
const parameterCategoryTabs = document.getElementById('parameter-category-tabs');
const parameterCategoryAllBtn = document.getElementById('parameter-category-all');
const resetAllBtn = document.getElementById('reset-all-btn');
const saveBtn = document.getElementById('save-btn');
const statusDiv = document.getElementById('status');
const backToMainBtn = document.getElementById('backToMainBtn');
let modelSelectControl = null;

let activeCategoryMode = null; // 'all' | 'group' | null
let activeParameterCategory = null;
let selectedGroupIds = new Set();
let expandedGroupIds = new Set();
let currentGroupIdsByName = new Map();
let lastRenderedParamLocale = null;

function getCurrentUiLocale() {
    const lang = (window.i18next && window.i18next.language)
        || document.documentElement.lang
        || 'zh-CN';
    return String(lang).trim() || 'zh-CN';
}

function isChineseUiLocale() {
    return /^zh\b/i.test(getCurrentUiLocale());
}

function getDisplayParameterName(rawName, isZh) {
    if (isZh) return getParameterChineseName(rawName);
    const safeName = rawName ? String(rawName) : '';
    return safeName.replace(/_/g, ' ').replace(/\s+/g, ' ').trim() || safeName;
}

function syncParameterItemModified(paramItem, value) {
    if (!paramItem) return;
    const rawDefault = paramItem.dataset.defaultValue;
    const paramId = paramItem.dataset.paramId || '';
    const numValue = Number(value);
    let isModified = false;
    if (rawDefault !== undefined && rawDefault !== '' && Number.isFinite(numValue)) {
        const defaultNum = Number(rawDefault);
        if (Number.isFinite(defaultNum)) {
            isModified = Math.abs(numValue - defaultNum) > 1e-4;
        }
    } else if (paramId && Object.prototype.hasOwnProperty.call(draftParameters, paramId)) {
        isModified = true;
    }
    paramItem.classList.toggle('is-modified', isModified);
}

function updateCategoryTabsScrollMask() {
    if (!parameterCategoryTabs) return;
    const { scrollLeft, scrollWidth, clientWidth } = parameterCategoryTabs;
    const maxScroll = Math.max(0, scrollWidth - clientWidth);
    parameterCategoryTabs.classList.toggle('has-scroll-left', scrollLeft > 2);
    parameterCategoryTabs.classList.toggle('has-scroll-right', maxScroll - scrollLeft > 2);
}

if (parameterCategoryTabs) {
    parameterCategoryTabs.addEventListener('scroll', updateCategoryTabsScrollMask, { passive: true });
    parameterCategoryTabs.addEventListener('wheel', (e) => {
        if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
            const maxScroll = parameterCategoryTabs.scrollWidth - parameterCategoryTabs.clientWidth;
            if (maxScroll > 1) {
                e.preventDefault();
                parameterCategoryTabs.scrollLeft += e.deltaY;
            }
        }
    }, { passive: false });
}

if (parameterCategoryAllBtn) {
    parameterCategoryAllBtn.addEventListener('click', () => {
        selectParameterCategory({ mode: 'all', category: null }, { fromUser: true });
    });
}

if (parameterCategoryBar) {
    parameterCategoryBar.addEventListener('keydown', (e) => {
        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight' && e.key !== 'Home' && e.key !== 'End') return;
        const chips = Array.from(parameterCategoryBar.querySelectorAll('.l2d-category-chip'));
        if (!chips.length) return;
        const currentIdx = chips.indexOf(document.activeElement);
        if (currentIdx < 0) return;
        e.preventDefault();
        let nextIdx = currentIdx;
        if (e.key === 'ArrowRight') nextIdx = (currentIdx + 1) % chips.length;
        else if (e.key === 'ArrowLeft') nextIdx = (currentIdx - 1 + chips.length) % chips.length;
        else if (e.key === 'Home') nextIdx = 0;
        else if (e.key === 'End') nextIdx = chips.length - 1;
        const targetChip = chips[nextIdx];
        if (targetChip) {
            targetChip.focus();
            const targetMode = (targetChip === parameterCategoryAllBtn || targetChip.dataset.categoryMode === 'all')
                ? 'all'
                : 'group';
            selectParameterCategory(
                { mode: targetMode, category: targetMode === 'all' ? null : targetChip.dataset.category },
                { fromUser: true }
            );
        }
    });
}

window.addEventListener('resize', updateCategoryTabsScrollMask);

function formatParameterDisplayValue(value) {
    const num = Number(value);
    if (!Number.isFinite(num)) return '0';
    return Object.is(num, -0) ? '0' : String(num);
}

function initModelSelectControl() {
    if (modelSelectControl || !modelSelectWrapper || !modelSelect) return;
    if (!window.NekoUI || typeof window.NekoUI.createSelect !== 'function') return;

    const placeholder = translateEditor('live2d.parameterEditor.selectModel', '选择模型');
    modelSelectControl = window.NekoUI.createSelect({
        options: [],
        value: '',
        placeholderKey: 'live2d.parameterEditor.selectModel',
        placeholder,
        ariaLabelKey: 'live2d.parameterEditor.selectModel',
        ariaLabel: placeholder,
        className: 'model-select-trigger',
        onChange(nextValue) {
            if (!nextValue) return;
            modelSelect.value = nextValue;
            modelSelect.dispatchEvent(new Event('change', { bubbles: true }));
        }
    });

    const triggerEl = modelSelectControl.element;
    triggerEl.id = 'model-select-btn';
    triggerEl.setAttribute('data-i18n-title', 'live2d.parameterEditor.selectModel');
    triggerEl.title = placeholder;

    const valueEl = triggerEl.querySelector('.nk-select__value');
    if (valueEl) {
        valueEl.id = 'model-select-text';
        valueEl.classList.add('is-placeholder');
    }

    const legacyBtn = document.getElementById('model-select-btn');
    if (legacyBtn && legacyBtn !== triggerEl && legacyBtn.parentNode) {
        legacyBtn.parentNode.replaceChild(triggerEl, legacyBtn);
    } else {
        modelSelectWrapper.insertBefore(triggerEl, modelSelect);
    }

    modelSelectBtn = triggerEl;
    modelSelectText = valueEl || modelSelectText;
}

initModelSelectControl();

// 状态栏定时器 ID 与单调版本号（用于防止慢完成的旧操作覆盖新操作状态）
let statusTimeoutId = null;
let statusRevision = 0;

// 是否已选择模型（用于区分初始状态和用户主动选择）
let hasSelectedModel = false;
// 上一次成功加载的模型名称（用于加载失败时恢复选择器，支持再次选择失败项重试）
let lastLoadedModelName = '';

// 计算字符串的视觉宽度（中文字符宽度为2，其他为1）
function getVisualWidth(str) {
    let width = 0;
    for (const char of str) {
        width += char.charCodeAt(0) > 127 ? 2 : 1;
    }
    return width;
}

// 截断文本以适应最大视觉宽度
function truncateText(text, maxVisualWidth) {
    if (!text || getVisualWidth(text) <= maxVisualWidth) {
        return text;
    }
    let truncated = '';
    let currentWidth = 0;
    for (const char of text) {
        const charWidth = char.charCodeAt(0) > 127 ? 2 : 1;
        if (currentWidth + charWidth > maxVisualWidth - 3) break;
        truncated += char;
        currentWidth += charWidth;
    }
    return truncated + '...';
}

// ===== 跨页面通信系统 =====
// 使用 BroadcastChannel（如果可用）或 localStorage 作为后备
const CHANNEL_NAME = 'neko_page_channel';
const MESSAGE_TIMEOUT = 2000; // 最大等待时间（毫秒）
let broadcastChannel = null;
const MODEL_MANAGER_PARAMETER_SAVE_MARK_PREFIX = 'neko_model_manager_parameter_save_pending:';
const MODEL_MANAGER_CHARACTER_NAME_SESSION_KEY = 'neko_model_manager_lanlan_name';

function getParameterEditorCharacterName() {
    let characterName = '';
    try {
        const urlParams = new URLSearchParams(window.location.search);
        characterName = (urlParams.get('lanlan_name') || '').trim();
    } catch (_) {
        characterName = '';
    }
    if (characterName) {
        try {
            sessionStorage.setItem(MODEL_MANAGER_CHARACTER_NAME_SESSION_KEY, characterName);
        } catch (_) {}
        return characterName;
    }
    try {
        return (sessionStorage.getItem(MODEL_MANAGER_CHARACTER_NAME_SESSION_KEY) || '').trim();
    } catch (_) {
        return '';
    }
}

function getModelManagerParameterSaveMarkKey(characterName) {
    const normalizedName = String(characterName || '').trim();
    if (!normalizedName) return '';
    try {
        return MODEL_MANAGER_PARAMETER_SAVE_MARK_PREFIX + encodeURIComponent(normalizedName);
    } catch (_) {
        return '';
    }
}

function getModelManagerParameterSaveStorages() {
    const storages = [];
    try {
        if (window.sessionStorage) storages.push(window.sessionStorage);
    } catch (_) {}
    try {
        if (window.localStorage) storages.push(window.localStorage);
    } catch (_) {}
    return storages;
}

function markModelManagerNeedsSaveAfterParameterEdit(modelInfo) {
    const characterName = getParameterEditorCharacterName();
    const markKey = getModelManagerParameterSaveMarkKey(characterName);
    if (!markKey) return;

    const payload = JSON.stringify({
        lanlanName: characterName,
        modelName: modelInfo?.name || '',
        modelPath: modelInfo?.path || '',
        timestamp: Date.now()
    });

    for (const storage of getModelManagerParameterSaveStorages()) {
        try {
            storage.setItem(markKey, payload);
        } catch (_) {}
    }
}

// 初始化 BroadcastChannel（如果支持）
try {
    if (typeof BroadcastChannel !== 'undefined') {
        broadcastChannel = new BroadcastChannel(CHANNEL_NAME);
        console.log('[CrossPageComm] BroadcastChannel 已初始化');
    }
} catch (e) {
    console.log('[CrossPageComm] BroadcastChannel 不可用，将使用 localStorage 后备方案');
}

// 保留原有的简单发送函数（用于不需要确认的场景）
function sendMessageToMainPage(action, payload = {}) {
    try {
        const quiet = action === 'model_manager_window_state';
        const message = {
            ...payload,
            action: action,
            timestamp: Date.now()
        };

        // 优先使用 BroadcastChannel
        if (broadcastChannel) {
            broadcastChannel.postMessage(message);
            if (quiet) return;
        }

        // 同时使用 localStorage
        localStorage.setItem('nekopage_message', JSON.stringify(message));
        localStorage.removeItem('nekopage_message');
        if (!quiet) {
            window.dispatchEvent(new StorageEvent('storage', {
                key: 'nekopage_message',
                newValue: JSON.stringify(message)
            }));
        }
    } catch (e) {
        console.error('Cross-page communication failed in sendMessageToMainPage:', e);
    }
}

function interpolateFallback(template, params) {
    if (!template || !params || typeof params !== 'object') return template;
    return String(template).replace(/\{\{\s*(\w+)\s*\}\}/g, (match, name) => (
        Object.prototype.hasOwnProperty.call(params, name) && params[name] !== undefined
            ? String(params[name])
            : match
    ));
}

// 翻译辅助函数（避免覆盖全局 window.t 导致带 params 的 3 参数调用被 i18n-i18next.js 吞掉插值参数）
function translateEditor(key, fallback, params = {}) {
    if (fallback) {
        try {
            const i18nReady = (window.i18n && window.i18n.isInitialized)
                || (window.i18next && window.i18next.isInitialized);
            if (window.t && typeof window.t === 'function' && i18nReady) {
                const result = window.t(key, params);
                // 如果翻译成功且不是key本身，使用翻译结果
                if (result && result !== key) {
                    return result;
                }
            }
        } catch (e) {
            console.error(`[i18n] Translation failed for key "${key}":`, e);
        }
        // 始终返回插值后的中文fallback
        return interpolateFallback(fallback, params);
    }

    // 如果没有fallback，尝试翻译
    try {
        if (window.t && typeof window.t === 'function') {
            const result = window.t(key, params);
            if (result && result !== key) {
                return result;
            }
        }
    } catch (e) {
        console.error(`[i18n] Translation failed for key "${key}":`, e);
    }

    return key;
}

function resolveI18nParams(params) {
    if (!params || typeof params !== 'object') return {};
    const resolved = {};
    for (const [k, v] of Object.entries(params)) {
        if (v && typeof v === 'object' && typeof v.key === 'string') {
            resolved[k] = translateEditor(v.key, v.fallback || '', resolveI18nParams(v.params));
        } else {
            resolved[k] = v;
        }
    }
    return resolved;
}

function createLocalizedError(key, fallback, params = {}) {
    const err = new Error(translateEditor(key, fallback, resolveI18nParams(params)));
    err.i18nSpec = { key, fallback, params };
    return err;
}

function applyStatusI18nAttributes(statusTextSpan, i18nSpec) {
    if (!statusTextSpan) return;
    const hasParams = Boolean(i18nSpec && i18nSpec.params && Object.keys(i18nSpec.params).length > 0);
    if (i18nSpec && typeof i18nSpec.key === 'string' && !hasParams) {
        statusTextSpan.setAttribute('data-i18n', i18nSpec.key);
    } else {
        statusTextSpan.removeAttribute('data-i18n');
    }
}

function refreshCurrentStatusTranslation() {
    const statusTextSpan = document.getElementById('status-text');
    if (!statusTextSpan) return;
    if (currentStatusI18nSpec && typeof currentStatusI18nSpec.key === 'string') {
        const nextText = translateEditor(
            currentStatusI18nSpec.key,
            currentStatusI18nSpec.fallback || '',
            resolveI18nParams(currentStatusI18nSpec.params)
        );
        applyStatusI18nAttributes(statusTextSpan, currentStatusI18nSpec);
        statusTextSpan.textContent = nextText;
        statusTextSpan.title = nextText || '';
    } else {
        statusTextSpan.title = statusTextSpan.textContent || '';
    }
}

function showTranslatedStatus(key, fallback, params = {}, duration = 0, tone = 'idle') {
    const i18nSpec = { key, fallback, params };
    const message = translateEditor(key, fallback, resolveI18nParams(params));
    return showStatus(message, duration, tone, i18nSpec);
}

function showStatus(message, duration = 0, tone = 'idle', i18nSpec = null) {
    // 清除之前的定时器，防止状态被旧的定时器重置
    if (statusTimeoutId) {
        clearTimeout(statusTimeoutId);
        statusTimeoutId = null;
    }
    statusRevision += 1;
    const myRevision = statusRevision;

    currentStatusI18nSpec = (i18nSpec && typeof i18nSpec.key === 'string')
        ? {
            key: i18nSpec.key,
            fallback: i18nSpec.fallback || '',
            params: i18nSpec.params ? { ...i18nSpec.params } : {}
        }
        : null;

    const normalizedTone = tone || 'idle';
    if (statusDiv) {
        statusDiv.dataset.tone = normalizedTone;
    }

    let statusTextSpan = document.getElementById('status-text');
    if (!statusTextSpan && statusDiv) {
        // 如果结构被破坏了，重新创建 (使用 DOM API 避免 XSS)
        statusDiv.textContent = '';
        const dot = document.createElement('span');
        dot.className = 'nk-status-dot nk-status-dot--primary l2d-status-dot';
        dot.setAttribute('aria-hidden', 'true');

        const newSpan = document.createElement('span');
        newSpan.id = 'status-text';
        applyStatusI18nAttributes(newSpan, currentStatusI18nSpec);
        newSpan.textContent = message;
        newSpan.title = message || '';

        statusDiv.appendChild(dot);
        statusDiv.appendChild(newSpan);
        statusTextSpan = newSpan;
    } else if (statusTextSpan) {
        applyStatusI18nAttributes(statusTextSpan, currentStatusI18nSpec);
        statusTextSpan.textContent = message;
        statusTextSpan.title = message || '';
    }

    // 错误与警告保留展示直到下一次状态更新，避免几秒后被「就绪」静默覆盖导致无法完整阅读
    const shouldAutoReset = duration > 0 && normalizedTone !== 'danger' && normalizedTone !== 'warn';
    if (shouldAutoReset) {
        statusTimeoutId = setTimeout(() => {
            statusTimeoutId = null;
            if (statusRevision !== myRevision) return;
            const readySpec = { key: 'live2d.parameterEditor.ready', fallback: '就绪', params: {} };
            currentStatusI18nSpec = readySpec;
            const readyText = translateEditor(readySpec.key, readySpec.fallback);
            if (statusDiv) {
                statusDiv.dataset.tone = live2dModel ? 'ok' : 'idle';
            }
            if (statusTextSpan) {
                applyStatusI18nAttributes(statusTextSpan, readySpec);
                statusTextSpan.textContent = readyText;
                statusTextSpan.title = readyText;
            } else if (statusDiv) {
                // 兜底重建
                statusDiv.textContent = '';
                const dot = document.createElement('span');
                dot.className = 'nk-status-dot nk-status-dot--primary l2d-status-dot';
                dot.setAttribute('aria-hidden', 'true');
                const newSpan = document.createElement('span');
                newSpan.id = 'status-text';
                applyStatusI18nAttributes(newSpan, readySpec);
                newSpan.textContent = readyText;
                newSpan.title = readyText;
                statusDiv.appendChild(dot);
                statusDiv.appendChild(newSpan);
            }
        }, duration);
    }
    return myRevision;
}

// 返回L2D设置界面
backToMainBtn.addEventListener('click', () => {
    // 获取当前URL参数，保留lanlan_name等参数
    const characterName = getParameterEditorCharacterName();
    let targetUrl = '/model_manager';
    if (characterName) {
        targetUrl += `?lanlan_name=${encodeURIComponent(characterName)}`;
    }
    window.location.href = targetUrl;
});

// 备用下拉菜单开关：统一同步 hidden、视口定位/限高与按钮 aria-expanded
function setFallbackModelDropdownOpen(isOpen) {
    if (!modelDropdown || !modelSelectBtn || modelSelectControl) return;
    const shouldOpen = Boolean(isOpen);
    if (!shouldOpen) {
        modelDropdown.hidden = true;
        modelSelectBtn.setAttribute('aria-expanded', 'false');
        return;
    }

    const rect = modelSelectBtn.getBoundingClientRect();
    const spaceBelow = Math.max(0, window.innerHeight - rect.bottom - 12);
    const spaceAbove = Math.max(0, rect.top - 12);
    const openUpward = spaceBelow < 150 && spaceAbove > spaceBelow;
    const availableHeight = openUpward ? spaceAbove : spaceBelow;
    const maxHeight = availableHeight > 0 ? Math.min(300, Math.floor(availableHeight)) : 300;
    modelDropdown.style.minWidth = `${Math.round(rect.width)}px`;
    modelDropdown.style.maxHeight = `${maxHeight}px`;
    modelDropdown.hidden = false;

    const renderedWidth = modelDropdown.offsetWidth || Math.max(rect.width, 220);
    const left = Math.max(8, Math.min(rect.left, window.innerWidth - renderedWidth - 8));
    modelDropdown.style.left = `${Math.round(left)}px`;

    if (openUpward) {
        const renderedHeight = Math.min(modelDropdown.offsetHeight || modelDropdown.scrollHeight, maxHeight);
        modelDropdown.style.top = `${Math.max(8, Math.round(rect.top - renderedHeight - 6))}px`;
    } else {
        modelDropdown.style.top = `${Math.round(rect.bottom + 6)}px`;
    }

    modelSelectBtn.setAttribute('aria-expanded', 'true');
}

function syncFallbackDropdownSelection() {
    if (!modelDropdown || modelSelectControl) return;
    const activeValue = hasSelectedModel ? modelSelect.value : '';
    modelDropdown.querySelectorAll('.dropdown-item').forEach((item) => {
        const selected = Boolean(activeValue) && item.dataset.value === activeValue;
        item.setAttribute('aria-selected', selected ? 'true' : 'false');
    });
}

function clearLoadedModelState({ preserveSelect = false } = {}) {
    live2dModel = null;
    currentModelInfo = null;
    lastLoadedModelName = '';
    if (!preserveSelect) {
        hasSelectedModel = false;
    }
    parameterInfo = null;
    parameterGroups = {};
    draftParameters = {};
    draftParameterIndexes = {};
    parameterCatalog = [];
    parameterCatalogByIndex = new Map();
    activeCategoryMode = null;
    activeParameterCategory = null;
    selectedGroupIds = new Set();
    expandedGroupIds = new Set();
    currentGroupIdsByName = new Map();
    lastRenderedParamLocale = null;

    if (resetAllBtn) resetAllBtn.disabled = true;
    if (saveBtn) saveBtn.disabled = true;
    document.body.classList.remove('has-loaded-model');

    if (parameterCategoryBar) parameterCategoryBar.hidden = true;
    if (parameterCategoryTabs) parameterCategoryTabs.innerHTML = '';
    if (parametersListHeaderText) parametersListHeaderText.hidden = false;
    if (parametersList) {
        parametersList.classList.remove('is-single-category');
        parametersList.innerHTML = initialParametersListHTML;
        if (initialParametersListHTML) {
            // 存下的是登记表填图标之前的模板，占位 svg 要重新填
            if (window.NekoIcons) window.NekoIcons.hydrate(parametersList);
            bindEmptyGroupPlaceholder();
            updatePageTranslations();
        }
    }
    if (modelSelect && !preserveSelect) {
        modelSelect.value = '';
        modelSelect.selectedIndex = -1;
        updateModelSelectButtonText();
    }
}

function restoreModelSelectionAfterFailure() {
    if (!modelSelect) return;
    const canRestorePrevious = Boolean(lastLoadedModelName)
        && Array.from(modelSelect.options).some((opt) => opt.value === lastLoadedModelName);
    if (canRestorePrevious) {
        hasSelectedModel = true;
        modelSelect.value = lastLoadedModelName;
    } else {
        hasSelectedModel = false;
        modelSelect.value = '';
        modelSelect.selectedIndex = -1;
    }
    updateModelSelectButtonText();
}

// 加载模型列表
// 更新下拉菜单和按钮文字
function updateModelDropdown() {
    if (!modelSelect) return;

    initModelSelectControl();
    const options = Array.from(modelSelect.querySelectorAll('option'));

    if (modelSelectControl) {
        const items = options
            .filter((option) => option.value !== '')
            .map((option) => ({
                value: option.value,
                label: option.textContent || option.value || ''
            }));
        modelSelectControl.setOptions(items);
        modelSelectControl.setDisabled(items.length === 0);
        updateModelSelectButtonText();
        return;
    }

    if (!modelDropdown) return;
    modelDropdown.setAttribute('role', 'listbox');
    modelDropdown.innerHTML = '';

    options.forEach((option) => {
        const item = document.createElement('button');
        item.type = 'button';
        item.className = 'nk-select__option dropdown-item';
        item.setAttribute('role', 'option');
        item.setAttribute(
            'aria-selected',
            hasSelectedModel && option.value !== '' && option.value === modelSelect.value ? 'true' : 'false'
        );
        item.dataset.value = option.value;

        const textSpan = document.createElement('span');
        textSpan.className = 'nk-select__option-text dropdown-item-text';
        const text = option.textContent || option.value || '';
        textSpan.textContent = text;
        item.appendChild(textSpan);

        item.addEventListener('click', (e) => {
            e.stopPropagation();
            const value = item.dataset.value;
            modelSelect.value = value;
            modelSelect.dispatchEvent(new Event('change', { bubbles: true }));
            setFallbackModelDropdownOpen(false);
        });

        modelDropdown.appendChild(item);
    });
    setFallbackModelDropdownOpen(false);
}

// 更新按钮文字
function updateModelSelectButtonText() {
    if (!modelSelect) return;

    const placeholderText = translateEditor('live2d.parameterEditor.selectModel', '选择模型');

    if (modelSelectControl) {
        if (hasSelectedModel && modelSelect.value) {
            const selectedOption = modelSelect.options[modelSelect.selectedIndex];
            const fullText = selectedOption ? selectedOption.textContent : modelSelect.value;
            modelSelectControl.setValue(modelSelect.value);
            if (modelSelectText) {
                modelSelectText.classList.remove('is-placeholder');
                modelSelectText.removeAttribute('data-i18n');
            }
            if (modelSelectBtn) {
                modelSelectBtn.title = fullText;
                modelSelectBtn.removeAttribute('data-i18n-title');
            }
        } else {
            modelSelectControl.setValue('');
            if (modelSelectText) {
                modelSelectText.textContent = placeholderText;
                modelSelectText.classList.add('is-placeholder');
                modelSelectText.setAttribute('data-i18n', 'live2d.parameterEditor.selectModel');
            }
            if (modelSelectBtn) {
                modelSelectBtn.title = placeholderText;
                modelSelectBtn.setAttribute('data-i18n-title', 'live2d.parameterEditor.selectModel');
                modelSelectBtn.setAttribute('aria-label', placeholderText);
            }
        }
        return;
    }

    if (!modelSelectText) return;
    if (hasSelectedModel && modelSelect.value) {
        const selectedOption = modelSelect.options[modelSelect.selectedIndex];
        const fullText = selectedOption ? selectedOption.textContent : modelSelect.value;
        modelSelectText.textContent = fullText;
        modelSelectText.classList.remove('is-placeholder');
        modelSelectText.removeAttribute('data-i18n');
        if (modelSelectBtn) {
            modelSelectBtn.title = fullText;
            modelSelectBtn.removeAttribute('data-i18n-title');
        }
    } else {
        modelSelectText.textContent = placeholderText;
        modelSelectText.classList.add('is-placeholder');
        modelSelectText.setAttribute('data-i18n', 'live2d.parameterEditor.selectModel');
        if (modelSelectBtn) {
            modelSelectBtn.title = placeholderText;
            modelSelectBtn.setAttribute('data-i18n-title', 'live2d.parameterEditor.selectModel');
        }
    }
    syncFallbackDropdownSelection();
}

// 缓存模型列表，避免重复请求
let cachedModelList = null;

async function loadModelList() {
    try {
        if (cachedModelList) {
            renderModelList(cachedModelList);
            return;
        }
        const response = await fetch('/api/live2d/models');
        const data = await response.json();

        // API可能直接返回数组，也可能返回 {success: true, models: [...]}
        let models = [];
        if (Array.isArray(data)) {
            models = data;
        } else if (data.success && Array.isArray(data.models)) {
            models = data.models;
        } else if (data.models && Array.isArray(data.models)) {
            models = data.models;
        }

        cachedModelList = models;
        renderModelList(models);
    } catch (error) {
        console.error('加载模型列表失败:', error);
        modelSelect.innerHTML = `<option value="">${translateEditor('live2d.parameterEditor.loadFailed', '加载失败')}</option>`;
        updateModelDropdown();
        updateModelSelectButtonText();
        showTranslatedStatus(
            'live2d.parameterEditor.modelListLoadFailed',
            '加载模型列表失败: {{error}}',
            { error: error && error.i18nSpec ? error.i18nSpec : error.message },
            0,
            'danger'
        );
    }
}

function renderModelList(models) {
    if (models.length > 0) {
        modelSelect.innerHTML = '';
        models.forEach(model => {
            const option = document.createElement('option');
            option.value = model.name;
            option.textContent = model.display_name || model.name;
            modelSelect.appendChild(option);
        });
        if (!hasSelectedModel) {
            modelSelect.selectedIndex = -1;
        }
        updateModelDropdown();
        updateModelSelectButtonText();
        showTranslatedStatus('live2d.parameterEditor.modelListLoaded', '模型列表加载成功', {}, 2000, 'ok');
    } else {
        modelSelect.innerHTML = `<option value="">${translateEditor('live2d.parameterEditor.noModels', '暂无模型')}</option>`;
        updateModelDropdown();
        updateModelSelectButtonText();
        showTranslatedStatus('live2d.parameterEditor.noModelsFound', '未找到模型', {}, 0, 'warn');
    }
}

// 更新模型选择器的占位符文本
function updateModelPlaceholder() {
    const placeholderOption = modelSelect.querySelector('option[value=""]');
    if (placeholderOption) {
        // 检查当前占位符文本，根据内容决定使用哪个翻译键
        const currentText = placeholderOption.textContent;
        if (currentText.includes('暂无') || currentText.includes('No models')) {
            placeholderOption.textContent = translateEditor('live2d.parameterEditor.noModels', '暂无模型');
        } else if (currentText.includes('加载') || currentText.includes('Loading')) {
            placeholderOption.textContent = translateEditor('live2d.parameterEditor.loading', '加载中...');
        } else {
            placeholderOption.textContent = translateEditor('live2d.parameterEditor.pleaseSelectModelOption', '选择模型');
        }
    }
}

// 加载模型参数信息（只返回结果，不提前覆盖当前已加载模型的全局状态）
async function loadParameterInfo(modelName, { signal } = {}) {
    try {
        const response = await fetch(
            `/api/live2d/model_parameters/${encodeURIComponent(modelName)}`,
            signal ? { signal } : undefined
        );
        const data = await response.json();
        if (data.success) {
            return {
                parameters: data.parameters || [],
                parameterGroups: data.parameter_groups || {}
            };
        }
        console.warn('无法加载参数信息:', data.error);
        return { parameters: [], parameterGroups: {} };
    } catch (error) {
        if (signal && signal.aborted) {
            throw error;
        }
        console.error('加载参数信息失败:', error);
        return { parameters: [], parameterGroups: {} };
    }
}

function normalizeModelPathForMatch(modelPath) {
    if (typeof modelPath !== 'string') return '';
    return modelPath.split('#')[0].split('?')[0];
}

// 加载模型（串行排队并合并快速连续切换，保证永远不与 live2dManager 加载锁冲突）
function loadModel(modelName) {
    if (!modelName) return Promise.resolve();
    // 空闲时重复选择当前已加载模型（例如兜底原生下拉框触发的同值 change）直接短路，不启动队列
    if (
        !activeLoadTask
        && modelName === lastLoadedModelName
        && currentModelInfo
        && currentModelInfo.name === modelName
        && live2dModel
    ) {
        if (modelSelect) {
            modelSelect.value = modelName;
            updateModelSelectButtonText();
        }
        return Promise.resolve();
    }
    // 保留同名排队目标：若当前目标成功提交则消费并跳过重载；若当前加载失败则自动保留重试机会
    queuedModelName = modelName;
    if (activeLoadTask) {
        if (activeLoadingModelName && activeLoadingModelName !== modelName && activePreStageAbortController) {
            activePreStageAbortController.abort();
        }
        return activeLoadTask;
    }
    const task = processModelLoadQueue();
    // 若队列在首次 await 前同步结束，finally 已将 isLoadingModel 置回 false，绝不能再把已完成 Promise 写进 activeLoadTask
    if (isLoadingModel) {
        activeLoadTask = task;
    }
    return task;
}

async function processModelLoadQueue() {
    isLoadingModel = true;
    if (resetAllBtn) resetAllBtn.disabled = true;
    if (saveBtn) saveBtn.disabled = true;
    try {
        while (queuedModelName) {
            const targetModelName = queuedModelName;
            queuedModelName = null;
            if (
                targetModelName === lastLoadedModelName
                && currentModelInfo
                && currentModelInfo.name === targetModelName
                && live2dModel
            ) {
                if (!queuedModelName) {
                    if (modelSelect) {
                        modelSelect.value = targetModelName;
                        updateModelSelectButtonText();
                    }
                    showTranslatedStatus('live2d.parameterEditor.ready', '就绪', {}, 0, 'ok');
                }
                continue;
            }
            activeLoadingModelName = targetModelName;
            try {
                await executeSingleModelLoad(targetModelName);
            } finally {
                activeLoadingModelName = null;
            }
        }
    } finally {
        isLoadingModel = false;
        activeLoadTask = null;
        activeLoadingModelName = null;
        activePreStageAbortController = null;
        const hasActiveModel = Boolean(live2dModel && currentModelInfo);
        if (resetAllBtn) resetAllBtn.disabled = !hasActiveModel;
        if (saveBtn) saveBtn.disabled = !hasActiveModel;
        if (live2dModel && lastRenderedParamLocale !== null && getCurrentUiLocale() !== lastRenderedParamLocale) {
            displayParameters({ preserveSelection: true });
        }
    }
}

async function executeSingleModelLoad(modelName) {
    const previousModel = live2dModel;
    const preStageController = typeof AbortController === 'function' ? new AbortController() : null;
    const preStageSignal = preStageController ? preStageController.signal : null;
    activePreStageAbortController = preStageController;
    const isSupersededBeforeStage = () => Boolean(
        (preStageSignal && preStageSignal.aborted)
        || (queuedModelName && queuedModelName !== modelName)
    );

    showTranslatedStatus('live2d.parameterEditor.loadingModel', '正在加载模型...');

    try {
        // 确保 PIXI 应用已初始化
        if (!window.live2dManager.pixi_app) {
            await window.live2dManager.initPIXI('live2d-canvas', 'live2d-container');
        }
        if (isSupersededBeforeStage()) return;

        // 加载参数信息（加载成功前不写入全局 parameterInfo / parameterGroups）
        const loadedParamData = await loadParameterInfo(modelName, { signal: preStageSignal });
        if (isSupersededBeforeStage()) return;

        // 获取模型信息（优先使用缓存）
        let models = cachedModelList;
        if (!models) {
            const modelsResponse = await fetch('/api/live2d/models', preStageSignal ? { signal: preStageSignal } : undefined);
            const modelsData = await modelsResponse.json();
            if (isSupersededBeforeStage()) return;

            // 处理API返回格式（可能是数组或对象）
            models = [];
            if (Array.isArray(modelsData)) {
                models = modelsData;
            } else if (modelsData.success && Array.isArray(modelsData.models)) {
                models = modelsData.models;
            } else if (modelsData.models && Array.isArray(modelsData.models)) {
                models = modelsData.models;
            }
            cachedModelList = models;
        }

        const modelInfo = models.find(m => m.name === modelName);
        if (!modelInfo) {
            throw createLocalizedError('live2d.parameterEditor.modelNotFound', '模型不存在');
        }
        if (isSupersededBeforeStage()) return;

        // 获取模型文件
        const filesResponse = await fetch(
            `/api/live2d/model_files/${encodeURIComponent(modelName)}`,
            preStageSignal ? { signal: preStageSignal } : undefined
        );
        const filesData = await filesResponse.json();
        if (isSupersededBeforeStage()) return;
        if (!filesData.success) {
            throw createLocalizedError('live2d.parameterEditor.cannotGetModelFiles', '无法获取模型文件');
        }

        // 构建模型配置
        let modelJsonUrl = modelInfo.path;
        const modelConfigRes = await fetch(modelJsonUrl, preStageSignal ? { signal: preStageSignal } : undefined);
        if (isSupersededBeforeStage()) return;
        if (!modelConfigRes.ok) {
            throw createLocalizedError('live2d.parameterEditor.cannotGetModelConfig', '无法获取模型配置');
        }
        const modelConfig = await modelConfigRes.json();
        if (isSupersededBeforeStage()) return;
        modelConfig.url = modelJsonUrl;

        // 加载用户偏好设置
        let modelPreferences = null;
        try {
            const preferences = await window.live2dManager.loadUserPreferences();
            if (isSupersededBeforeStage()) return;
            if (preferences && preferences.length > 0) {
                modelPreferences = preferences.find(p => p && p.model_path === modelJsonUrl);
            }
        } catch (e) {
            console.warn('加载用户偏好设置失败:', e);
        }
        if (isSupersededBeforeStage()) return;

        // 进入舞台加载后不再接受外部中止，确保 live2dManager.loadModel 串行完成后再切下一目标
        if (activePreStageAbortController === preStageController) {
            activePreStageAbortController = null;
        }

        // 加载模型（会自动从模型目录加载parameters.json）；保留旧模型直到新模型就绪，防止中途失败触发默认模型回退
        await window.live2dManager.loadModel(modelConfig, {
            loadEmotionMapping: false,
            dragEnabled: true,
            wheelEnabled: true,
            preferences: modelPreferences,
            parameterEditingMode: true,
            preservePreviousUntilLoaded: true,
            skipCloseWindows: true  // 参数编辑器页面不需要关闭其他窗口
        });

        const stageModel = window.live2dManager.getCurrentModel();
        const loadedPath = (window.live2dManager && window.live2dManager._lastLoadedModelPath)
            || (stageModel && stageModel.internalModel && stageModel.internalModel.settings && stageModel.internalModel.settings.url)
            || '';
        if (!stageModel || (loadedPath && normalizeModelPathForMatch(loadedPath) !== normalizeModelPathForMatch(modelJsonUrl))) {
            throw createLocalizedError('live2d.parameterEditor.loadedModelMismatch', '加载的模型与所选不一致');
        }

        // 即使队列中已有更新的模型待加载，此模型已实际切换上舞台，必须同步提交编辑器状态；
        // 这样若后续排队模型加载失败并保留舞台，编辑器仍与舞台实际模型完全一致。
        parameterInfo = loadedParamData.parameters;
        parameterGroups = loadedParamData.parameterGroups;
        currentModelInfo = modelInfo;
        lastLoadedModelName = modelInfo.name;
        live2dModel = stageModel;

        // 从已加载的有效覆盖项初始化编辑草稿。
        initializeParameterDraft();

        // 显示参数列表
        displayParameters();

        document.body.classList.add('has-loaded-model');

        // 若排队目标与刚刚成功提交的模型同名（如 B -> C -> B），消费该请求直接走正常成功分支
        if (queuedModelName === modelInfo.name) {
            queuedModelName = null;
        }

        if (!queuedModelName) {
            if (resetAllBtn) resetAllBtn.disabled = false;
            if (saveBtn) saveBtn.disabled = false;
            hasSelectedModel = true;
            if (modelSelect) {
                modelSelect.value = modelInfo.name;
                updateModelSelectButtonText();
            }
            showTranslatedStatus('live2d.parameterEditor.modelLoadSuccess', '模型加载成功', {}, 2000, 'ok');
        }
    } catch (error) {
        if (preStageSignal && preStageSignal.aborted) {
            return;
        }
        console.error('加载模型失败:', error);
        const stageModel = window.live2dManager && typeof window.live2dManager.getCurrentModel === 'function'
            ? window.live2dManager.getCurrentModel()
            : null;
        if (previousModel && stageModel === previousModel) {
            if (!queuedModelName) {
                restoreModelSelectionAfterFailure();
            }
        } else {
            clearLoadedModelState({ preserveSelect: Boolean(queuedModelName) });
        }
        if (!queuedModelName) {
            showTranslatedStatus(
                'live2d.parameterEditor.modelLoadFailed',
                '加载模型失败: {{error}}',
                { error: error && error.i18nSpec ? error.i18nSpec : error.message },
                0,
                'danger'
            );
        }
    } finally {
        if (activePreStageAbortController === preStageController) {
            activePreStageAbortController = null;
        }
    }
}

// 初始化独立的参数覆盖草稿
function initializeParameterDraft() {
    if (!live2dModel || !live2dModel.internalModel || !live2dModel.internalModel.coreModel) {
        return;
    }

    const coreModel = live2dModel.internalModel.coreModel;
    const manager = window.live2dManager;
    draftParameters = {};
    draftParameterIndexes = {};
    parameterCatalog = manager && typeof manager._buildModelParameterCatalog === 'function'
        ? manager._buildModelParameterCatalog(coreModel)
        : [];
    if (parameterCatalog.length === 0) {
        const paramCount = coreModel.getParameterCount();
        parameterCatalog = Array.from({ length: paramCount }, (_, index) => ({
            index,
            id: '',
            key: `param_${index}`,
            defaultValue: undefined
        }));
    }
    parameterCatalogByIndex = new Map(parameterCatalog.map(entry => [entry.index, entry]));

    const rawEffectiveParameters = manager?.effectiveModelParameters || {};
    const effectiveParameters = manager && typeof manager._normalizeModelParameters === 'function'
        ? manager._normalizeModelParameters(coreModel, rawEffectiveParameters)
        : rawEffectiveParameters;

    for (const parameter of parameterCatalog) {
        draftParameterIndexes[parameter.key] = parameter.index;
        // Untouched model/physics values are not custom overrides.
        if (Object.prototype.hasOwnProperty.call(effectiveParameters, parameter.key)) {
            draftParameters[parameter.key] = effectiveParameters[parameter.key];
        }
    }
}

// 获取参数的范围和默认值
function getParameterRange(coreModel, index) {
    let min = -1;
    let max = 1;
    let defaultVal = undefined;

    try {
        // 优先尝试 getParameterDefaultValueByIndex (Live2DManager 中使用的标准方法)
        // Live2DManager.js 中确认使用了此方法，应该是最可靠的获取默认值方式
        if (typeof coreModel.getParameterDefaultValueByIndex === 'function') {
            defaultVal = coreModel.getParameterDefaultValueByIndex(index);
        }

        // Try Cubism 2 style (Standard SDK)
        if (typeof coreModel.getParamMin === 'function') {
            min = coreModel.getParamMin(index);
            max = coreModel.getParamMax(index);
            if (defaultVal === undefined) defaultVal = coreModel.getParamDefaultValue(index);
        }
        // Try Cubism 4 JS Wrapper style (pixi-live2d-display / Internal Model)
        else if (coreModel.parameters && coreModel.parameters.minimumValues) {
            min = coreModel.parameters.minimumValues[index];
            max = coreModel.parameters.maximumValues ? coreModel.parameters.maximumValues[index] : 1;
            if (defaultVal === undefined && coreModel.parameters.defaultValues) {
                defaultVal = coreModel.parameters.defaultValues[index];
            }
        }
        // Try Cubism 4 Standard Emscripten binding style
        else if (typeof coreModel.getParameterMinimumValues === 'function') {
            // Note: In some bindings these return arrays or pointers, not values by index directly usually
            // But let's check if getParameterMinimumValue exists
            if (typeof coreModel.getParameterMinimumValue === 'function') {
                min = coreModel.getParameterMinimumValue(index);
                max = coreModel.getParameterMaximumValue(index);
                if (defaultVal === undefined) defaultVal = coreModel.getParameterDefaultValue(index);
            }
        }
        // Fallback: check if we can access the arrays directly on the coreModel (some custom bindings)
        else if (coreModel._parameterMinimumValues) {
            min = coreModel._parameterMinimumValues[index];
            max = coreModel._parameterMaximumValues ? coreModel._parameterMaximumValues[index] : 1;
            if (defaultVal === undefined && coreModel._parameterDefaultValues) {
                defaultVal = coreModel._parameterDefaultValues[index];
            }
        }
    } catch (e) {
        console.warn('Error getting parameter range:', e);
    }

    // Validate values. Keep whether the default came from the model separate
    // from the numeric UI fallback so reset-all never treats an invented zero
    // as a declared model default.
    if (typeof min !== 'number' || isNaN(min)) min = -1;
    if (typeof max !== 'number' || isNaN(max)) max = 1;
    const hasDefault = typeof defaultVal === 'number' && Number.isFinite(defaultVal);
    if (!hasDefault) defaultVal = 0;

    return { min, max, default: defaultVal, hasDefault };
}

// 更新参数UI值（不重新渲染列表）
function updateParameterUIValues() {
    if (!live2dModel || !live2dModel.internalModel || !live2dModel.internalModel.coreModel) return;
    
    const coreModel = live2dModel.internalModel.coreModel;
    const sliderInputs = parametersList.querySelectorAll('.parameter-slider');
    const numberInputs = parametersList.querySelectorAll('.parameter-input');
    
    sliderInputs.forEach((slider) => {
        const paramIndex = parseInt(slider.dataset.paramIndex);
        if (!isNaN(paramIndex)) {
            const value = coreModel.getParameterValueByIndex(paramIndex);
            slider.value = value;
            syncParameterItemModified(slider.closest('.parameter-item'), value);
        }
    });
    
    numberInputs.forEach((input) => {
        const paramIndex = parseInt(input.dataset.paramIndex);
        if (!isNaN(paramIndex)) {
            const value = coreModel.getParameterValueByIndex(paramIndex);
            input.value = formatParameterDisplayValue(value);
        }
    });
}

function pickDefaultParameterCategory(sortedGroups, groupedParams, priorityGroups) {
    if (!sortedGroups.length) return { mode: 'all', category: null };
    const priorityIdeal = sortedGroups.find((name) => {
        const count = groupedParams[name]?.length || 0;
        return priorityGroups.includes(name) && count >= 3 && count <= 8;
    });
    if (priorityIdeal) return { mode: 'group', category: priorityIdeal };
    const anyThreePlus = sortedGroups.find((name) => (groupedParams[name]?.length || 0) >= 3);
    return { mode: 'group', category: anyThreePlus || sortedGroups[0] };
}

function hasMatchingGroupId(groupName, idSet) {
    if (!idSet || idSet.size === 0) return false;
    const ids = currentGroupIdsByName.get(groupName);
    if (!ids) return false;
    for (const gid of ids) {
        if (idSet.has(gid)) return true;
    }
    return false;
}

function selectParameterCategory(selection, { fromUser = false, updateGroupIds = fromUser } = {}) {
    if (!parametersList || !selection) return;
    const groups = Array.from(parametersList.querySelectorAll('.parameter-group:not(.parameter-group-empty)'));
    if (!groups.length) return;

    let nextMode = selection.mode === 'all' ? 'all' : 'group';
    let nextCategory = nextMode === 'group' ? String(selection.category ?? '') : null;

    if (nextMode === 'group') {
        const hasMatch = groups.some((g) => g.dataset.groupName === nextCategory);
        if (!hasMatch) {
            const fallbackGroup = groups[0].dataset.groupName;
            if (fallbackGroup !== undefined) {
                nextCategory = fallbackGroup;
            } else {
                nextMode = 'all';
                nextCategory = null;
            }
        }
    }

    const changed = activeCategoryMode !== nextMode || activeParameterCategory !== nextCategory;
    activeCategoryMode = nextMode;
    activeParameterCategory = nextCategory;
    if (nextMode === 'group' && nextCategory && updateGroupIds) {
        selectedGroupIds = new Set(currentGroupIdsByName.get(nextCategory) || []);
    }

    const singleMode = nextMode === 'group';
    parametersList.classList.toggle('is-single-category', singleMode);

    groups.forEach((groupDiv) => {
        const groupName = groupDiv.dataset.groupName || '';
        const groupHeader = groupDiv.querySelector(':scope > .group-header');
        if (singleMode) {
            const visible = groupName === nextCategory;
            groupDiv.hidden = !visible;
            groupDiv.classList.toggle('expanded', visible);
            if (groupHeader) groupHeader.setAttribute('aria-expanded', visible ? 'true' : 'false');
        } else {
            groupDiv.hidden = false;
            const expanded = hasMatchingGroupId(groupName, expandedGroupIds);
            groupDiv.classList.toggle('expanded', expanded);
            if (groupHeader) groupHeader.setAttribute('aria-expanded', expanded ? 'true' : 'false');
        }
    });

    if (parameterCategoryBar) {
        const chips = Array.from(parameterCategoryBar.querySelectorAll('.l2d-category-chip'));
        chips.forEach((chip) => {
            const isAllChip = chip === parameterCategoryAllBtn || chip.dataset.categoryMode === 'all';
            const selected = isAllChip
                ? nextMode === 'all'
                : (nextMode === 'group' && chip.dataset.category === nextCategory);
            chip.setAttribute('aria-selected', selected ? 'true' : 'false');
            chip.setAttribute('tabindex', selected ? '0' : '-1');
            if (selected && fromUser && chip.parentElement === parameterCategoryTabs) {
                const prefersReducedMotion = Boolean(
                    window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches
                );
                chip.scrollIntoView({
                    behavior: prefersReducedMotion ? 'auto' : 'smooth',
                    block: 'nearest',
                    inline: 'nearest'
                });
            }
        });
    }

    if (changed) {
        parametersList.scrollTop = 0;
        if (fromUser && window.NekoUI && typeof window.NekoUI.revealSwap === 'function') {
            const visibleGroups = groups.filter((g) => !g.hidden);
            if (visibleGroups.length) window.NekoUI.revealSwap(visibleGroups);
        }
    }
    requestAnimationFrame(updateCategoryTabsScrollMask);
}

function renderParameterCategoryChips(sortedGroups) {
    if (!parameterCategoryTabs) return;
    parameterCategoryTabs.innerHTML = '';
    sortedGroups.forEach((groupName) => {
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'l2d-category-chip';
        chip.setAttribute('role', 'tab');
        chip.setAttribute('aria-selected', 'false');
        chip.setAttribute('tabindex', '-1');
        chip.dataset.categoryMode = 'group';
        chip.dataset.category = groupName;
        chip.textContent = groupName;
        chip.addEventListener('click', () => {
            selectParameterCategory({ mode: 'group', category: groupName }, { fromUser: true });
        });
        parameterCategoryTabs.appendChild(chip);
    });
    parameterCategoryTabs.scrollLeft = 0;
}

// 显示参数列表（按分组，支持部位芯片栏聚焦与全部展开）
function displayParameters({ preserveSelection = false } = {}) {
    if (!live2dModel || !live2dModel.internalModel || !live2dModel.internalModel.coreModel) {
        return;
    }

    const prevMode = preserveSelection ? activeCategoryMode : null;
    const prevScrollTop = preserveSelection && parametersList ? parametersList.scrollTop : 0;

    const coreModel = live2dModel.internalModel.coreModel;
    const isZh = isChineseUiLocale();
    lastRenderedParamLocale = getCurrentUiLocale();

    // 按分组组织参数（仅在确认模型存在对应参数后再创建分组，避免 0 参数空分组）
    const groupedParams = {};
    const groupIdsByName = new Map();
    const recordGroupId = (name, gid) => {
        if (!groupIdsByName.has(name)) groupIdsByName.set(name, new Set());
        groupIdsByName.get(name).add(gid);
    };

    // 如果有参数信息，使用它；否则从模型读取
    if (parameterInfo && parameterInfo.length > 0) {
        for (const param of parameterInfo) {
            // 只显示重要参数
            if (!isParameterImportant(param.id, param.name)) {
                continue;
            }

            const groupId = param.groupId || 'Other';
            // 参数分组名称翻译映射（中文界面展示中文部位名，非中文界面保留模型原始部位名）
            const groupNameMap = {
                'Face': '面部',
                'Eye': '眼睛',
                'Eyes': '眼睛',
                'Eyeballs': '眼球',
                'Eyebrow': '眉毛',
                'Eyebrows': '眉毛',
                'Mouth': '嘴巴',
                'Arm': '手臂',
                'Arm L A': '左臂 A',
                'Arm R A': '右臂 A',
                'Arm L B': '左臂 B',
                'Arm R B': '右臂 B',
                'Body': '身体',
                'Hair': '头发',
                'Sway': '摆动',
                'Heart': '爱心',
                'Ink': '墨水',
                'Explosion': '烟雾',
                'Overall': '整体',
                'Overall Effect': '整体特效',
                'Other': '其他'
            };
            let groupName = parameterGroups[groupId] ? parameterGroups[groupId].name : groupId;
            if (isZh) {
                if (groupNameMap[groupName]) {
                    groupName = groupNameMap[groupName];
                } else if (groupNameMap[groupId]) {
                    groupName = groupNameMap[groupId];
                }
            } else if (groupName === 'Other' || groupId === 'Other') {
                groupName = translateEditor('live2d.parameterEditor.other', 'Other');
            }

            try {
                const idx = coreModel.getParameterIndex(param.id);
                const parameter = parameterCatalogByIndex.get(idx);
                if (idx >= 0 && parameter) {
                    if (!groupedParams[groupName]) {
                        groupedParams[groupName] = [];
                    }
                    recordGroupId(groupName, groupId);
                    groupedParams[groupName].push({
                        id: parameter.key || param.id,
                        name: getDisplayParameterName(param.name, isZh),
                        index: idx
                    });
                }
            } catch (e) {
                // 参数不存在，跳过
            }
        }
    } else {
        // 如果没有参数信息，从模型读取所有参数
        for (const parameter of parameterCatalog) {
            try {
                const paramId = parameter.key;
                const paramName = parameter.id || parameter.key;

                // 只显示重要参数
                if (!isParameterImportant(paramId, paramName)) {
                    continue;
                }

                const groupName = isZh ? '其他' : translateEditor('live2d.parameterEditor.other', 'Other');
                if (!groupedParams[groupName]) {
                    groupedParams[groupName] = [];
                }
                recordGroupId(groupName, 'Other');
                groupedParams[groupName].push({
                    id: paramId,
                    name: getDisplayParameterName(paramName, isZh),
                    index: parameter.index
                });
            } catch (e) {
                console.warn(`处理参数 ${parameter.index} 失败:`, e);
            }
        }
    }

    currentGroupIdsByName = groupIdsByName;
    parametersList.innerHTML = '';
    activeCategoryMode = null;
    activeParameterCategory = null;

    if (Object.keys(groupedParams).length === 0) {
        parametersList.classList.remove('is-single-category');
        if (parametersListHeaderText) parametersListHeaderText.hidden = false;
        if (parameterCategoryBar) parameterCategoryBar.hidden = true;
        if (parameterCategoryTabs) parameterCategoryTabs.innerHTML = '';
        const emptyMsg = document.createElement('div');
        emptyMsg.className = 'parameters-empty-message';
        const emptyText = translateEditor('live2d.parameterEditor.noParametersFound', '未找到匹配的参数');
        emptyMsg.textContent = emptyText;
        emptyMsg.setAttribute('data-i18n', 'live2d.parameterEditor.noParametersFound');
        parametersList.appendChild(emptyMsg);
        return;
    }

    // 优先展示高频五官部位（眼睛 / 眉毛 / 嘴巴 / 面部 / 眼球），其余分组按名称排序
    const priorityGroups = isZh
        ? ['眼睛', '眉毛', '嘴巴', '面部', '眼球', '头发', '身体']
        : ['Eye', 'Eyes', 'Eyebrow', 'Eyebrows', 'Mouth', 'Face', 'Eyeballs', 'Hair', 'Body'];
    const sortedGroups = Object.keys(groupedParams).sort((a, b) => {
        const ia = priorityGroups.indexOf(a);
        const ib = priorityGroups.indexOf(b);
        if (ia !== -1 && ib !== -1) return ia - ib;
        if (ia !== -1) return -1;
        if (ib !== -1) return 1;
        return a.localeCompare(b);
    });

    if (!preserveSelection) {
        selectedGroupIds = new Set();
        expandedGroupIds = new Set(groupIdsByName.get(sortedGroups[0]) || []);
    }

    sortedGroups.forEach((groupName, groupIndex) => {
        const shouldExpandInitially = groupIndex === 0;
        const groupDiv = document.createElement('div');
        groupDiv.className = shouldExpandInitially ? 'parameter-group expanded' : 'parameter-group';
        groupDiv.dataset.groupName = groupName;
        groupDiv.dataset.groupIds = Array.from(groupIdsByName.get(groupName) || []).join(',');

        const contentId = `l2d-param-group-${groupIndex}`;
        const groupHeader = document.createElement('div');
        groupHeader.className = 'group-header';
        groupHeader.setAttribute('tabindex', '0');
        groupHeader.setAttribute('role', 'button');
        groupHeader.setAttribute('aria-expanded', shouldExpandInitially ? 'true' : 'false');
        groupHeader.setAttribute('aria-controls', contentId);

        const groupHeaderText = document.createElement('span');
        groupHeaderText.className = 'group-header-text';
        groupHeaderText.textContent = groupName;

        const groupRight = document.createElement('div');
        groupRight.className = 'group-header-right';

        const groupCount = document.createElement('span');
        groupCount.className = 'group-header-count';
        groupCount.textContent = String(groupedParams[groupName].length);

        // 展开箭头：登记表 chev-down，展开时整颗转 180°（样式表）
        const groupArrow = window.NekoIcons
            ? window.NekoIcons.create('chev-down', { className: 'group-arrow' })
            : document.createElement('span');
        groupArrow.classList.add('group-arrow');
        groupArrow.setAttribute('aria-hidden', 'true');

        groupRight.appendChild(groupCount);
        groupRight.appendChild(groupArrow);

        groupHeader.appendChild(groupHeaderText);
        groupHeader.appendChild(groupRight);

        const groupContent = document.createElement('div');
        groupContent.id = contentId;
        groupContent.className = 'group-content';

        const groupContentInner = document.createElement('div');
        groupContentInner.className = 'group-content-inner';
        groupContent.appendChild(groupContentInner);

        const toggleGroup = () => {
            const isExpanded = groupDiv.classList.toggle('expanded');
            groupHeader.setAttribute('aria-expanded', isExpanded ? 'true' : 'false');
            if (activeCategoryMode === 'all') {
                const ids = currentGroupIdsByName.get(groupName) || new Set();
                for (const gid of ids) {
                    if (isExpanded) expandedGroupIds.add(gid);
                    else expandedGroupIds.delete(gid);
                }
            }
        };

        groupHeader.addEventListener('click', toggleGroup);

        groupHeader.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                toggleGroup();
            }
        });

        groupDiv.appendChild(groupHeader);
        groupDiv.appendChild(groupContent);

        for (const { id: paramId, name: paramName, index: i } of groupedParams[groupName]) {
            try {
                const currentValue = coreModel.getParameterValueByIndex(i);

                // 获取参数范围
                const range = getParameterRange(coreModel, i);
                let minValue = range.min;
                let maxValue = range.max;

                // 确保当前值在范围内 (或者至少如果当前值超出范围，扩展范围以包含它)
                if (currentValue < minValue) minValue = currentValue;
                if (currentValue > maxValue) maxValue = currentValue;

                // 防止 min >= max 导致滑块无法拖动（例如某些参数范围为 [0, 0]）
                if (minValue >= maxValue) {
                    const epsilon = 0.1;
                    maxValue = minValue + epsilon;
                }

                const paramItem = document.createElement('div');
                paramItem.className = 'parameter-item';
                paramItem.dataset.paramId = paramId;
                paramItem.dataset.defaultValue = range.hasDefault ? String(range.default) : '';

                const header = document.createElement('div');
                header.className = 'parameter-header';

                const nameSpan = document.createElement('span');
                nameSpan.className = 'parameter-name';
                // paramName 已经是中文名称了
                nameSpan.textContent = paramName;
                if (window.NekoUI && typeof window.NekoUI.attachMarquee === 'function') {
                    window.NekoUI.attachMarquee(nameSpan, paramItem);
                }

                // 无框行内数字读数 + 极简圆形单参复位图标，与 15px 参数名同行右对齐
                const controlsBottom = document.createElement('div');
                controlsBottom.className = 'parameter-controls-bottom';

                const input = document.createElement('input');
                input.type = 'number';
                input.className = 'parameter-input';
                input.min = minValue;
                input.max = maxValue;
                input.step = '0.01';
                input.value = formatParameterDisplayValue(currentValue);
                input.dataset.paramIndex = i;
                input.setAttribute('aria-label', paramName);

                const resetBtn = document.createElement('button');
                resetBtn.type = 'button';
                resetBtn.className = 'btn-reset nk-btn nk-btn--ghost nk-btn--sm';
                const resetTextContent = translateEditor('live2d.parameterEditor.reset', '重置');
                resetBtn.title = resetTextContent;
                resetBtn.setAttribute('aria-label', resetTextContent);
                resetBtn.setAttribute('data-i18n-title', 'live2d.parameterEditor.reset');
                resetBtn.setAttribute('data-i18n-aria', 'live2d.parameterEditor.reset');
                // 单个参数复位：登记表 undo
                const resetIcon = window.NekoIcons
                    ? window.NekoIcons.create('undo', { className: 'l2d-reset-icon' })
                    : document.createElement('span');
                resetIcon.classList.add('l2d-reset-icon');
                resetIcon.setAttribute('aria-hidden', 'true');
                resetBtn.appendChild(resetIcon);

                controlsBottom.appendChild(input);
                controlsBottom.appendChild(resetBtn);

                header.appendChild(nameSpan);
                header.appendChild(controlsBottom);

                const controls = document.createElement('div');
                controls.className = 'parameter-controls';

                const sliderWrapper = document.createElement('div');
                sliderWrapper.className = 'parameter-slider-wrapper';

                const slider = document.createElement('input');
                slider.type = 'range';
                slider.className = 'parameter-slider nk-slider';
                slider.min = minValue;
                slider.max = maxValue;
                slider.step = '0.01';
                slider.value = currentValue;
                slider.dataset.paramIndex = i;
                slider.setAttribute('aria-label', paramName);
                if (window.NekoUI && typeof window.NekoUI.enhanceSlider === 'function') {
                    window.NekoUI.enhanceSlider(slider);
                }

                sliderWrapper.appendChild(slider);

                const updateParameter = (value, source) => {
                    const numValue = parseFloat(value);
                    if (isNaN(numValue)) return;

                    const clampedValue = Math.max(minValue, Math.min(maxValue, numValue));
                    try {
                        coreModel.setParameterValueByIndex(i, clampedValue);
                        // 避免在拖拽滑块期间重设slider.value导致拖拽中断
                        if (source !== 'slider') {
                            slider.value = clampedValue;
                        }
                        if (source !== 'input') {
                            input.value = formatParameterDisplayValue(clampedValue);
                        }
                        draftParameters[paramId] = clampedValue;
                        syncParameterItemModified(paramItem, clampedValue);
                    } catch (e) {
                        console.warn(`更新参数 ${paramId} 失败:`, e);
                    }
                };

                // 阻止slider上的pointer/touch事件冒泡到Live2D画布，防止触发模型拖拽
                slider.addEventListener('pointerdown', (e) => {
                    e.stopPropagation();
                });
                slider.addEventListener('touchstart', (e) => {
                    e.stopPropagation();
                }, { passive: false });

                slider.addEventListener('input', (e) => {
                    updateParameter(e.target.value, 'slider');
                });

                input.addEventListener('input', (e) => {
                    updateParameter(e.target.value, 'input');
                });

                input.addEventListener('blur', () => {
                    const num = parseFloat(input.value);
                    if (Number.isFinite(num)) {
                        const clamped = Math.max(minValue, Math.min(maxValue, num));
                        input.value = formatParameterDisplayValue(clamped);
                    } else {
                        try {
                            input.value = formatParameterDisplayValue(coreModel.getParameterValueByIndex(i));
                        } catch (_) {}
                    }
                });

                resetBtn.addEventListener('click', () => {
                    resetParameterOverrides([parameterCatalogByIndex.get(i) || { index: i, key: paramId }]);
                    updateParameterUIValues();
                });

                controls.appendChild(sliderWrapper);

                paramItem.appendChild(header);
                paramItem.appendChild(controls);
                syncParameterItemModified(paramItem, currentValue);

                groupContentInner.appendChild(paramItem);
            } catch (e) {
                console.warn(`显示参数 ${paramId} 失败:`, e);
            }
        }

        parametersList.appendChild(groupDiv);
    });

    if (parametersListHeaderText) parametersListHeaderText.hidden = true;
    if (parameterCategoryBar) parameterCategoryBar.hidden = false;
    renderParameterCategoryChips(sortedGroups);

    let initialSelection = null;
    let shouldSyncGroupIds = true;
    if (preserveSelection && prevMode === 'all') {
        initialSelection = { mode: 'all', category: null };
        shouldSyncGroupIds = false;
    } else if (preserveSelection && prevMode === 'group' && selectedGroupIds.size > 0) {
        const matchedName = sortedGroups.find((name) => hasMatchingGroupId(name, selectedGroupIds));
        if (matchedName) {
            initialSelection = { mode: 'group', category: matchedName };
            // 保留用户原本选中的稳定 CDI groupId，不被翻译合并后的分组集合覆盖
            shouldSyncGroupIds = false;
        }
    }
    const targetCategory = initialSelection || pickDefaultParameterCategory(sortedGroups, groupedParams, priorityGroups);
    selectParameterCategory(targetCategory, { fromUser: false, updateGroupIds: shouldSyncGroupIds });
    if (preserveSelection && parametersList) {
        parametersList.scrollTop = prevScrollTop;
    }

    // 刷新新生成的元素的翻译
    updatePageTranslations();
}


// 兜底模型选择按钮点击事件（仅当 NekoUI.createSelect 未接管时生效）
if (modelSelectBtn && !modelSelectControl) {
    modelSelectBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        if (modelDropdown) {
            setFallbackModelDropdownOpen(modelDropdown.hidden);
        }
    });
}

// 点击外部、按 Escape 或窗口缩放时关闭兜底下拉菜单
document.addEventListener('click', (e) => {
    if (!modelSelectControl && modelDropdown && modelSelectBtn &&
        !modelDropdown.contains(e.target) &&
        !modelSelectBtn.contains(e.target)) {
        setFallbackModelDropdownOpen(false);
    }
});

document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !modelSelectControl && modelDropdown && !modelDropdown.hidden) {
        setFallbackModelDropdownOpen(false);
        if (modelSelectBtn) modelSelectBtn.focus();
    }
});

window.addEventListener('resize', () => {
    if (!modelSelectControl && modelDropdown && !modelDropdown.hidden) {
        setFallbackModelDropdownOpen(false);
    }
});

// 事件监听
if (modelSelect) {
    modelSelect.addEventListener('change', (e) => {
        if (!e.target.value) return;
        hasSelectedModel = true;
        updateModelSelectButtonText();
        loadModel(e.target.value);
    });
}

function resetParameterOverrides(parameters) {
    const coreModel = live2dModel?.internalModel?.coreModel;
    if (!coreModel) return;
    const manager = window.live2dManager;
    for (const parameter of parameters) {
        try {
            let resetValue = parameter.defaultValue;
            if (!Number.isFinite(resetValue) && typeof manager?._getCoreParameterDefaultValue === 'function') {
                resetValue = manager._getCoreParameterDefaultValue(coreModel, parameter.index);
            }
            if (!Number.isFinite(resetValue)) {
                const range = getParameterRange(coreModel, parameter.index);
                if (range.hasDefault === true) resetValue = range.default;
            }
            // If a wrapper cannot expose the model default, release the override
            // without inventing a zero or calling the loaded appearance a default.
            if (Number.isFinite(resetValue)) {
                coreModel.setParameterValueByIndex(parameter.index, resetValue);
            }
        } catch (e) {
            console.warn(`重置参数索引 ${parameter.index} 失败:`, e);
        }
        delete draftParameters[parameter.key];
        draftParameterIndexes[parameter.key] = parameter.index;
    }
}

if (resetAllBtn) {
    resetAllBtn.addEventListener('click', () => {
        if (isLoadingModel) return;
        if (!live2dModel || !live2dModel.internalModel || !live2dModel.internalModel.coreModel) return;

        const coreModel = live2dModel.internalModel.coreModel;
        const manager = window.live2dManager;
        const catalog = parameterCatalog.length > 0
            ? parameterCatalog
            : (manager && typeof manager._buildModelParameterCatalog === 'function'
                ? manager._buildModelParameterCatalog(coreModel)
                : []);

        // 全量重建草稿，避免保留任何历史别名或本次会话中的旧键。
        draftParameters = {};
        draftParameterIndexes = {};

        // Restore the preview and leave an empty override snapshot for Save.
        resetParameterOverrides(catalog);

        // 更新UI中的滑块和输入框值，不重新渲染整个列表
        updateParameterUIValues();
        showStatus(
            translateEditor('live2d.parameterEditor.resetAllParameters', '已重置所有参数'),
            2000,
            'idle',
            { key: 'live2d.parameterEditor.resetAllParameters', fallback: '已重置所有参数' }
        );
    });
}

function buildParametersFromDraft(parameters, parameterIndexes, manager, coreModel) {
    const normalizedParameters = manager
        && coreModel
        && typeof manager._normalizeModelParameters === 'function'
        ? manager._normalizeModelParameters(coreModel, parameters)
        : parameters;
    const paramsToSave = {};
    for (const [paramId, value] of Object.entries(normalizedParameters || {})) {
        let index = parameterIndexes && parameterIndexes[paramId];
        if (manager && coreModel && typeof manager._resolveModelParameterKey === 'function') {
            index = manager._resolveModelParameterKey(coreModel, paramId)?.idx ?? index;
        }
        let isEyeBlinkParam = false;
        try {
            isEyeBlinkParam = manager && typeof manager._isEyeBlinkParamId === 'function'
                && (manager._isEyeBlinkParamId(paramId) || manager._isEyeBlinkParamId(`param_${index}`));
        } catch (_) {}
        if (!isEyeBlinkParam && typeof value === 'number' && Number.isFinite(value)) {
            paramsToSave[paramId] = value;
        }
    }
    return paramsToSave;
}

async function persistParameterDraft(modelInfo, model, parameters, dependencies = {}) {
    const fetchImpl = dependencies.fetchImpl
        || ((url, options) => window.localMutationFetch(url, { ...options, signal: AbortSignal.timeout(10000) }));
    const manager = dependencies.manager || window.live2dManager;
    const position = { x: model.x, y: model.y };
    const scale = { x: model.scale.x, y: model.scale.y };
    // 布局顺序以本次采集为准，晚于它的主页拖动不能被盖掉。
    const layoutWrite = manager?._beginLive2DLayoutWrite?.(modelInfo.path);

    // 真正生效的是偏好，模型目录里的镜像可以失败。两份互不依赖，同时发，谁也不等谁
    const savePreference = async () => manager.saveUserPreferences(
        modelInfo.path,
        position,
        scale,
        parameters,
        undefined,
        undefined,
        'replace',
        { layoutWrite }
    );
    const saveMirror = async () => {
        const response = await fetchImpl(`/api/live2d/save_model_parameters/${encodeURIComponent(modelInfo.name)}`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify({ parameters })
        });
        const result = await response.json();
        if (response.ok === false || result.success !== true) throw new Error(result.error || `HTTP ${response.status}`);
    };
    const [preference, mirror] = await Promise.allSettled([savePreference(), saveMirror()]);

    return {
        fileSuccess: mirror.status === 'fulfilled',
        fileError: mirror.reason?.message ?? null,
        prefSuccess: preference.status === 'fulfilled' && preference.value,
        prefError: preference.reason?.message ?? null
    };
}

if (saveBtn) {
    saveBtn.addEventListener('click', async () => {
        if (isLoadingModel) return;
        const targetModelInfo = currentModelInfo ? { ...currentModelInfo } : null;
        const targetModel = live2dModel;
        if (!targetModelInfo || !targetModel) return;

        const saveStatusRevision = showTranslatedStatus('live2d.parameterEditor.savingParameters', '正在保存参数...');

        try {
            const manager = window.live2dManager;
            const coreModel = targetModel.internalModel?.coreModel;
            const paramsToSave = buildParametersFromDraft(
                draftParameters,
                draftParameterIndexes,
                manager,
                coreModel
            );
            const { fileSuccess, fileError, prefSuccess, prefError } = await persistParameterDraft(
                targetModelInfo,
                targetModel,
                paramsToSave,
                { manager }
            );

            if (prefSuccess) {
                markModelManagerNeedsSaveAfterParameterEdit(targetModelInfo);
                sendMessageToMainPage('reload_model_parameters', {
                    lanlan_name: getParameterEditorCharacterName(),
                    model_name: targetModelInfo.name,
                    model_path: targetModelInfo.path
                });

                if (statusRevision === saveStatusRevision) {
                    if (fileSuccess) {
                        showTranslatedStatus('live2d.parameterEditor.parametersSaved', '参数保存成功！', {}, 2000, 'ok');
                    } else {
                        showTranslatedStatus(
                            'live2d.parameterEditor.modelDirectoryMirrorSaveWarning',
                            '参数已保存；模型目录兼容镜像写入失败',
                            {},
                            0,
                            'warn'
                        );
                    }
                }
                if (!fileSuccess) {
                    console.warn('模型目录 parameters.json 兼容镜像保存失败:', fileError);
                }
            } else {
                if (statusRevision === saveStatusRevision) {
                    showTranslatedStatus(
                        'live2d.parameterEditor.parametersSaveFailed',
                        '参数保存失败: {{error}}',
                        {
                            error: {
                                key: 'live2d.parameterEditor.userPreferencesSaveFailed',
                                fallback: '用户偏好设置保存失败'
                            }
                        },
                        0,
                        'danger'
                    );
                }
                console.error('权威用户偏好保存失败:', { fileSuccess, fileError, prefError });
            }
        } catch (error) {
            if (statusRevision === saveStatusRevision) {
                showTranslatedStatus(
                    'live2d.parameterEditor.parametersSaveFailed',
                    '参数保存失败: {{error}}',
                    { error: error && error.i18nSpec ? error.i18nSpec : (error?.message || String(error)) },
                    0,
                    'danger'
                );
            }
            console.error('参数保存失败:', error);
        }
    });
}

// 初始化
if (modelSelect) {
    loadModelList();
}
