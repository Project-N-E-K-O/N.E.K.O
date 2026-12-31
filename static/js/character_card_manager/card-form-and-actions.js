// Part responsibility: detail-form construction, language/voice selectors, save, switch, and delete actions.

const CHARACTER_LANGUAGE_OPTIONS = Object.freeze([
    { code: 'zh-CN', label: '简体中文' },
    { code: 'zh-TW', label: '繁體中文' },
    { code: 'en', label: 'English' },
    { code: 'ja', label: '日本語' },
    { code: 'ko', label: '한국어' },
    { code: 'ru', label: 'Русский' },
    { code: 'es', label: 'Español' },
    { code: 'pt', label: 'Português' }
]);
const CHARACTER_LANGUAGE_HYDRATION_TIMEOUT_MS = 2500;

function _characterLanguageT(key, fallback) {
    if (typeof window.t !== 'function') return fallback;
    const translated = window.t(key);
    return translated && translated !== key ? translated : fallback;
}

function _cacheCharacterLanguagePreference(name, language, source) {
    if (typeof window.setConversationLanguagePreference === 'function') {
        window.setConversationLanguagePreference(language, name, {
            source: source || 'character-card-manager'
        });
    }
}

let _characterLanguageCsrfToken = '';

async function _characterLanguageMutationHeaders(forceRefresh) {
    try {
        const security = window.nekoLocalMutationSecurity;
        if (security && typeof security.getMutationHeaders === 'function') {
            if (forceRefresh) {
                if (typeof security.refreshToken !== 'function') throw new Error('no refresh');
                await security.refreshToken();
            }
            const headers = await security.getMutationHeaders();
            if (headers && typeof headers === 'object') return headers;
        }
    } catch (_) { /* use the standalone-page token */ }
    if (forceRefresh) _characterLanguageCsrfToken = '';
    if (_characterLanguageCsrfToken) {
        return { 'X-CSRF-Token': _characterLanguageCsrfToken };
    }
    try {
        const response = await fetch('/api/config/page_config', { cache: 'no-store' });
        const config = response.ok ? await response.json() : null;
        const token = config && config.autostart_csrf_token;
        if (typeof token === 'string' && token) {
            _characterLanguageCsrfToken = token;
            return { 'X-CSRF-Token': token };
        }
    } catch (_) { /* the guarded PUT will surface the failure */ }
    return {};
}

async function _characterLanguageMutationFetch(url, options) {
    async function send(forceRefresh) {
        const headers = await _characterLanguageMutationHeaders(forceRefresh);
        return fetch(url, Object.assign({}, options, {
            headers: Object.assign({}, options.headers || {}, headers)
        }));
    }
    const response = await send(false);
    if (response.status !== 403 || typeof response.clone !== 'function') return response;
    try {
        const payload = await response.clone().json();
        if (!payload || payload.error_code !== 'csrf_validation_failed') return response;
    } catch (_) {
        return response;
    }
    return send(true);
}

function _nextCharacterLanguageHydrationId(select) {
    const hydrationId = String((Number(select.dataset.languageHydrationId) || 0) + 1);
    select.dataset.languageHydrationId = hydrationId;
    return hydrationId;
}

function _isCharacterLanguageHydrationCurrent(select, hydrationId) {
    return select.dataset.languageHydrationId === hydrationId;
}

// A name may be reused while the detail panel is open. Keep the card's
// original identity even when a later lookup resolves to a replacement.
function _rememberCharacterLanguageUid(select, uid) {
    if (typeof uid !== 'string' || !/^[0-9a-f]{32}$/.test(uid)) return;
    if (select.dataset.characterUid && select.dataset.characterUid !== uid) {
        select.dataset.languageTargetChanged = 'true';
        return;
    }
    select.dataset.characterUid = uid;
}

function _setCharacterLanguageDurableEvidence(select, language) {
    const normalizedLanguage = String(language || '').trim();
    if (select.dataset.cleanupRetryLanguage !== normalizedLanguage) {
        delete select.dataset.cleanupRetryLanguage;
    }
    if (
        normalizedLanguage
        && !CHARACTER_LANGUAGE_OPTIONS.some(option => option.code === normalizedLanguage)
    ) {
        // An invalid non-empty server value does not prove that the character
        // has no durable preference. Keep the state unknown instead of making
        // the displayed fallback eligible for an overwrite.
        delete select.dataset.durableLanguagePreference;
        return;
    }
    select.dataset.durableLanguagePreference = normalizedLanguage;
}

function _canPersistDisplayedCharacterLanguage(select, language) {
    const durable = select.dataset.durableLanguagePreference;
    return select.value === language
        && (durable === '' || (durable === language && select.dataset.cleanupRetryLanguage === language))
        && CHARACTER_LANGUAGE_OPTIONS.some(option => option.code === language);
}

function _applyCharacterLanguagePreferenceEvent(select, selectUi, language) {
    if (select.dataset.languageTargetChanged) return;
    _nextCharacterLanguageHydrationId(select);
    select.value = language;
    select.dataset.previousValue = language;
    _setCharacterLanguageDurableEvidence(select, language);
    select.dataset.i18nTitle = 'character.languagePreferenceDescription';
    select.title = _characterLanguageT(
        'character.languagePreferenceDescription',
        '选择内部模板使用的语言，用于引导回复而非强制限定语言'
    );
    if (selectUi) {
        selectUi.setDisabled(false);
        selectUi.refresh();
    } else {
        select.disabled = false;
    }
}

async function _hydrateCharacterLanguagePreference(name, select, selectUi) {
    const hydrationId = _nextCharacterLanguageHydrationId(select);
    const explicitAtStart = typeof window.getExplicitConversationLanguagePreference === 'function'
        ? window.getExplicitConversationLanguagePreference(name)
        : '';
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const timeoutId = controller
        ? setTimeout(() => controller.abort(), CHARACTER_LANGUAGE_HYDRATION_TIMEOUT_MS)
        : null;
    try {
        const response = await fetch(
            '/api/characters/character/' + encodeURIComponent(name) + '/language-preference',
            {
                cache: 'no-store',
                signal: controller ? controller.signal : undefined
            }
        );
        const payload = await response.json().catch(() => ({}));
        if (!response.ok || payload.success !== true) {
            throw new Error(payload.error || ('HTTP ' + response.status));
        }
        if (!_isCharacterLanguageHydrationCurrent(select, hydrationId)) return;
        _rememberCharacterLanguageUid(select, payload.character_uid);
        const explicitNow = typeof window.getExplicitConversationLanguagePreference === 'function'
            ? window.getExplicitConversationLanguagePreference(name)
            : '';
        if (
            !select.dataset.languageTargetChanged
            && explicitNow !== explicitAtStart
            && CHARACTER_LANGUAGE_OPTIONS.some(option => option.code === explicitNow)
        ) {
            // A sibling window persisted a newer value while this GET was in
            // flight. localStorage is already synchronously visible here even
            // if its storage event has not run, so the older response must not
            // clear or overwrite and re-propagate that preference.
            _applyCharacterLanguagePreferenceEvent(select, selectUi, explicitNow);
            return;
        }
        const language = payload.language || payload.effective_language;
        _setCharacterLanguageDurableEvidence(select, payload.language);
        if (payload.recovery_backup_cleanup_pending === true && payload.language) {
            select.dataset.cleanupRetryLanguage = payload.language;
        } else {
            delete select.dataset.cleanupRetryLanguage;
        }
        if (!payload.language && typeof window.clearConversationLanguagePreference === 'function') {
            // A successful empty response is authoritative even if a malformed
            // effective fallback cannot be shown by the control.
            window.clearConversationLanguagePreference(name);
        }
        if (CHARACTER_LANGUAGE_OPTIONS.some(option => option.code === language)) {
            select.value = language;
            // Only a durable per-character value belongs in the explicit local
            // cache. effective_language is a live UI/global fallback.
            if (payload.language) {
                _cacheCharacterLanguagePreference(name, language, 'server-hydration');
            }
        }
        select.dataset.previousValue = select.value;
    } catch (error) {
        if (!_isCharacterLanguageHydrationCurrent(select, hydrationId)) return;
        console.warn('[ConversationLanguage] load failed:', error);
        delete select.dataset.i18nTitle;
        select.title = _characterLanguageT(
            'character.languagePreferenceLoadFailed',
            '语言偏好加载失败'
        );
    } finally {
        if (timeoutId !== null) clearTimeout(timeoutId);
        if (_isCharacterLanguageHydrationCurrent(select, hydrationId)) {
            // A failed GET may still use the card's original UID. A confirmed
            // replacement needs a newly opened panel before it can be edited.
            const disabled = !!select.dataset.languageTargetChanged;
            if (selectUi) {
                selectUi.setDisabled(disabled);
                selectUi.refresh();
            } else select.disabled = disabled;
        }
    }
}

function _distrustCachedLanguageBeforeRehydration(name) {
    // The cached value is about to be superseded or is already unverified, and
    // the authoritative re-read may itself fail (same outage). Leaving the old
    // localStorage entry trusted lets a later websocket read it via
    // getExplicitConversationLanguagePreference and persist it back, undoing the
    // write we deliberately refused to cache. Successful hydration re-publishes
    // the value and clears this marker.
    try {
        if (typeof window.markConversationLanguagePreferenceUntrusted === 'function') {
            window.markConversationLanguagePreferenceUntrusted(name);
        }
    } catch (_) { /* hydration still runs */ }
}

async function _saveCharacterLanguagePreference(name, select, selectUi) {
    if (select.dataset.languageTargetChanged) return;
    const previous = select.dataset.previousValue || select.value;
    const language = select.value;
    const retryCleanup = select.dataset.cleanupRetryLanguage === language
        && select.dataset.durableLanguagePreference === language;
    const body = { language };
    if (select.dataset.characterUid) body.character_uid = select.dataset.characterUid;
    if (retryCleanup) body.retry_cleanup_only = true;
    const saveId = String((Number(select.dataset.languageSaveId) || 0) + 1);
    let rolledBack = false;
    select.dataset.languageSaveId = saveId;
    if (selectUi) selectUi.setDisabled(true);
    else select.disabled = true;
    try {
        const response = await _characterLanguageMutationFetch(
            '/api/characters/character/' + encodeURIComponent(name) + '/language-preference',
            {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body)
            }
        );
        const payload = await response.json().catch(() => ({}));
        // A cross-window event or a newer local request may have superseded this
        // response while it was in flight. Never roll back or cache stale data.
        if (select.dataset.languageSaveId !== saveId || select.value !== language) return;
        if (
            retryCleanup && response.status === 409
            && payload.error_code === 'recovery_backup_cleanup_unavailable'
        ) {
            delete select.dataset.cleanupRetryLanguage;
            const warning = _characterLanguageT(
                'memory.recoveryBackupCleanupUnavailable',
                '未找到可重试的清理记录，无法确认恢复副本是否已全部清理。'
            );
            if (typeof showAlert === 'function') await showAlert(warning);
            else showMessage(warning, 'warning');
            return;
        }
        const partialSave = response.ok && payload.partial_success === true;
        const durableSave = response.ok && (payload.success === true || partialSave);
        if (durableSave && payload.character_uid) {
            _rememberCharacterLanguageUid(select, payload.character_uid);
        }
        // Only this endpoint's causal-order conflict means "re-read the state".
        // Both servers also answer 409 for storage-limited startup and for the
        // cloudsave maintenance fence; those persisted nothing, so they must
        // fall through to the failure path below (roll back + report) instead
        // of leaving an unsaved selection on screen.
        if (
            select.dataset.languageTargetChanged
            || (response.status === 409 && payload.error_code === 'language_preference_superseded')
        ) {
            // Designed race, not a failure: another window persisted a newer
            // preference. Rolling back to this window's previous value would
            // display a locale that is already stale, so re-read durable state.
            showMessage(
                _characterLanguageT(
                    'character.languagePreferenceSuperseded',
                    '已有更新的语言偏好生效，已为你刷新'
                ),
                'warning'
            );
            _distrustCachedLanguageBeforeRehydration(name);
            await _hydrateCharacterLanguagePreference(name, select, selectUi);
            return;
        }
        const cleanupFailed = durableSave && payload.recovery_backup_cleanup_failed === true;
        if (cleanupFailed && payload.recovery_backup_cleanup_pending === true) {
            select.dataset.cleanupRetryLanguage = language;
        } else if (durableSave) {
            delete select.dataset.cleanupRetryLanguage;
        }
        const warnings = [];
        if (durableSave && payload.freshness_unverified === true) {
            // The write landed, but the server could not confirm it is still the
            // durable value. Publishing it to the cross-window cache could pin a
            // stale preference that a later session would re-persist, so re-read
            // instead of caching this response.
            warnings.push(_characterLanguageT(
                'character.languagePreferenceUnverified',
                '语言偏好已保存，但暂时无法确认是否为最新'
            ));
            _distrustCachedLanguageBeforeRehydration(name);
            await _hydrateCharacterLanguagePreference(name, select, selectUi);
        } else if (durableSave && payload.language === language) {
            select.dataset.previousValue = language;
            select.dataset.durableLanguagePreference = language;
            _cacheCharacterLanguagePreference(name, language, 'character-card-manager');
        }
        if (cleanupFailed) {
            warnings.push(payload.recent_history_cleared === true
                ? _characterLanguageT('memory.recoveryBackupCleanupFailed', '对话已清空，但恢复副本未能全部清理。')
                : _characterLanguageT('memory.recoveryBackupCleanupIncomplete', '恢复副本未能全部清理。'));
        }
        if (partialSave && (payload.session_sync_failed === true || !warnings.length)) {
            warnings.push(_characterLanguageT(
                'character.languagePreferencePartiallySaved',
                '语言偏好已保存，但当前会话同步未完全完成'
            ));
        }
        if (warnings.length) {
            const message = warnings.join('\n');
            if (cleanupFailed && typeof showAlert === 'function') await showAlert(message);
            else showMessage(message, 'warning');
            return;
        }
        if (!response.ok || payload.success !== true) {
            select.value = previous;
            rolledBack = true;
            if (selectUi) selectUi.refresh();
            throw new Error(payload.error || ('HTTP ' + response.status));
        }
        showMessage(
            _characterLanguageT('character.languagePreferenceSaved', '语言偏好已更新'),
            'success'
        );
    } catch (error) {
        if (
            select.dataset.languageSaveId !== saveId
            || (!rolledBack && select.value !== language)
        ) return;
        if (!rolledBack) {
            select.value = previous;
            rolledBack = true;
            if (selectUi) selectUi.refresh();
        }
        console.error('[ConversationLanguage] save failed:', error);
        if (typeof showAlert === 'function') {
            await showAlert(
                _characterLanguageT('character.languagePreferenceSaveFailed', '语言偏好保存失败')
                + (error && error.message ? ': ' + error.message : '')
            );
        }
    } finally {
        if (select.dataset.languageSaveId === saveId && !select.dataset.languageTargetChanged) {
            if (selectUi) selectUi.setDisabled(false);
            else select.disabled = false;
        }
    }
}

const _PANEL_SHORT_EMPTY_FIELD_KEYS = new Set([
    '昵称', '性别', '年龄', '生日', '身高', '星座', '种族', '血型',
    'nickname', 'gender', 'age', 'birthday', 'height', 'zodiac', 'race', 'blood_type',
]);

const _PANEL_LONG_TEXT_FIELD_KEYS = new Set([
    '性格', '核心特质', '行为特点', '描述', '设定', '背景', '经历', '介绍', '外貌', '爱好', '口癖',
    'system_prompt', 'personality', 'description', 'background', 'bio', 'appearance',
]);

// 性别栏：字段名是哪种语言，就写那种语言出厂卡上的词，依次是 [女, 男]。
// 她的提示词只认这几个词；一张卡有几个性别栏时，排在前面的说了算。词和顺序要和后端 config/character_defaults.py 一致（tests/unit/test_prompt_gender_wiring.py 会比对）。
const _CARD_GENDER_WORDS = {
    '性别': ['女', '男'],
    '性別': ['女', '男'],
    'Gender': ['Female', 'Male'],
    '성별': ['여성', '남성'],
    'Пол': ['Женский', 'Мужской'],
    'Género': ['Femenino', 'Masculino'],
    'Gênero': ['Feminino', 'Masculino'],
};
// 日文界面的字段名和繁体中文写法相同，词不同
const _CARD_GENDER_WORDS_JA = ['女性', '男性'];

function _cardGenderWords(fieldName) {
    const name = String(fieldName || '').trim().toLowerCase();
    const key = Object.keys(_CARD_GENDER_WORDS).find(item => item.toLowerCase() === name);
    if (!key) return null;
    const locale = String(window.i18n && window.i18n.language || '');
    return key === '性別' && locale.startsWith('ja') ? _CARD_GENDER_WORDS_JA : _CARD_GENDER_WORDS[key];
}

/** 一个性别栏的值认成 'female' / 'male'，不是出厂的词就是空 */
function _cardGenderKind(value) {
    const text = String(value ?? '').trim().toLowerCase();
    const pairs = [...Object.values(_CARD_GENDER_WORDS), _CARD_GENDER_WORDS_JA];
    if (pairs.some(([female]) => female.toLowerCase() === text)) return 'female';
    if (pairs.some(([, male]) => male.toLowerCase() === text)) return 'male';
    return '';
}

/** 几个性别栏里算数的那个值，和后端 get_character_gender 同一个挑法：先按字段名原样找，再不分大小写找 */
function _pickCardGender(fields) {
    const filled = fields.filter(field => field.value.trim());
    const keys = Object.keys(_CARD_GENDER_WORDS);
    const find = same => keys.map(key => filled.find(field => same(field.name, key))).find(Boolean);
    const field = find((name, key) => name === key)
        || find((name, key) => name.toLowerCase() === key.toLowerCase());
    return field ? field.value : '';
}

/** 性别栏旁边的「女 / 男」。点了就写进这一栏；手写别的也行，那样两个都不亮 */
function _panelAttachGenderChoice(textareaEl) {
    if (!_cardGenderWords(textareaEl.name)) return;
    const group = document.createElement('div');
    group.className = 'nk-seg setting-field-gender';
    group.setAttribute('role', 'group');
    const buttons = ['female', 'male'].map((kind, index) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.gender = kind;
        const labelKey = 'characterProfile.values.' + kind;
        button.dataset.i18n = labelKey;
        button.textContent = (window.t && typeof window.t === 'function')
            ? window.t(labelKey)
            : ['女', '男'][index];
        button.addEventListener('click', () => {
            if (_cardGenderKind(textareaEl.value) === kind) return;
            textareaEl.value = _cardGenderWords(textareaEl.name)[index];
            textareaEl.dispatchEvent(new Event('input', { bubbles: true }));
            textareaEl.dispatchEvent(new Event('change', { bubbles: true }));
            // 已有的卡靠失焦自动保存，点按钮不经过输入框，补一次
            textareaEl.dispatchEvent(new FocusEvent('blur'));
        });
        group.appendChild(button);
        return button;
    });
    const sync = () => {
        const kind = _cardGenderKind(textareaEl.value);
        buttons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.gender === kind)));
    };
    textareaEl.addEventListener('input', sync);
    sync();
    textareaEl.after(group);
}

function _isShortSingleLineFieldRow(row) {
    if (!row || !row.classList || !row.classList.contains('setting-field-row')) return false;
    const ta = typeof row.querySelector === 'function' ? row.querySelector('textarea') : null;
    if (!ta) return false;
    // 性别栏还要放两个按钮：都只有一个字（中文的女、男）时半行放得下，不然独占一行
    const genderChoice = row.querySelector('.setting-field-gender');
    if (genderChoice) {
        const words = [ta.value, ...Array.from(genderChoice.children, button => button.textContent)];
        return words.every(word => word.trim().length <= 1);
    }
    const rawKey = String(ta.name || '').trim();
    const lowerKey = rawKey.toLowerCase();
    if (_PANEL_LONG_TEXT_FIELD_KEYS.has(rawKey) || _PANEL_LONG_TEXT_FIELD_KEYS.has(lowerKey)) {
        return false;
    }
    const val = String(ta.value || '');
    if (val.includes('\n') || val.includes('\r')) return false;
    const trimmed = val.trim();
    if (!trimmed) {
        return _PANEL_SHORT_EMPTY_FIELD_KEYS.has(rawKey) || _PANEL_SHORT_EMPTY_FIELD_KEYS.has(lowerKey);
    }
    return trimmed.length <= 14;
}

function _syncProfileFieldsGridLayout(listEl) {
    if (!listEl || !listEl.children) return;
    const rows = Array.from(listEl.children);
    rows.forEach((row) => {
        if (!row || !row.classList) return;
        row.classList.remove('is-paired-half', 'is-paired-left', 'is-paired-right', 'is-last-visual-row');
    });
    const visibleFieldRows = rows.filter(
        (row) => row && row.classList && row.classList.contains('setting-field-row')
    );
    let idx = 0;
    while (idx < visibleFieldRows.length) {
        const currentRow = visibleFieldRows[idx];
        const nextRow = visibleFieldRows[idx + 1];
        if (_isShortSingleLineFieldRow(currentRow) && nextRow && _isShortSingleLineFieldRow(nextRow)) {
            currentRow.classList.add('is-paired-half', 'is-paired-left');
            nextRow.classList.add('is-paired-half', 'is-paired-right');
            idx += 2;
        } else {
            idx += 1;
        }
    }
    if (visibleFieldRows.length > 0) {
        const lastRow = visibleFieldRows[visibleFieldRows.length - 1];
        lastRow.classList.add('is-last-visual-row');
        if (lastRow.classList.contains('is-paired-right') && visibleFieldRows.length >= 2) {
            visibleFieldRows[visibleFieldRows.length - 2].classList.add('is-last-visual-row');
        }
    }
}

function buildCatgirlDetailForm(name, rawData, isNew, container) {
    const previousForm = container && typeof container.querySelector === 'function'
        ? container.querySelector('form')
        : null;
    if (previousForm && previousForm._voiceSelectCleanup) {
        previousForm._voiceSelectCleanup();
    }
    if (previousForm && previousForm._languageSelectCleanup) {
        previousForm._languageSelectCleanup();
    }
    if (previousForm && previousForm._localeChangeHandler) {
        window.removeEventListener('localechange', previousForm._localeChangeHandler);
    }
    if (previousForm && previousForm._characterPersonalityUpdateHandler) {
        window.removeEventListener('neko:character-personality-updated', previousForm._characterPersonalityUpdateHandler);
    }
    if (previousForm && previousForm._conversationLanguageUpdateHandler) {
        window.removeEventListener('neko:conversation-language-changed', previousForm._conversationLanguageUpdateHandler);
    }

    let cat = rawData || {};
    let form = document.createElement('form');
    form.id = name ? 'catgirl-form-' + name : 'catgirl-form-new';
    form.style.padding = '0';
    form._catgirlName = name;
    form._wardrobeUid = cat._reserved?.character_uid || cat.character_uid || null;
    form._isNew = !!isNew;
    form.onsubmit = function (e) { e.preventDefault(); };

    // Card 1：人设档案卡（复用 .nk-card 六成白 / 星图微亮暗卡材质，短属性成对双列 + 长属性通栏）
    const profileSection = document.createElement('section');
    profileSection.className = 'panel-dossier-section panel-dossier-profile panel-dossier-card nk-card';

    const profileFieldsList = document.createElement('div');
    profileFieldsList.className = 'panel-profile-fields-list';
    // 有设定框能独立滚动时才隔开行间空隙。全是短设定时仍提示面板下方还有内容。
    profileFieldsList.setAttribute('data-nk-scrollbar-boundary', '.field-row.has-scrollbar textarea');
    const handleProfileFieldLayoutCommit = function (event) {
        if (event && event.target && event.target.tagName === 'TEXTAREA') {
            _syncProfileFieldsGridLayout(profileFieldsList);
            if (_cardGenderWords(event.target.name)) refreshPersonalityDisplay();
        }
    };
    profileFieldsList.addEventListener('change', handleProfileFieldLayoutCommit);
    profileFieldsList.addEventListener('focusout', handleProfileFieldLayoutCommit);
    profileSection.appendChild(profileFieldsList);
    form.appendChild(profileSection);

    // 档案名
    const baseWrapper = document.createElement('div');
    baseWrapper.className = 'field-row-wrapper profile-row';

    const baseLabel = document.createElement('label');
    const profileNameText = (window.t && typeof window.t === 'function') ? window.t('character.profileName') : '档案名';
    const requiredText = (window.t && typeof window.t === 'function') ? window.t('character.required') : '*';
    baseLabel.innerHTML = '<span data-i18n="character.profileName">' + profileNameText + '</span><span class="field-required-mark" data-i18n="character.required">' + requiredText + '</span>';
    baseWrapper.appendChild(baseLabel);

    const fieldRow = document.createElement('div');
    fieldRow.className = 'field-row';
    const nameInput = document.createElement('input');
    nameInput.type = 'text';
    nameInput.name = '档案名';
    nameInput.required = true;
    nameInput.value = name || '';
    if (!isNew) nameInput.readOnly = true;
    // 新建猫娘时，补充引导占位文案并在名称变化后重置自动创建状态
    if (isNew) {
        nameInput.placeholder = (window.t && typeof window.t === 'function')
            ? window.t('character.enterNewProfileName')
            : '请输入新的猫娘档案名';
        nameInput.dataset.i18nPlaceholder = 'character.enterNewProfileName';
        nameInput.addEventListener('change', function () {
            if (form._autoCreated?.name !== nameInput.value.trim()) form._autoCreated = null;
        });
    }
    _panelAttachProfileNameLimiter(nameInput);
    fieldRow.appendChild(nameInput);
    baseWrapper.appendChild(fieldRow);

    // 重命名按钮（非新建时显示）
    if (!isNew) {
        const renameBtn = document.createElement('button');
        renameBtn.type = 'button';
        renameBtn.className = 'btn sm row-action-btn rename-action nk-btn nk-btn--secondary';
        renameBtn.id = 'rename-catgirl-btn';
        const renameText = (window.t && typeof window.t === 'function')
            ? '<svg class="nk-icon nk-icon--sm edit-icon" data-nk-icon="edit" aria-hidden="true"></svg><span data-i18n="character.rename">' + window.t('character.rename') + '</span>'
            : '<svg class="nk-icon nk-icon--sm edit-icon" data-nk-icon="edit" aria-hidden="true"></svg><span>修改名称</span>';
        renameBtn.innerHTML = renameText;
        if (window.NekoIcons) window.NekoIcons.hydrate(renameBtn);
        renameBtn.addEventListener('click', async function () {
            let newName;
            if (typeof showPrompt === 'function') {
                newName = await showPrompt(
                    window.t ? window.t('character.renamePrompt') : '请输入新的档案名',
                    name,
                    window.t ? window.t('character.renameTitle') : '修改名称'
                );
            } else {
                newName = prompt(window.t ? window.t('character.renamePrompt') : '请输入新的档案名', name);
            }
            if (!newName || newName.trim() === '' || newName.trim() === name) return;
            const normalizedNewName = newName.trim();
            if (!(await ensureValidCharacterProfileName(normalizedNewName))) {
                return;
            }
            try {
                const resp = await fetch('/api/characters/catgirl/' + encodeURIComponent(name) + '/rename', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ new_name: normalizedNewName })
                });
                const result = await resp.json();
                _broadcastCommittedRename(result);
                if (result.success) {
                    if (typeof window.clearConversationLanguagePreference === 'function') {
                        window.clearConversationLanguagePreference(name);
                    }
                    closeCatgirlPanel();
                    await loadCharacterCards();
                    showMessage(window.t ? window.t('character.renameSuccess') : '重命名成功', 'success');
                    // A local rename changes portable identity display, not its UID.
                    if (window.nekoCharacterProfileSync) await window.nekoCharacterProfileSync.afterSave(normalizedNewName);
                } else {
                    const errMsg = characterApiErrorMessage(result, window.t ? window.t('character.renameFailed') : '重命名失败');
                    if (typeof showAlert === 'function') {
                        await showAlert(errMsg);
                    } else {
                        alert(errMsg);
                    }
                }
            } catch (e) {
                console.error('重命名失败:', e);
                if (typeof showAlert === 'function') {
                    const errorMessage = e.message || String(e);
                    await showAlert(window.t ? window.t('character.renameError', { error: errorMessage }) : '重命名失败: ' + errorMessage);
                }
            }
        });
        baseWrapper.appendChild(renameBtn);
    }
    profileFieldsList.appendChild(baseWrapper);

    // Language preference for internal templates (native labels intentionally bypass i18n).
    // Build it here so hydration can start early, but mount it later beside the
    // other runtime preferences (personality and voice) instead of profile data.
    let languagePreferenceWrapper = null;
    if (!isNew && name) {
        languagePreferenceWrapper = document.createElement('div');
        languagePreferenceWrapper.className = 'field-row-wrapper language-preference-row';
        const languageLabel = document.createElement('div');
        languageLabel.className = 'language-preference-label';
        const languageLabelText = document.createElement('span');
        const languageLabelId = 'language-preference-label-' + Date.now().toString(36)
            + '-' + Math.random().toString(36).slice(2, 8);
        languageLabelText.id = languageLabelId;
        languageLabelText.className = 'language-preference-label-text';
        languageLabelText.dataset.i18n = 'character.languagePreference';
        languageLabelText.textContent = _characterLanguageT(
            'character.languagePreference',
            '语言偏好'
        );
        languageLabel.appendChild(languageLabelText);

        const languageHelp = document.createElement('span');
        languageHelp.className = 'language-preference-help';
        const languageHelpButton = document.createElement('button');
        languageHelpButton.type = 'button';
        languageHelpButton.className = 'language-preference-help-button';
        if (window.NekoIcons) languageHelpButton.appendChild(window.NekoIcons.create('question', { className: 'nk-icon--bold' }));
        languageHelpButton.dataset.i18nAria = 'character.languagePreferenceDescription';
        languageHelpButton.setAttribute(
            'aria-label',
            _characterLanguageT(
                'character.languagePreferenceDescription',
                '此偏好并非强制限制，角色设定以及当前对话中使用的语言仍可能影响实际回复。'
            )
        );
        const languageTooltip = document.createElement('span');
        languageTooltip.className = 'language-preference-tooltip';
        languageTooltip.id = languageLabelId + '-tooltip';
        languageTooltip.setAttribute('role', 'tooltip');
        languageTooltip.dataset.i18n = 'character.languagePreferenceDescription';
        languageTooltip.textContent = _characterLanguageT(
            'character.languagePreferenceDescription',
            '此偏好并非强制限制，角色设定以及当前对话中使用的语言仍可能影响实际回复。'
        );
        languageHelpButton.setAttribute('aria-describedby', languageTooltip.id);
        languageHelp.appendChild(languageHelpButton);
        languageHelp.appendChild(languageTooltip);
        languageLabel.appendChild(languageHelp);
        languagePreferenceWrapper.appendChild(languageLabel);

        const languageField = document.createElement('div');
        languageField.className = 'field-row';
        const languageSelect = document.createElement('select');
        languageSelect.className = 'conversation-language-select voice-native-select';
        languageSelect.dataset.testid = 'character-language-preference';
        _rememberCharacterLanguageUid(languageSelect, cat._reserved?.character_uid ?? cat.character_uid);
        languageSelect.disabled = true;
        languageSelect.tabIndex = -1;
        languageSelect.setAttribute('aria-hidden', 'true');
        languageSelect.setAttribute('aria-labelledby', languageLabelId);
        languageSelect.setAttribute('aria-describedby', languageTooltip.id);
        languageSelect.dataset.i18nTitle = 'character.languagePreferenceDescription';
        languageSelect.title = _characterLanguageT(
            'character.languagePreferenceDescription',
            '选择内部模板使用的语言，用于引导回复而非强制限定语言'
        );
        CHARACTER_LANGUAGE_OPTIONS.forEach(option => {
            const element = document.createElement('option');
            element.value = option.code;
            element.textContent = option.label;
            languageSelect.appendChild(element);
        });
        const cachedLanguage = typeof window.getConversationLanguagePreference === 'function'
            ? window.getConversationLanguagePreference(name)
            : '';
        if (CHARACTER_LANGUAGE_OPTIONS.some(option => option.code === cachedLanguage)) {
            languageSelect.value = cachedLanguage;
        }
        languageSelect.dataset.previousValue = languageSelect.value;
        languageField.appendChild(languageSelect);
        const languageSelectUi = _panelCreateVoiceSelectUi(languageSelect);
        languageSelectUi.setOnReselect(function (language) {
            if (!_canPersistDisplayedCharacterLanguage(languageSelect, language)) return;
            void _saveCharacterLanguagePreference(name, languageSelect, languageSelectUi);
        });
        languageSelect.addEventListener('change', function () {
            void _saveCharacterLanguagePreference(name, languageSelect, languageSelectUi);
        });
        languageSelectUi.container.classList.add('language-preference-custom-select');
        const languageSelectHeader = languageSelectUi.container.querySelector('.voice-select-header');
        if (languageSelectHeader) {
            languageSelectHeader.setAttribute('aria-labelledby', languageLabelId);
            languageSelectHeader.setAttribute('aria-describedby', languageTooltip.id);
        }
        languageField.appendChild(languageSelectUi.container);
        form._languageSelectCleanup = function () {
            _nextCharacterLanguageHydrationId(languageSelect);
            delete languageSelect.dataset.languageSaveId;
            languageSelectUi.destroy();
        };
        languagePreferenceWrapper.appendChild(languageField);

        form._conversationLanguageUpdateHandler = function (event) {
            const detail = event && event.detail ? event.detail : {};
            if (!detail.character_name || detail.character_name !== name) return;
            if (!CHARACTER_LANGUAGE_OPTIONS.some(option => option.code === detail.language)) return;
            _applyCharacterLanguagePreferenceEvent(
                languageSelect,
                languageSelectUi,
                detail.language
            );
        };
        window.addEventListener(
            'neko:conversation-language-changed',
            form._conversationLanguageUpdateHandler
        );
        void _hydrateCharacterLanguagePreference(name, languageSelect, languageSelectUi);
    }

    // 自定义字段
    const ALL_RESERVED = typeof getWorkshopHiddenFields === 'function' ? ['档案名', ...getWorkshopHiddenFields()] : ['档案名'];
    const renderedCustomFields = new Set();
    getOrderedCharacterFieldKeys(cat, ALL_RESERVED).forEach(k => {
        const normalizedKey = normalizeCharacterFieldName(k);
        if (!normalizedKey || ALL_RESERVED.includes(normalizedKey) || renderedCustomFields.has(normalizedKey)) return;
        const val = cat[k];
        if (val === null || val === undefined) return;
        renderedCustomFields.add(normalizedKey);

        const wrapper = document.createElement('div');
        wrapper.className = 'field-row-wrapper custom-row setting-field-row';

        const labelEl = document.createElement('label');
        _panelSetFieldLabel(labelEl, normalizedKey);
        wrapper.appendChild(labelEl);

        const fr = document.createElement('div');
        fr.className = 'field-row';
        const textareaEl = document.createElement('textarea');
        textareaEl.name = normalizedKey;
        textareaEl.rows = 1;
        textareaEl.placeholder = (window.t && typeof window.t === 'function')
            ? window.t('character.detailDescriptionPlaceholder')
            : '可输入详细描述';
        textareaEl.dataset.i18nPlaceholder = 'character.detailDescriptionPlaceholder';
        textareaEl.value = cat[k];
        textareaEl.addEventListener('keydown', function (e) {
            if (e.key === 'Escape') {
                e.preventDefault();
                textareaEl.blur();
            }
        });
        fr.appendChild(textareaEl);
        _panelAttachGenderChoice(textareaEl);
        wrapper.appendChild(fr);

        wrapper.appendChild(_panelCreateFieldEditButton(textareaEl));

        const delBtn = document.createElement('button');
        delBtn.type = 'button';
        delBtn.className = 'btn sm delete row-action-btn delete-action setting-field-delete nk-btn nk-btn--danger';
        _panelConfigureFieldDeleteButton(delBtn);
        delBtn.addEventListener('click', function () {
            wrapper.remove();
            _syncProfileFieldsGridLayout(profileFieldsList);
            const sb = form.querySelector('#save-button');
            const cb = form.querySelector('#cancel-button');
            if (sb) sb.style.display = '';
            if (cb) cb.style.display = '';
        });
        wrapper.appendChild(delBtn);

        profileFieldsList.appendChild(wrapper);

        // textarea自动调整高度（短/长字段双列重排由 profileFieldsList 的 change/focusout 委托统一触发，避免输入中途跳动）
        _panelAttachTextareaAutoResize(textareaEl);
    });

    _syncProfileFieldsGridLayout(profileFieldsList);
    profileFieldsList._syncGridLayout = function () {
        _syncProfileFieldsGridLayout(profileFieldsList);
    };

    // 字段操作条：归位至基础属性列表正下方、风格/音色双卡正上方（新建阶段锁定并给出清晰解锁提示）
    const addFieldArea = document.createElement('div');
    addFieldArea.className = 'btn-area add-field-area settings-toolbar-row panel-field-actions-bar';
    if (isNew) {
        addFieldArea.classList.add('is-locked-for-new');
    }

    const aiAssistBtn = document.createElement('button');
    aiAssistBtn.type = 'button';
    aiAssistBtn.className = 'btn sm ai-assist settings-secondary-action nk-btn nk-btn--tonal';
    aiAssistBtn.id = 'panel-ai-assist-catgirl-btn';
    aiAssistBtn.disabled = !!isNew;
    const aiAssistText = (window.t && typeof window.t === 'function')
        ? '<span class="ai-assist-icon" aria-hidden="true"></span><span data-i18n="character.aiAssist">' + window.t('character.aiAssist') + '</span>'
        : '<span class="ai-assist-icon" aria-hidden="true"></span><span data-i18n="character.aiAssist">猫猫辅助生成</span>';
    aiAssistBtn.innerHTML = aiAssistText;
    aiAssistBtn.onclick = function () {
        if (isNew) return;
        try {
            openCardAssistCompanion(form, name, isNew);
        } catch (err) {
            console.error('[card-assist] open companion failed:', err);
            if (typeof showAlertDialog === 'function') {
                showAlertDialog(String(err && err.message || err), { type: 'error' });
            }
        }
    };

    const addFieldBtn = document.createElement('button');
    addFieldBtn.type = 'button';
    addFieldBtn.className = 'btn sm add settings-primary-action nk-btn nk-btn--secondary';
    addFieldBtn.id = 'panel-add-catgirl-field-btn';
    addFieldBtn.disabled = !!isNew;
    const addFieldSvg = '<svg class="nk-icon nk-icon--sm add-icon" data-nk-icon="plus" aria-hidden="true"></svg>';
    const addFieldLabel = (window.t && typeof window.t === 'function')
        ? window.t('character.addField')
        : '新增设定';
    addFieldBtn.innerHTML = addFieldSvg + '<span data-i18n="character.addField">' + addFieldLabel + '</span>';
    if (window.NekoIcons) window.NekoIcons.hydrate(addFieldBtn);
    addFieldBtn.onclick = async function () {
        if (isNew) return;
        let key;
        if (typeof showPrompt === 'function') {
            key = await showPrompt(
                window.t ? window.t('character.addCatgirlFieldPrompt') : '请输入新设定的名称（键名）',
                '',
                window.t ? window.t('character.addCatgirlFieldTitle') : '新增猫娘设定'
            );
        } else {
            key = prompt(window.t ? window.t('character.addCatgirlFieldPrompt') : '请输入新设定的名称（键名）');
        }
        key = normalizeCharacterFieldName(key);
        const FORBIDDEN = ALL_RESERVED;
        if (!key || FORBIDDEN.includes(key)) return;
        if (Array.from(form.querySelectorAll('input, textarea, select')).some(el => normalizeCharacterFieldName(el.name) === key)) {
            if (typeof showAlert === 'function') {
                await showAlert(window.t ? window.t('character.fieldExists') : '该设定已存在');
            } else {
                alert(window.t ? window.t('character.fieldExists') : '该设定已存在');
            }
            return;
        }
        const wrapper = document.createElement('div');
        wrapper.className = 'field-row-wrapper custom-row setting-field-row';

        const labelEl = document.createElement('label');
        _panelSetFieldLabel(labelEl, key);
        wrapper.appendChild(labelEl);

        const fr = document.createElement('div');
        fr.className = 'field-row';
        const textareaEl = document.createElement('textarea');
        textareaEl.name = key;
        textareaEl.rows = 1;
        textareaEl.placeholder = (window.t && typeof window.t === 'function')
            ? window.t('character.detailDescriptionPlaceholder')
            : '可输入详细描述';
        textareaEl.dataset.i18nPlaceholder = 'character.detailDescriptionPlaceholder';
        textareaEl.addEventListener('keydown', function (e) {
            if (e.key === 'Escape') {
                e.preventDefault();
                textareaEl.blur();
            }
        });
        fr.appendChild(textareaEl);
        _panelAttachGenderChoice(textareaEl);
        wrapper.appendChild(fr);

        wrapper.appendChild(_panelCreateFieldEditButton(textareaEl));

        const delBtn = document.createElement('button');
        delBtn.type = 'button';
        delBtn.className = 'btn sm delete row-action-btn delete-action setting-field-delete nk-btn nk-btn--danger';
        _panelConfigureFieldDeleteButton(delBtn);
        delBtn.addEventListener('click', function () {
            wrapper.remove();
            _syncProfileFieldsGridLayout(profileFieldsList);
            if (saveButton) saveButton.style.display = '';
            if (cancelButton) cancelButton.style.display = '';
        });
        wrapper.appendChild(delBtn);

        profileFieldsList.appendChild(wrapper);
        _panelAttachTextareaAutoResize(textareaEl);
        _syncProfileFieldsGridLayout(profileFieldsList);
        if (!isNew && name) {
            panelAttachAutoSaveListener(textareaEl, name);
        }
        if (saveButton) saveButton.style.display = '';
        if (cancelButton) cancelButton.style.display = '';
    };
    addFieldArea.appendChild(addFieldBtn);
    addFieldArea.appendChild(aiAssistBtn);
    if (isNew) {
        const lockHint = document.createElement('span');
        lockHint.className = 'panel-new-lock-hint';
        lockHint.dataset.i18n = 'character.createRoleUnlockHint';
        const unlockFallback = '先填写档案名并确认创建，随后可继续补充设定、风格与音色';
        const unlockTranslated = (window.t && typeof window.t === 'function')
            ? window.t('character.createRoleUnlockHint', unlockFallback)
            : unlockFallback;
        lockHint.textContent = (unlockTranslated && unlockTranslated !== 'character.createRoleUnlockHint')
            ? unlockTranslated
            : unlockFallback;
        addFieldArea.appendChild(lockHint);
    }
    profileSection.appendChild(addFieldArea);

    const V2_ONLY_PERSONA_PRESETS = {
        natural_chat: true,
        caring_assistant: true,
    };

    // 表单上现在选的性别。预设的名字跟着它换，不等保存
    function currentGenderKind() {
        return _cardGenderKind(_pickCardGender(Array.from(profileFieldsList.querySelectorAll('textarea'))));
    }

    function readCharacterPersonalitySelection(characterData) {
        const reserved = characterData && typeof characterData === 'object' ? characterData['_reserved'] : null;
        const override = reserved && typeof reserved === 'object' ? reserved['persona_override'] : null;
        const profile = override && typeof override.profile === 'object' ? override.profile : {};
        const presetId = override && typeof override === 'object' ? String(override.preset_id || '').trim() : '';
        const hasOverride = !!(override && presetId);
        // 通过 i18n 键获取本地化显示名，回退到 profile 原始值
        const fallbackName = String(profile['性格原型'] || presetId).trim();
        const i18nKey = presetId ? 'memory.characterSelection.' + presetId + '.name' : '';
        var displayName = '';
        if (hasOverride) {
            if (typeof window.t === 'function' && i18nKey) {
                // 男卡读 name_male，没有单独写的就是 name（i18next 的 context）
                var translated = window.t(i18nKey, {
                    context: currentGenderKind() === 'male' ? 'male' : undefined,
                    defaultValue: fallbackName,
                });
                displayName = (typeof translated === 'string' && translated && translated !== i18nKey)
                    ? translated
                    : fallbackName;
            } else {
                displayName = fallbackName;
            }
        }
        const meta = form._personaVersionMeta && typeof form._personaVersionMeta === 'object'
            ? form._personaVersionMeta
            : null;
        const isV2OnlyPreset = !!(hasOverride && V2_ONLY_PERSONA_PRESETS[presetId]);
        const rawOverrideVersion = override && typeof override === 'object'
            ? String(override.prompt_version || '').trim().toLowerCase()
            : '';
        const rawBaseVersion = reserved && typeof reserved === 'object'
            ? String(reserved.persona_prompt_version || '').trim().toLowerCase()
            : '';
        const fallbackPromptVersion = isV2OnlyPreset
            ? 'v2'
            : ((hasOverride ? rawOverrideVersion : rawBaseVersion) === 'v1' ? 'v1' : 'v2');
        const promptVersion = meta && (meta.promptVersion === 'v1' || meta.promptVersion === 'v2')
            ? (isV2OnlyPreset ? 'v2' : meta.promptVersion)
            : fallbackPromptVersion;
        const hasVersionMeta = !!meta;
        const hasCustomSystemPrompt = meta ? Boolean(meta.hasCustomSystemPrompt) : false;
        const supportsV1Fallback = meta
            ? Boolean(meta.supportsV1Fallback)
            : (!hasCustomSystemPrompt && !isV2OnlyPreset);
        return {
            hasOverride,
            presetId,
            profile,
            displayName: displayName,
            promptVersion,
            supportsV1Fallback,
            hasCustomSystemPrompt,
            hasVersionMeta,
        };
    }

    function applyCharacterPersonalitySelection(selection) {
        const reserved = cat['_reserved'] && typeof cat['_reserved'] === 'object'
            ? cat['_reserved']
            : (cat['_reserved'] = {});
        if (selection && typeof selection === 'object') {
            const normalizedVersion = String(selection.prompt_version || '').trim().toLowerCase() === 'v1'
                ? 'v1'
                : 'v2';
            const hasMetaFields = (
                typeof selection.supports_v1_fallback === 'boolean'
                || typeof selection.has_custom_system_prompt === 'boolean'
                || typeof selection.prompt_version === 'string'
            );
            if (hasMetaFields) {
                form._personaVersionMeta = {
                    promptVersion: normalizedVersion,
                    supportsV1Fallback: typeof selection.supports_v1_fallback === 'boolean'
                        ? selection.supports_v1_fallback
                        : !V2_ONLY_PERSONA_PRESETS[String(selection.preset_id || '').trim()],
                    hasCustomSystemPrompt: Boolean(selection.has_custom_system_prompt),
                };
            }
            if (selection.mode !== 'override' && typeof selection.prompt_version === 'string') {
                reserved['persona_prompt_version'] = normalizedVersion;
            }
        }
        if (!selection || selection.mode !== 'override') {
            delete reserved['persona_override'];
            if (!Object.keys(reserved).length) {
                delete cat['_reserved'];
            }
            return;
        }

        reserved['persona_override'] = {
            preset_id: String(selection.preset_id || '').trim(),
            source: String(selection.source || '').trim(),
            selected_at: String(selection.selected_at || '').trim(),
            prompt_version: String(selection.prompt_version || '').trim().toLowerCase() === 'v1' ? 'v1' : 'v2',
            profile: selection.profile && typeof selection.profile === 'object'
                ? { ...selection.profile }
                : {},
        };
    }

    function isPersonalityPanelAlive() {
        if (!container || !container.isConnected) {
            return false;
        }
        const overlay = typeof container.closest === 'function'
            ? container.closest('.catgirl-panel-overlay')
            : null;
        return !!(overlay && overlay.isConnected && overlay.dataset.closing !== 'true');
    }

    const personalityWrapper = document.createElement('div');
    personalityWrapper.className = 'field-row-wrapper personality-row panel-runtime-row';
    const personalityInfo = document.createElement('div');
    personalityInfo.className = 'panel-runtime-info';
    const personalityLabel = document.createElement('label');
    personalityLabel.dataset.i18n = 'character.personalitySetting';
    personalityLabel.textContent = window.t ? window.t('character.personalitySetting') : '风格设定';
    personalityInfo.appendChild(personalityLabel);

    const personalityRow = document.createElement('div');
    personalityRow.className = 'field-row';
    const personalitySummary = document.createElement('div');
    personalitySummary.className = 'personality-summary-value';
    const personalitySelection = readCharacterPersonalitySelection(cat);
    personalitySummary.textContent = personalitySelection.hasOverride
        ? personalitySelection.displayName
        : (window.t ? window.t('character.personalityUseDefault') : '跟随角色卡默认设定');
    if (personalitySelection.hasOverride) {
        personalitySummary.classList.add('is-overridden');
    } else {
        personalitySummary.dataset.i18n = 'character.personalityUseDefault';
    }
    personalityRow.appendChild(personalitySummary);
    personalityInfo.appendChild(personalityRow);
    personalityWrapper.appendChild(personalityInfo);

    const personalitySelectBtn = document.createElement('button');
    personalitySelectBtn.type = 'button';
    personalitySelectBtn.className = 'btn sm row-action-btn personality-select-action nk-btn nk-btn--secondary';
    personalitySelectBtn.dataset.testid = 'character-personality-select';
    personalitySelectBtn.innerHTML = '<img src="/static/icons/character_icon.png" alt="" class="personality-icon"> <span data-i18n="character.personalitySelect">'
        + (window.t ? window.t('character.personalitySelect') : '选择风格') + '</span>';
    personalitySelectBtn.disabled = !!isNew;
    personalitySelectBtn.addEventListener('click', async function () {
        if (isNew) {
            return;
        }
        if (!window.CharacterPersonalityOnboarding || typeof window.CharacterPersonalityOnboarding.openFromSettings !== 'function') {
            if (typeof showAlert === 'function') {
                await showAlert(window.t ? window.t('character.personalityModuleUnavailable') : '风格选择模块尚未加载');
            }
            return;
        }
        // 预设按卡上存着的性别给名字。刚改完性别就点过来时，那次保存可能还没发出去（失焦后隔一拍才发）
        personalitySelectBtn.disabled = true;
        try {
            await new Promise(resolve => setTimeout(resolve, 0));
            await catgirlSavesSettled(name);
        } finally {
            personalitySelectBtn.disabled = false;
        }
        // 等的时候那次保存可能重建了表单，仍是这张卡就照开；面板关了或换了卡才算了
        const overlay = container.closest('.catgirl-panel-overlay');
        if (!container.isConnected || overlay?.dataset.closing === 'true'
            || container.querySelector('form')?._catgirlName !== name) return;
        await window.CharacterPersonalityOnboarding.openFromSettings(name);
    });

    const personalityClearBtn = document.createElement('button');
    personalityClearBtn.type = 'button';
    personalityClearBtn.className = 'btn sm delete row-action-btn personality-clear-action nk-btn nk-btn--secondary';
    personalityClearBtn.dataset.testid = 'character-personality-clear';
    const personalityClearLabel = window.t ? window.t('character.personalityClear') : '恢复默认';
    personalityClearBtn.dataset.i18nTitle = 'character.personalityClear';
    personalityClearBtn.dataset.i18nAria = 'character.personalityClear';
    personalityClearBtn.title = personalityClearLabel;
    personalityClearBtn.setAttribute('aria-label', personalityClearLabel);
    personalityClearBtn.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="undo" aria-hidden="true"></svg>'
        + '<span class="sr-only" data-i18n="character.personalityClear">' + personalityClearLabel + '</span>';
    if (window.NekoIcons) window.NekoIcons.hydrate(personalityClearBtn);
    personalityWrapper.appendChild(personalityClearBtn);
    personalityWrapper.appendChild(personalitySelectBtn);
    form._personalitySyncSequence = 0;
    form._personalityUpdateEventSeq = 0;
    form._lastCommittedPersonalitySyncSeq = 0;
    form._personalitySyncFailed = false;

    // 人设版本滑钮（默认 v2，支持为老预设和默认底板角色一键切回原版 v1）
    const promptVersionRow = document.createElement('div');
    promptVersionRow.className = 'field-row-wrapper persona-prompt-version-row';
    promptVersionRow.dataset.testid = 'character-persona-prompt-version-row';

    const promptVersionLabel = document.createElement('label');
    promptVersionLabel.className = 'persona-prompt-version-label';
    promptVersionLabel.dataset.i18n = 'character.personaPromptVersionLabel';
    promptVersionLabel.textContent = window.t ? window.t('character.personaPromptVersionLabel') : '新版人设（v2）';

    const promptVersionControlWrap = document.createElement('div');
    promptVersionControlWrap.className = 'field-row persona-prompt-version-control';

    const promptVersionHint = document.createElement('span');
    promptVersionHint.className = 'persona-prompt-version-hint';
    promptVersionHint.dataset.testid = 'character-persona-prompt-version-hint';

    const promptVersionChoice = document.createElement('label');
    promptVersionChoice.className = 'character-chat-sync-choice persona-prompt-version-choice';
    const promptVersionToggle = document.createElement('input');
    promptVersionToggle.type = 'checkbox';
    promptVersionToggle.className = 'persona-prompt-version-toggle';
    promptVersionToggle.setAttribute('role', 'switch');
    promptVersionToggle.id = form.id + '-persona-prompt-version';
    promptVersionToggle.dataset.testid = 'character-persona-prompt-version-toggle';
    promptVersionLabel.htmlFor = promptVersionToggle.id;
    const promptVersionTrack = document.createElement('span');
    promptVersionTrack.className = 'character-chat-sync-track';
    promptVersionTrack.setAttribute('aria-hidden', 'true');
    promptVersionToggle.addEventListener('change', () => {
        if (window.NekoUI) {
            if (promptVersionToggle.checked && typeof window.NekoUI.flash === 'function') {
                window.NekoUI.flash(promptVersionTrack);
            } else if (!promptVersionToggle.checked && typeof window.NekoUI.flashOff === 'function') {
                window.NekoUI.flashOff(promptVersionTrack);
            }
        }
    });
    promptVersionChoice.append(promptVersionToggle, promptVersionTrack);

    promptVersionControlWrap.append(promptVersionHint, promptVersionChoice);
    promptVersionRow.append(promptVersionLabel, promptVersionControlWrap);

    function refreshPersonalityDisplay() {
        const currentPersonality = readCharacterPersonalitySelection(cat);
        if (currentPersonality.hasOverride) {
            delete personalitySummary.dataset.i18n;
            personalitySummary.textContent = currentPersonality.displayName;
            personalitySummary.classList.add('is-overridden');
        } else {
            personalitySummary.dataset.i18n = 'character.personalityUseDefault';
            personalitySummary.textContent = window.t
                ? window.t('character.personalityUseDefault')
                : '跟随角色卡默认设定';
            personalitySummary.classList.remove('is-overridden');
        }
        personalityClearBtn.disabled = !currentPersonality.hasOverride;
        personalityClearBtn.hidden = !currentPersonality.hasOverride;

        const shouldShowVersionToggle = !isNew
            && currentPersonality.hasVersionMeta
            && Boolean(currentPersonality.supportsV1Fallback);
        promptVersionRow.hidden = !shouldShowVersionToggle;
        const isV2 = currentPersonality.promptVersion !== 'v1';
        promptVersionToggle.checked = isV2;
        const labelText = window.t ? window.t('character.personaPromptVersionLabel') : '新版人设（v2）';
        promptVersionLabel.textContent = labelText;
        promptVersionToggle.setAttribute('aria-label', labelText);
        promptVersionHint.textContent = isV2
            ? (window.t ? window.t('character.personaPromptVersionV2Hint') : '当前使用新版 v2，关闭可切回原版 v1')
            : (window.t ? window.t('character.personaPromptVersionV1Hint') : '当前使用原版 v1，开启可恢复新版 v2');
    }

    async function resyncPromptVersionFromServer() {
        const resyncSeq = (form._personalitySyncSequence || 0) + 1;
        form._personalitySyncSequence = resyncSeq;
        try {
            const resp = await fetch(`/api/characters/character/${encodeURIComponent(name)}/persona-prompt-version`, {
                cache: 'no-store',
            });
            const data = await resp.json();
            if (!resp.ok || !data || !data.success || !data.selection) {
                throw new Error(data && data.error ? data.error : `Request failed: ${resp.status}`);
            }
            if (form._personalitySyncSequence !== resyncSeq) {
                return true;
            }
            form._lastCommittedPersonalitySyncSeq = resyncSeq;
            form._personalitySyncFailed = false;
            applyCharacterPersonalitySelection(data.selection);
            if (isPersonalityPanelAlive() && form.isConnected) {
                refreshPersonalityDisplay();
            }
            return true;
        } catch (resyncError) {
            console.warn('重新拉取人设版本状态失败:', resyncError);
            if (form._personalitySyncSequence === resyncSeq) {
                form._personalitySyncFailed = true;
            }
            return false;
        }
    }

    promptVersionToggle.addEventListener('change', async function () {
        if (!name || isNew || promptVersionToggle.disabled) {
            return;
        }
        const targetVersion = promptVersionToggle.checked ? 'v2' : 'v1';
        const previousChecked = !promptVersionToggle.checked;
        const syncSequence = (form._personalitySyncSequence || 0) + 1;
        form._personalitySyncSequence = syncSequence;
        promptVersionToggle.disabled = true;
        let serverRejected = false;
        try {
            const currentLang = (window.i18n && typeof window.i18n.language === 'string')
                ? window.i18n.language
                : '';
            const response = await fetch(
                `/api/characters/character/${encodeURIComponent(name)}/persona-prompt-version`,
                {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        prompt_version: targetVersion,
                        i18n_language: currentLang,
                    }),
                }
            );
            const result = await response.json();
            if (!response.ok || !result.success) {
                serverRejected = true;
                throw new Error(result && result.error ? result.error : `Request failed: ${response.status}`);
            }
            if (form._personalitySyncSequence !== syncSequence) {
                return;
            }
            form._lastCommittedPersonalitySyncSeq = syncSequence;
            form._personalitySyncFailed = false;
            applyCharacterPersonalitySelection(result.selection);
            if (isPersonalityPanelAlive() && form.isConnected) {
                refreshPersonalityDisplay();
            }
            if (typeof loadCharacterCards === 'function') {
                loadCharacterCards().catch(e => console.warn('刷新角色列表失败:', e));
            }
            const toastKey = targetVersion === 'v2'
                ? 'character.personaPromptVersionSavedV2'
                : 'character.personaPromptVersionSavedV1';
            const toastFallback = targetVersion === 'v2'
                ? '已切换至新版 v2 人设'
                : '已切回原版 v1 人设';
            showMessage(window.t ? window.t(toastKey) : toastFallback, 'success');
            // The base switch already queued its value. Only preset edits change the shared card.
            if (result.selection?.mode === 'override' && window.nekoCharacterProfileSync) {
                try {
                    await window.nekoCharacterProfileSync.afterSave(name);
                } catch (syncError) {
                    console.warn('同步人设版本变更失败:', syncError);
                    showMessage(
                        window.t ? window.t('chatSync.profileSaveFailed') : '人设同步未完成，本机保存与两份版本均保留。',
                        'warning'
                    );
                }
            }
        } catch (e) {
            console.error('切换人设版本失败:', e);
            if (form._personalitySyncSequence !== syncSequence) {
                if (form._personalitySyncFailed) {
                    await resyncPromptVersionFromServer();
                } else if (
                    form._lastCommittedPersonalitySyncSeq === form._personalitySyncSequence
                    && isPersonalityPanelAlive()
                    && form.isConnected
                ) {
                    refreshPersonalityDisplay();
                }
                return;
            }
            if (serverRejected) {
                promptVersionToggle.checked = previousChecked;
            } else {
                // Network/transport failure: server commit outcome is unknown.
                // Re-read authoritative server state instead of snapping back to stale cache.
                form._personalitySyncFailed = true;
                await resyncPromptVersionFromServer();
            }
            if (typeof showAlert === 'function') {
                await showAlert(window.t ? window.t('character.personaPromptVersionSaveFailed') : '切换人设版本失败');
            }
        } finally {
            if (promptVersionToggle.isConnected) {
                promptVersionToggle.disabled = false;
            }
        }
    });

    refreshPersonalityDisplay();
    personalityClearBtn.disabled = !personalitySelection.hasOverride;
    personalityClearBtn.hidden = !personalitySelection.hasOverride;
    personalityClearBtn.addEventListener('click', async function () {
        if (!name || personalityClearBtn.disabled) {
            return;
        }
        const updateEventSeqAtDeleteStart = form._personalityUpdateEventSeq || 0;
        form._personalitySyncSequence = (form._personalitySyncSequence || 0) + 1;
        try {
            const response = await fetch(`/api/characters/character/${encodeURIComponent(name)}/persona-selection`, {
                method: 'DELETE',
            });
            const result = await response.json();
            if (!response.ok || !result.success) {
                throw new Error(result && result.error ? result.error : `Request failed: ${response.status}`);
            }
            const commitSeq = (form._personalitySyncSequence || 0) + 1;
            form._personalitySyncSequence = commitSeq;
            form._lastCommittedPersonalitySyncSeq = commitSeq;
            form._personalitySyncFailed = false;
            applyCharacterPersonalitySelection(result.selection);
            if (isPersonalityPanelAlive() && form.isConnected) {
                refreshPersonalityDisplay();
            }
            if (typeof loadCharacterCards === 'function') {
                loadCharacterCards().catch(e => console.warn('刷新角色列表失败:', e));
            }
            showMessage(window.t ? window.t('character.personalityCleared') : '已恢复角色卡默认风格', 'success');
            if ((form._personalityUpdateEventSeq || 0) > updateEventSeqAtDeleteStart
                && form._personalitySyncSequence === commitSeq
                && isPersonalityPanelAlive()
                && form.isConnected
                && typeof form._characterPersonalityUpdateHandler === 'function') {
                void form._characterPersonalityUpdateHandler({ detail: { characterName: name } });
            }
            // Clearing a preset is a separate persisted persona change.
            if (window.nekoCharacterProfileSync) {
                try {
                    await window.nekoCharacterProfileSync.afterSave(name);
                } catch (syncError) {
                    console.warn('同步人格设定变更失败:', syncError);
                    showMessage(
                        window.t ? window.t('chatSync.profileSaveFailed') : '人设同步未完成，本机保存与两份版本均保留。',
                        'warning'
                    );
                }
            }
        } catch (e) {
            console.error('清除人格设定失败:', e);
            form._personalitySyncFailed = true;
            if (typeof showAlert === 'function') {
                await showAlert(window.t ? window.t('character.personalityClearFailed') : '清除风格设定失败');
            }
        }
    });
    // Card 2：表现与偏好卡（统一分组卡：左双行对偶 + 右列 subgrid 严格等宽动作钮 + 进阶设定折叠组）
    const runtimeCard = document.createElement('section');
    runtimeCard.className = 'panel-runtime-card nk-card';
    if (isNew) {
        runtimeCard.classList.add('is-locked-for-new');
    }

    const runtimePrimaryGrid = document.createElement('div');
    runtimePrimaryGrid.className = 'panel-runtime-primary-grid';

    // Card 2 第三行：进阶设定折叠组（默认收起：新版人设 v2、语言偏好、聊天同步）
    const advancedDisclosure = document.createElement('details');
    advancedDisclosure.className = 'panel-advanced-disclosure';
    const advancedSummary = document.createElement('summary');
    advancedSummary.className = 'panel-advanced-summary';
    const advancedTitle = document.createElement('span');
    advancedTitle.className = 'panel-advanced-title';
    advancedTitle.dataset.i18n = 'character.advancedSettings';
    advancedTitle.textContent = (window.t && typeof window.t === 'function')
        ? window.t('character.advancedSettings')
        : '进阶设定';
    const advancedMeta = document.createElement('span');
    advancedMeta.className = 'panel-advanced-meta';
    const metaParts = [];
    if (!isNew) {
        metaParts.push('<span data-i18n="character.personaPromptVersionLabel">'
            + (window.t ? window.t('character.personaPromptVersionLabel') : '新版人设（v2）') + '</span>');
        metaParts.push('<span data-i18n="character.languagePreference">'
            + (window.t ? window.t('character.languagePreference') : '语言偏好') + '</span>');
    }
    metaParts.push('<span data-i18n="chatSync.title">'
        + (window.t ? window.t('chatSync.title') : '聊天同步') + '</span>');
    advancedMeta.innerHTML = metaParts.join(' · ');
    advancedSummary.append(advancedTitle, advancedMeta);
    // 行尾展开箭头：登记表 chev-down，展开时转半圈（以前是两条边框拼的折角）
    if (window.NekoIcons) {
        advancedSummary.appendChild(window.NekoIcons.create('chev-down', { className: 'nk-icon--sm panel-advanced-caret' }));
    }
    advancedDisclosure.appendChild(advancedSummary);

    const advancedBody = document.createElement('div');
    advancedBody.className = 'panel-advanced-body';
    advancedDisclosure.appendChild(advancedBody);

    runtimePrimaryGrid.appendChild(personalityWrapper);
    advancedBody.appendChild(promptVersionRow);

    if (languagePreferenceWrapper) {
        form.appendChild(languagePreferenceWrapper);
        advancedBody.appendChild(languagePreferenceWrapper);
    }

    // 模型信息仅用于保存时保留 Live2D 待机动作，模型管理入口已移到卡面按钮。
    function validateModelPath(path) {
        if (path === undefined || path === null) return '';
        if (typeof path !== 'string') path = String(path);
        const strValue = path.trim();
        if (strValue === '' || strValue === 'undefined' || strValue === 'null') return '';
        if (strValue.toLowerCase().includes('undefined') || strValue.toLowerCase().includes('null')) return '';
        return strValue;
    }

    const modelType = cat['model_type'] || 'live2d';
    const normalizedModelType = modelType === 'vrm' ? 'live3d' : modelType;
    const live2dPath = validateModelPath(cat['live2d']);

    // Card 2 第二行：音色设定（与风格设定严格对偶：左双行标题 + 贴字轻胶囊音色选择器，右列与选择风格等宽对齐）
    const voiceWrapper = document.createElement('div');
    voiceWrapper.className = 'field-row-wrapper voice-row panel-runtime-row';
    const voiceInfo = document.createElement('div');
    voiceInfo.className = 'panel-runtime-info';
    const voiceLabel = document.createElement('label');
    voiceLabel.dataset.i18n = 'character.voiceSetting';
    voiceLabel.textContent = window.t ? window.t('character.voiceSetting') : '音色设定';
    voiceInfo.appendChild(voiceLabel);

    const voiceRow = document.createElement('div');
    voiceRow.className = 'field-row voice-inline-picker-row';
    voiceRow.style.overflow = 'visible';
    voiceRow.style.position = 'relative';
    voiceRow.style.alignItems = 'center';
    const voiceSelect = document.createElement('select');
    voiceSelect.name = 'voice_id';
    voiceSelect.className = 'form-control voice-native-select';
    voiceSelect.tabIndex = -1;
    voiceSelect.setAttribute('aria-hidden', 'true');
    voiceSelect.style.flex = '0 0 auto';
    voiceSelect.style.width = '100%';
    voiceSelect.style.position = 'relative';
    voiceSelect.style.zIndex = '1000';
    voiceSelect.style.border = 'none';
    voiceSelect.style.background = 'transparent';
    voiceSelect.style.appearance = 'auto';
    voiceSelect.style.alignSelf = 'stretch';
    const defaultOption = document.createElement('option');
    defaultOption.value = '';
    defaultOption.dataset.i18n = 'character.voiceNotSet';
    defaultOption.textContent = window.t ? window.t('character.voiceNotSet') : '未指定音色';
    voiceSelect.appendChild(defaultOption);
    const initialVoiceId = String(cat['voice_id'] || '').trim();
    form._previousVoiceId = initialVoiceId;
    form._selectedVoiceId = initialVoiceId;
    voiceSelect._selectedVoiceId = initialVoiceId;
    voiceSelect.dataset.userChanged = 'false';
    voiceSelect.addEventListener('change', () => {
        voiceSelect.dataset.userChanged = 'true';
        const nextVoiceId = String(voiceSelect.value || '').trim();
        form._selectedVoiceId = nextVoiceId;
        voiceSelect._selectedVoiceId = nextVoiceId;
    });
    voiceRow.appendChild(voiceSelect);
    const voiceSelectUi = _panelCreateVoiceSelectUi(voiceSelect);
    if (isNew) {
        voiceSelect.disabled = true;
        voiceSelectUi.setDisabled(true);
    }
    voiceRow.appendChild(voiceSelectUi.container);
    form._voiceSelectCleanup = voiceSelectUi.destroy;
    voiceInfo.appendChild(voiceRow);
    voiceWrapper.appendChild(voiceInfo);

    // 注册新声音按钮
    const registerVoiceBtn = document.createElement('button');
    registerVoiceBtn.type = 'button';
    registerVoiceBtn.className = 'btn sm row-action-btn voice-register-action nk-btn nk-btn--secondary';
    registerVoiceBtn.disabled = !!isNew;
    const registerVoiceText = (window.t && typeof window.t === 'function')
        ? '<img src="/static/icons/sound.png" alt="" class="sound-icon"> <span data-i18n="character.registerNewVoice">' + window.t('character.registerNewVoice', '注册音色') + '</span>'
        : '<img src="/static/icons/sound.png" alt="" class="sound-icon"> 注册音色';
    registerVoiceBtn.innerHTML = registerVoiceText;
    registerVoiceBtn.addEventListener('click', async function () {
        if (isNew || registerVoiceBtn.disabled) return;
        const catgirlName = form.querySelector('[name="档案名"]').value;
        if (!catgirlName) {
            if (typeof showAlert === 'function') {
                await showAlert(window.t ? window.t('character.fillProfileNameFirstForVoice') : '请先填写猫娘档案名，然后再注册音色');
            }
            return;
        }
        if (typeof openVoiceClone === 'function') {
            openVoiceClone(catgirlName);
        } else {
            const url = '/voice_clone?lanlan_name=' + encodeURIComponent(catgirlName);
            const windowName = 'neko_voice_clone_' + encodeURIComponent(catgirlName || 'default');
            const width = 700;
            const height = 900;
            const left = Math.max(0, Math.floor((screen.width - width) / 2));
            const top = Math.max(0, Math.floor((screen.height - height) / 2));
            const features = `width=${width},height=${height},left=${left},top=${top},menubar=no,toolbar=no,location=no,status=no,resizable=yes,scrollbars=yes`;
            if (typeof window.openOrFocusWindow === 'function') {
                window.openOrFocusWindow(url, windowName, features);
            } else {
                window.open(url, windowName, features);
            }
        }
    });
    voiceWrapper.appendChild(registerVoiceBtn);
    runtimePrimaryGrid.appendChild(voiceWrapper);
    runtimeCard.appendChild(runtimePrimaryGrid);
    runtimeCard.appendChild(advancedDisclosure);
    form.appendChild(runtimeCard);

    // 操作按钮区
    {
        const row = document.createElement('div');
        row.className = 'character-chat-sync-row';
        // 鼠标移到这一行的任何地方，放不下的设置名都滚动着看全（static/neko-ui.js）
        row.dataset.nkHoverRow = '.character-chat-sync-label';
        const title = document.createElement('label');
        title.className = 'character-chat-sync-label';
        title.textContent = typeof window.t === 'function' ? window.t('chatSync.newRoleSync') : 'Sync character and chat';
        const control = document.createElement('label');
        control.className = 'character-chat-sync-choice';
        const toggle = document.createElement('input');
        toggle.type = 'checkbox';
        toggle.setAttribute('role', 'switch');
        toggle.setAttribute('aria-label', title.textContent);
        toggle.id = form.id + '-chat-sync';
        title.htmlFor = toggle.id;
        toggle.name = 'chat_sync_enabled';
        toggle.checked = false;
        toggle.disabled = !isNew;
        const track = document.createElement('span');
        track.className = 'character-chat-sync-track';
        track.setAttribute('aria-hidden', 'true');
        toggle.addEventListener('change', () => {
            if (window.NekoUI) {
                if (toggle.checked && typeof window.NekoUI.flash === 'function') {
                    window.NekoUI.flash(track);
                } else if (!toggle.checked && typeof window.NekoUI.flashOff === 'function') {
                    window.NekoUI.flashOff(track);
                }
            }
        });
        control.append(toggle, track);
        row.append(title, control);
        if (!isNew) {
            const advanced = document.createElement('button');
            advanced.type = 'button';
            advanced.className = 'btn sm';
            advanced.textContent = typeof window.t === 'function' ? window.t('chatSync.moreOptions') : 'More options';
            advanced.addEventListener('click', () => window.nekoChatSync.openSettings(name));
            row.appendChild(advanced);
        }
        form.appendChild(row);
        if (!isNew && window.nekoCharacterProfileSync) {
            form._chatSyncLoadPromise = window.nekoCharacterProfileSync.getSyncChoice(name).then(enabled => {
                if (!toggle.isConnected) return;
                toggle.checked = enabled;
                toggle.disabled = false;
            }).catch(() => { /* Leave an unknown preference disabled; saving still preserves the local card. */ });
        }
    }

    const btnArea = document.createElement('div');
    btnArea.className = 'btn-area settings-action-row';

    // 将前文独立块（供 test_character_profile_ui.py 切片验证）追加的同步行移入进阶设定折叠卡
    const chatSyncRowEl = form.querySelector(':scope > .character-chat-sync-row');
    if (chatSyncRowEl) {
        const moreOptionsBtn = typeof chatSyncRowEl.querySelector === 'function'
            ? chatSyncRowEl.querySelector('button')
            : null;
        if (moreOptionsBtn && moreOptionsBtn.classList && typeof moreOptionsBtn.classList.add === 'function') {
            moreOptionsBtn.classList.add('nk-btn', 'nk-btn--secondary');
        }
        advancedBody.appendChild(chatSyncRowEl);
    }

    const saveButton = document.createElement('button');
    saveButton.type = 'button';
    saveButton.id = 'save-button';
    saveButton.className = 'btn sm settings-save-action nk-btn nk-btn--primary';
    if (!isNew) saveButton.style.display = 'none';
    const saveButtonI18nKey = isNew ? 'character.confirmNewCatgirl' : 'character.saveChanges';
    saveButton.innerHTML = '<img src="/static/icons/set_on.png" alt="" class="save-icon"> <span data-i18n="' + saveButtonI18nKey + '">'
        + (isNew
            ? (window.t ? window.t('character.confirmNewCatgirl') : '确认新猫娘')
            : (window.t ? window.t('character.saveChanges') : '保存修改'))
        + '</span>';
    saveButton.onclick = function () { trackCatgirlSave(name, saveCatgirlFromPanel(form, name, isNew)); };

    const cancelButton = document.createElement('button');
    cancelButton.type = 'button';
    cancelButton.id = 'cancel-button';
    cancelButton.className = 'btn sm settings-cancel-action nk-btn nk-btn--ghost';
    cancelButton.setAttribute('data-nk-ghost-exit', 'true');
    if (!isNew) cancelButton.style.display = 'none';
    cancelButton.innerHTML = '<img src="/static/icons/close_button.png" alt="" class="cancel-icon"> <span data-i18n="character.cancel">'
        + (window.t ? window.t('character.cancel') : '取消') + '</span>';
    cancelButton.onclick = function () {
        // 手动保存已经交出去了：存上会自己换一张新表单，没存上按钮还在，可以再点取消
        if (!isNew && form.dataset.submitting === 'true') return;
        if (saveButton) saveButton.style.display = 'none';
        if (cancelButton) cancelButton.style.display = 'none';
        if (isNew) {
            closeCatgirlPanel();
            return;
        }
        reloadCatgirlForm(form, name, cat);
    };
    btnArea.appendChild(cancelButton);
    btnArea.appendChild(saveButton);

    form.appendChild(btnArea);
    container.innerHTML = '';
    container.appendChild(form);

    // 将既有角色的档案名停靠到左侧角色铭牌（input[name="档案名"] 仍留在 form 内，100% 兼容 FormData 与既有查询）
    const panelWrapperEl = typeof container.closest === 'function'
        ? container.closest('.catgirl-panel-wrapper')
        : null;
    const nameplateEl = panelWrapperEl ? panelWrapperEl.querySelector('#card-nameplate') : null;
    if (nameplateEl) {
        const nameplateTitleEl = nameplateEl.querySelector('.card-nameplate-title');
        nameplateEl.querySelectorAll('.card-nameplate-rename-btn').forEach(el => el.remove());
        if (!isNew && name) {
            baseWrapper.classList.add('is-docked-to-nameplate');
            baseWrapper.setAttribute('aria-hidden', 'true');
            nameInput.tabIndex = -1;
            if (nameplateTitleEl) {
                nameplateTitleEl.removeAttribute('data-i18n');
                nameplateTitleEl.textContent = name;
                nameplateTitleEl.classList.remove('is-placeholder');
                nameplateTitleEl.title = name;
            }
            const dockedRenameBtn = baseWrapper.querySelector('#rename-catgirl-btn');
            if (dockedRenameBtn) {
                const renameLabel = window.t ? window.t('character.rename') : '修改名称';
                dockedRenameBtn.className = 'card-nameplate-rename-btn';
                dockedRenameBtn.dataset.i18nTitle = 'character.rename';
                dockedRenameBtn.dataset.i18nAria = 'character.rename';
                dockedRenameBtn.title = renameLabel;
                dockedRenameBtn.setAttribute('aria-label', renameLabel);
                dockedRenameBtn.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="edit" aria-hidden="true"></svg>'
                    + '<span class="sr-only" data-i18n="character.rename">' + renameLabel + '</span>';
                if (window.NekoIcons) window.NekoIcons.hydrate(dockedRenameBtn);
                nameplateEl.appendChild(dockedRenameBtn);
            }
        } else if (nameplateTitleEl) {
            const syncNewNameplate = () => {
                const currentVal = (nameInput.value || '').trim();
                if (currentVal) {
                    nameplateTitleEl.removeAttribute('data-i18n');
                    nameplateTitleEl.textContent = currentVal;
                    nameplateTitleEl.title = currentVal;
                    nameplateTitleEl.classList.remove('is-placeholder');
                } else {
                    const translatedPlaceholder = typeof window.t === 'function' ? window.t('character.profileName') : '';
                    const placeholderText = (translatedPlaceholder && translatedPlaceholder !== 'character.profileName')
                        ? translatedPlaceholder
                        : '档案名';
                    nameplateTitleEl.setAttribute('data-i18n', 'character.profileName');
                    nameplateTitleEl.textContent = placeholderText;
                    nameplateTitleEl.title = placeholderText;
                    nameplateTitleEl.classList.add('is-placeholder');
                }
            };
            form._syncNewNameplate = syncNewNameplate;
            syncNewNameplate();
            nameInput.addEventListener('input', syncNewNameplate);
        }
    }

    if (!isNew && name) {
        const handleCharacterPersonalityUpdated = async function (event) {
            const detail = event && event.detail ? event.detail : {};
            if (String(detail.characterName || '').trim() !== name) {
                return;
            }
            form._personalityUpdateEventSeq = (form._personalityUpdateEventSeq || 0) + 1;
            const syncSequence = (form._personalitySyncSequence || 0) + 1;
            form._personalitySyncSequence = syncSequence;
            try {
                const response = await fetch(`/api/characters/character/${encodeURIComponent(name)}/persona-selection`, {
                    cache: 'no-store',
                });
                const result = await response.json();
                if (!response.ok || !result.success) {
                    throw new Error(result && result.error ? result.error : `Request failed: ${response.status}`);
                }
                if (form._personalitySyncSequence !== syncSequence) {
                    return;
                }
                form._lastCommittedPersonalitySyncSeq = syncSequence;
                form._personalitySyncFailed = false;
                applyCharacterPersonalitySelection(result.selection);
                if (isPersonalityPanelAlive() && form.isConnected) {
                    refreshPersonalityDisplay();
                }
                if (typeof loadCharacterCards === 'function') {
                    loadCharacterCards().catch(e => console.warn('刷新角色列表失败:', e));
                }
            } catch (e) {
                console.warn('刷新人格设定展示失败:', e);
                if (form._personalitySyncSequence === syncSequence) {
                    form._personalitySyncFailed = true;
                }
            }
        };
        form._characterPersonalityUpdateHandler = handleCharacterPersonalityUpdated;
        window.addEventListener('neko:character-personality-updated', handleCharacterPersonalityUpdated);

        // 打开面板时拉取权威 persona-prompt-version 状态（含 supports_v1_fallback 与 custom system_prompt 判定）
        const initialHydrateSeq = (form._personalitySyncSequence || 0);
        fetch(`/api/characters/character/${encodeURIComponent(name)}/persona-prompt-version`, {
            cache: 'no-store',
        })
            .then(resp => resp.json().then(data => ({ ok: resp.ok, data })))
            .then(({ ok, data }) => {
                if (!ok || !data || !data.success || !data.selection) {
                    return;
                }
                if ((form._personalitySyncSequence || 0) !== initialHydrateSeq) {
                    return;
                }
                form._lastCommittedPersonalitySyncSeq = initialHydrateSeq;
                form._personalitySyncFailed = false;
                applyCharacterPersonalitySelection(data.selection);
                if (isPersonalityPanelAlive() && form.isConnected) {
                    refreshPersonalityDisplay();
                }
            })
            .catch(() => { /* Keep optimistic local display on transient load errors. */ });
    }

    // 绑定变化监听以显隐保存/取消按钮（新建猫娘始终显示）
    if (!isNew) {
        function showCatgirlActionButtons() {
            if (saveButton) saveButton.style.display = '';
            if (cancelButton) cancelButton.style.display = '';
        }
        // 挂在表单上，打开面板以后才新增的设定也算
        function handleCatgirlEdit(event) {
            const input = event.target;
            if (!input.matches('input, textarea, select:not(.conversation-language-select)')
                || input.classList.contains('persona-prompt-version-toggle')) {
                return;
            }
            // 音色和同步开关只有点保存才会存，文字自动保存成功后不能把按钮收起来
            if (input.type !== 'text' && input.tagName !== 'TEXTAREA') form._hasManualOnlyEdits = true;
            showCatgirlActionButtons();
        }
        form.addEventListener('input', handleCatgirlEdit);
        form.addEventListener('change', handleCatgirlEdit);
        form.querySelectorAll('.btn.delete').forEach(btn => {
            btn.addEventListener('click', showCatgirlActionButtons);
        });
    }

    const refreshVoiceCatalog = function (selectedVoiceId) {
        const refreshSequence = (form._voiceLocaleRefreshSequence || 0) + 1;
        form._voiceLocaleRefreshSequence = refreshSequence;
        voiceSelectUi.setDisabled(true);
        return _loadPanelVoices(voiceSelect, selectedVoiceId).then(() => {
            if (form._voiceLocaleRefreshSequence !== refreshSequence || !form.isConnected) return;
            voiceSelectUi.refresh();
            voiceSelectUi.setDisabled(Boolean(isNew));
        }, () => {
            if (form._voiceLocaleRefreshSequence !== refreshSequence || !form.isConnected) return;
            voiceSelectUi.refresh();
            voiceSelectUi.setDisabled(Boolean(isNew));
        });
    };

    // Keep unsaved edits in place while rebuilding locale-dependent voice labels.
    const voicesLoadPromise = refreshVoiceCatalog(initialVoiceId);
    form._voicesLoadPromise = voicesLoadPromise;

    form._lastRenderedLocale = String(window.i18n && window.i18n.language || '');
    form._localeChangeHandler = function () {
        const currentLocale = String(window.i18n && window.i18n.language || '');
        if (currentLocale && currentLocale === form._lastRenderedLocale) return;
        form._lastRenderedLocale = currentLocale;

        form.querySelectorAll('[data-character-field-name]').forEach(label => {
            _panelSetFieldLabel(label, label.dataset.characterFieldName || '');
        });
        form.querySelectorAll('.setting-field-delete').forEach(_panelConfigureFieldDeleteButton);
        form.querySelectorAll('.setting-field-edit-btn').forEach(_panelConfigureFieldEditButton);
        // 性别按钮上的字换了语言，半行放不放得下也会变
        _syncProfileFieldsGridLayout(profileFieldsList);
        if (typeof form._syncNewNameplate === 'function') {
            form._syncNewNameplate();
        }

        refreshPersonalityDisplay();

        const pendingVoiceId = voiceSelect.dataset.userChanged === 'true'
            ? String(voiceSelect._selectedVoiceId ?? form._selectedVoiceId ?? voiceSelect.value ?? '').trim()
            : String(form._selectedVoiceId ?? form._previousVoiceId ?? '').trim();
        form._voicesLoadPromise = refreshVoiceCatalog(pendingVoiceId);
    };
    window.addEventListener('localechange', form._localeChangeHandler);

    form._live2dModel = live2dPath;
    form._modelType = normalizedModelType;
    form._previousLive2dIdleAnimation = String(
        cat?._reserved?.avatar?.live2d?.idle_animation
        || cat?.avatar?.live2d?.idle_animation
        || cat?.live2d_idle_animation
        || ''
    ).trim();

    // 初始化textarea自动调整
    setTimeout(() => {
        form.querySelectorAll('textarea').forEach(ta => _panelAttachTextareaAutoResize(ta));
    }, 100);

    // 为已存在猫娘的表单添加自动保存监听器（新建猫娘不启用，因为尚未创建记录）
    if (!isNew && name) {
        setTimeout(() => {
            form.querySelectorAll('input, textarea').forEach(inp => {
                if (inp.name && inp.name !== 'voice_id') {
                    panelAttachAutoSaveListener(inp, name);
                }
            });
        }, 150);
    }
}

// 档案名输入限制器
function _panelAttachProfileNameLimiter(input) {
    if (!input) return;
    const MAX_LEN = 50;
    let composing = false;
    input.addEventListener('compositionstart', () => { composing = true; });
    input.addEventListener('compositionend', () => {
        composing = false;
        checkLen();
    });
    function checkLen() {
        if (composing) return;
        const fieldRow = input.closest('.field-row');
        if (!fieldRow) return;
        if (input.value.length > MAX_LEN) {
            fieldRow.classList.add('profile-name-too-long');
            let tip = fieldRow.querySelector('.profile-name-too-long-tip');
            if (!tip) {
                tip = document.createElement('span');
                tip.className = 'profile-name-too-long-tip';
                fieldRow.appendChild(tip);
            }
            tip.textContent = (window.t ? window.t('character.profileNameTooLong') : '档案名过长') + ' (' + input.value.length + '/' + MAX_LEN + ')';
        } else {
            fieldRow.classList.remove('profile-name-too-long');
            const tip = fieldRow.querySelector('.profile-name-too-long-tip');
            if (tip) tip.remove();
        }
    }
    input.addEventListener('input', checkLen);
}

// label 设置（支持i18n + 超长title提示）
function _panelSetFieldLabel(labelEl, key) {
    const MAX_LABEL_LEN = 8;
    labelEl.dataset.characterFieldName = key;
    let displayText = key;
    if (window.t && typeof window.t === 'function') {
        const profileLabelKey = 'characterProfile.labels.' + key;
        const translatedProfileLabel = window.t(profileLabelKey);
        if (translatedProfileLabel && translatedProfileLabel !== profileLabelKey) {
            displayText = translatedProfileLabel;
        } else {
            const fieldKey = 'character.field.' + key;
            const translatedFieldLabel = window.t(fieldKey);
            if (translatedFieldLabel && translatedFieldLabel !== fieldKey) {
                displayText = translatedFieldLabel;
            }
        }
    }
    labelEl.textContent = displayText;
    labelEl.removeAttribute('title');
    if (displayText.length > MAX_LABEL_LEN) {
        labelEl.title = displayText;
    }
}

function _panelConfigureFieldEditButton(button) {
    const editText = (window.t && typeof window.t === 'function')
        ? window.t('common.edit')
        : '编辑';
    button.removeAttribute('title');
    button.dataset.i18nAria = 'common.edit';
    button.setAttribute('aria-label', editText);
    button.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="edit" aria-hidden="true"></svg>';
    if (window.NekoIcons) window.NekoIcons.hydrate(button);
}

function _panelCreateFieldEditButton(textareaEl) {
    const editBtn = document.createElement('button');
    editBtn.type = 'button';
    editBtn.className = 'setting-field-edit-btn';
    editBtn.tabIndex = -1;
    _panelConfigureFieldEditButton(editBtn);
    editBtn.addEventListener('mousedown', function (e) {
        e.preventDefault();
    });
    editBtn.addEventListener('click', function () {
        if (!textareaEl || textareaEl.disabled) return;
        textareaEl.focus();
        const len = String(textareaEl.value || '').length;
        if (typeof textareaEl.setSelectionRange === 'function') {
            try { textareaEl.setSelectionRange(len, len); } catch (_) {}
        }
    });
    return editBtn;
}

function _panelConfigureFieldDeleteButton(button) {
    const deleteText = (window.t && typeof window.t === 'function')
        ? window.t('character.deleteField')
        : '删除设定';
    button.removeAttribute('title');
    button.dataset.i18nAria = 'character.deleteField';
    button.setAttribute('aria-label', deleteText);
    button.innerHTML = '<img src="/static/icons/delete.png" alt="" class="delete-icon" aria-hidden="true">';
}

function _panelResizeTextarea(textarea) {
    if (!textarea) return;
    textarea.style.height = 'auto';
    const style = getComputedStyle(textarea);
    const minHeight = parseInt(style.minHeight) || 30;

    // 计算内容高度，考虑 padding 与 border-box 边框
    const paddingTop = parseFloat(style.paddingTop) || 0;
    const paddingBottom = parseFloat(style.paddingBottom) || 0;
    const borderY = style.boxSizing === 'border-box'
        ? ((parseFloat(style.borderTopWidth) || 0) + (parseFloat(style.borderBottomWidth) || 0))
        : 0;

    const scrollHeight = textarea.scrollHeight;
    const contentHeight = scrollHeight - paddingTop - paddingBottom;

    // 三行高度的估算：line-height*3
    const computedLineHeight = parseFloat(style.lineHeight);
    const fontSize = parseFloat(style.fontSize) || 14;
    const lineHeight = isNaN(computedLineHeight) ? fontSize * 1.2 : computedLineHeight;
    const threeLinesHeight = lineHeight * 3;
    const maxContentHeight = threeLinesHeight;
    const newContentHeight = Math.min(maxContentHeight, contentHeight);
    // 超过三行时，输入框的下内边距里照样会画出第四行的上半截：这时下面只留行间那点空
    const bottomRoom = contentHeight > maxContentHeight
        ? Math.min(paddingBottom, Math.max(0, Math.floor((lineHeight - fontSize) / 2)))
        : paddingBottom;
    const newHeight = Math.max(minHeight, Math.ceil(newContentHeight + paddingTop + bottomRoom + borderY));

    textarea.style.height = newHeight + 'px';

    // 根据内容是否超过三行来决定是否显示滚动条
    const fieldRow = textarea.closest('.field-row');
    if (fieldRow) {
        if (contentHeight > maxContentHeight) {
            textarea.style.overflowY = 'auto';
            fieldRow.classList.add('has-scrollbar');
        } else {
            textarea.style.overflowY = 'hidden';
            fieldRow.classList.remove('has-scrollbar');
        }
    }
}

function _panelRequestTextareaAutoResize(textarea) {
    if (!textarea) return;
    _panelResizeTextarea(textarea);
    if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(() => _panelResizeTextarea(textarea));
    } else {
        setTimeout(() => _panelResizeTextarea(textarea), 0);
    }
}

// textarea自动调整高度（匹配原版逻辑：三行最大高度 + scrollbar类切换）
function _panelAttachTextareaAutoResize(textarea) {
    if (!textarea) return;
    if (textarea.dataset.autoResizeAttached) {
        _panelRequestTextareaAutoResize(textarea);
        return;
    }
    textarea.dataset.autoResizeAttached = 'true';

    function resize() {
        _panelRequestTextareaAutoResize(textarea);
    }

    textarea.addEventListener('input', resize);
    textarea.addEventListener('focus', resize);
    resize();
}

function _panelGetNativeVoiceProviderLabel(nativeEntries) {
    if (!Array.isArray(nativeEntries)) return '';
    for (const [, voiceData] of nativeEntries) {
        const provider = voiceData && String(voiceData.provider || '').trim();
        const configuredLabel = voiceData && String(voiceData.provider_label || '').trim();
        // A configured preset is grouped under Custom API while its real
        // provider identity remains available for save and runtime routing.
        // 配置音色展示为“自定义 API”，保存与运行时仍使用真实 provider。
        if (VoiceDisplayUtils.isKnownProvider(configuredLabel, { includeFree: false })) {
            return _panelVoiceProviderShortName(configuredLabel);
        }
        if (provider === 'free') {
            return _panelVoiceI18n('voice.providerFreeApi', 'Free API');
        }
        if (VoiceDisplayUtils.isKnownProvider(provider, { includeFree: false })) {
            return _panelVoiceProviderShortName(provider);
        }
        const label = configuredLabel || provider;
        if (label) return String(label);
    }
    return '';
}

function _panelFormatNativeVoiceGroupLabel(nativeEntries) {
    const providerLabel = _panelGetNativeVoiceProviderLabel(nativeEntries);
    if (providerLabel) {
        return window.t
            ? window.t('character.nativePresetVoices', { provider: providerLabel })
            : providerLabel + ' 原生音色';
    }
    return window.t ? window.t('character.nativePresetVoicesGeneric') : '原生预设音色';
}

function _panelNormalizeVoiceGroupLabel(label) {
    return String(label || '').replace(/^[\s\-—–─]+|[\s\-—–─]+$/g, '').trim();
}

function _panelGetRegisteredVoiceDisplayName(voiceId, voiceData) {
    if (voiceData && typeof voiceData === 'object') {
        const prefix = String(voiceData.prefix || '').trim();
        if (prefix) return prefix;

        const name = String(voiceData.name || '').trim();
        if (name) return name;
    }
    return String(voiceId || '').trim();
}

// ── source-first 选声：把音色按「provider · 来源」分组（声音来源统一架构 §5）──
// 品牌名跨语言通用，用 JS 常量；只有 local（本地 CosyVoice）/ free（免费）与「· 来源」
// 后缀需本地化（voice.provider.* / voice.source.*）。
function _panelVoiceI18n(key, fallback) {
    return VoiceDisplayUtils.t(key, fallback);
}

function _panelVoiceProviderShortName(provider) {
    return VoiceDisplayUtils.providerShortName(provider, {
        freeKey: 'voice.providerFree',
        freeFallback: 'Free',
    });
}

function _panelVoiceSourceLabel(source) {
    const s = String(source || '').trim();
    const map = {
        preset: ['voice.sourcePreset', 'Preset'],
        clone: ['voice.sourceClone', 'Clone'],
        design: ['voice.sourceDesign', 'Voice Design'],
    };
    const entry = map[s];
    return entry ? _panelVoiceI18n(entry[0], entry[1]) : s;
}

function _panelNativeVoiceDisplayName(voiceId, voiceData) {
    return VoiceDisplayUtils.nativeVoiceDisplayName(voiceId, voiceData);
}

// 「<Provider> · <来源>」组标签，如 "ElevenLabs · 克隆" / "Gemini · 预制"
function _panelVoiceSourceGroupLabel(provider, source) {
    return _panelVoiceProviderShortName(provider) + ' · ' + _panelVoiceSourceLabel(source);
}

// 创建音色自定义单选下拉，原生 select 只负责表单值。
function _panelCreateVoiceSelectUi(selectEl) {
    const container = document.createElement('div');
    container.className = 'voice-custom-select';

    const header = document.createElement('button');
    header.type = 'button';
    header.className = 'voice-select-header';
    header.setAttribute('aria-haspopup', 'listbox');
    header.setAttribute('aria-expanded', 'false');

    const selectedText = document.createElement('span');
    selectedText.className = 'voice-select-selected';
    selectedText.textContent = selectEl.options[selectEl.selectedIndex]?.textContent || '';
    header.appendChild(selectedText);

    const options = document.createElement('div');
    options.className = 'voice-select-options';
    options.id = 'voice-select-options-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8);
    options.setAttribute('role', 'listbox');
    header.setAttribute('aria-controls', options.id);

    container.appendChild(header);
    container.appendChild(options);

    let geometryAnimationFrame = null;

    function getItems() {
        return Array.from(options.querySelectorAll('.voice-select-option:not(.disabled)'));
    }

    function updateScrollbarState() {
        requestAnimationFrame(() => {
            options.classList.toggle('has-scrollbar', options.scrollHeight > options.clientHeight);
        });
    }

    function setOptionTabbability(isTabbable) {
        options.querySelectorAll('.voice-select-option').forEach(item => {
            if (item.classList.contains('disabled')) {
                item.setAttribute('tabindex', '-1');
                return;
            }
            item.setAttribute('tabindex', isTabbable ? '0' : '-1');
        });
    }

    function applyDropdownDirection() {
        const maxHeight = 250;
        const gap = 8;
        const headerRect = header.getBoundingClientRect();
        const containerRect = container.getBoundingClientRect();
        const containerScaleY = container.offsetHeight > 0
            ? containerRect.height / container.offsetHeight
            : 1;
        const safeScaleY = Number.isFinite(containerScaleY) && containerScaleY > 0
            ? containerScaleY
            : 1;
        const optionHeight = Math.min(options.scrollHeight || maxHeight, maxHeight) * safeScaleY;
        const visualGap = gap * safeScaleY;
        let visibleTop = 0;
        let visibleBottom = window.innerHeight;

        for (let ancestor = container.parentElement; ancestor; ancestor = ancestor.parentElement) {
            const overflowY = window.getComputedStyle(ancestor).overflowY;
            if (!['auto', 'scroll', 'hidden', 'clip'].includes(overflowY)) continue;
            const ancestorRect = ancestor.getBoundingClientRect();
            const ancestorScaleY = ancestor.offsetHeight > 0
                ? ancestorRect.height / ancestor.offsetHeight
                : safeScaleY;
            const clientTop = ancestorRect.top + ancestor.clientTop * ancestorScaleY;
            visibleTop = Math.max(visibleTop, clientTop);
            visibleBottom = Math.min(
                visibleBottom,
                clientTop + ancestor.clientHeight * ancestorScaleY
            );
        }

        const spaceBelow = Math.max(0, visibleBottom - headerRect.bottom - visualGap);
        const spaceAbove = Math.max(0, headerRect.top - visibleTop - visualGap);
        let placement = 'open-down';
        let computedMaxHeight = maxHeight;

        if (spaceBelow >= optionHeight) {
            placement = 'open-down';
        } else if (spaceAbove >= optionHeight) {
            placement = 'open-up';
        } else if (spaceAbove > spaceBelow) {
            placement = 'open-up';
            computedMaxHeight = Math.floor(spaceAbove / safeScaleY);
        } else {
            computedMaxHeight = Math.floor(spaceBelow / safeScaleY);
        }

        container.classList.toggle('open-up', placement === 'open-up');
        container.classList.toggle('open-down', placement === 'open-down');
        options.style.maxHeight = computedMaxHeight + 'px';
        updateScrollbarState();
    }

    function closeDropdown(restoreFocus = false) {
        const wasActive = container.classList.contains('active');
        stopTransformGeometryTracking();
        container.classList.remove('active', 'open-up', 'open-down');
        header.setAttribute('aria-expanded', 'false');
        setOptionTabbability(false);
        if (restoreFocus && wasActive && header.isConnected) {
            header.focus();
        }
    }

    function openDropdown() {
        if (selectEl.disabled) return;
        document.querySelectorAll('.voice-custom-select.active').forEach(activeSelect => {
            if (activeSelect === container) return;
            activeSelect.classList.remove('active', 'open-up', 'open-down');
            const activeHeader = activeSelect.querySelector('.voice-select-header');
            if (activeHeader) activeHeader.setAttribute('aria-expanded', 'false');
            activeSelect.querySelectorAll('.voice-select-option:not(.disabled)').forEach(item => {
                item.setAttribute('tabindex', '-1');
            });
        });

        container.classList.add('active');
        header.setAttribute('aria-expanded', 'true');
        setOptionTabbability(true);
        applyDropdownDirection();
        startTransformGeometryTracking();

        // 只滚列表自己：scrollIntoView 会带着外面的面板一起滚，把这颗按钮顶出去
        const selectedItem = options.querySelector('.voice-select-option.selected:not(.disabled)');
        if (selectedItem) {
            const item = selectedItem.getBoundingClientRect();
            const list = options.getBoundingClientRect();
            if (item.top < list.top) options.scrollTop -= list.top - item.top;
            else if (item.bottom > list.bottom) options.scrollTop += item.bottom - list.bottom;
        }
    }

    function toggleDropdown() {
        if (selectEl.disabled) return;
        if (container.classList.contains('active')) {
            closeDropdown();
        } else {
            openDropdown();
        }
    }

    function syncSelectionState() {
        const selectedOption = selectEl.options[selectEl.selectedIndex] || selectEl.querySelector('option');
        const displayText = selectedOption ? selectedOption.textContent : '';
        selectedText.textContent = displayText;
        header.title = selectedOption ? (selectedOption.title || displayText) : '';
        container.classList.toggle('has-value', Boolean(selectEl.value));

        // 只高亮第一个值匹配项：海外免费列表里 default(pin) 与 Leda(原生) voice_id
        // 同为 "Leda"（刻意不去重），若按 value 全量比较会多项同时选中。原生
        // <select> 在重复 value 下 selectedIndex 也只落第一个，这里与之对齐。
        let matched = false;
        options.querySelectorAll('.voice-select-option').forEach(item => {
            const isSelected = !matched && item.dataset.value === selectEl.value;
            if (isSelected) matched = true;
            item.classList.toggle('selected', isSelected);
            item.setAttribute('aria-selected', isSelected ? 'true' : 'false');
        });
    }

    let restoreFocusAfterEnable = false;

    function syncDisabledState() {
        const disabled = !!selectEl.disabled;
        header.disabled = disabled;
        header.setAttribute('aria-disabled', disabled ? 'true' : 'false');
        container.classList.toggle('disabled', disabled);
        if (disabled) closeDropdown();
    }

    function setDisabled(disabled) {
        const nextDisabled = !!disabled;
        const wasDisabled = !!selectEl.disabled;
        if (nextDisabled && !wasDisabled) {
            const activeElement = document.activeElement;
            restoreFocusAfterEnable = activeElement === header
                || !!(activeElement && container.contains(activeElement));
        }
        selectEl.disabled = nextDisabled;
        syncDisabledState();
        if (!nextDisabled && wasDisabled) {
            const shouldRestoreFocus = restoreFocusAfterEnable;
            restoreFocusAfterEnable = false;
            if (shouldRestoreFocus && header.isConnected) header.focus();
        }
    }

    let onReselect = null;

    function selectOptionValue(value) {
        if (selectEl.value === value) {
            closeDropdown(true);
            if (typeof onReselect === 'function') onReselect(value);
            return;
        }
        selectEl.value = value;
        selectEl.dispatchEvent(new Event('change', { bubbles: true }));
        closeDropdown(true);
    }

    function focusItemByOffset(currentItem, offset) {
        const items = getItems();
        if (items.length === 0) return;
        const currentIndex = items.indexOf(currentItem);
        const nextIndex = currentIndex >= 0
            ? (currentIndex + offset + items.length) % items.length
            : 0;
        items[nextIndex].focus();
    }

    function appendOptionItem(option) {
        const item = document.createElement('div');
        item.className = 'voice-select-option';
        item.setAttribute('role', 'option');
        item.setAttribute('tabindex', '-1');
        item.dataset.value = option.value;
        item.textContent = option.textContent || option.value;
        item.title = option.title || item.textContent;

        if (option.disabled) {
            item.classList.add('disabled');
            item.setAttribute('aria-disabled', 'true');
        } else {
            item.addEventListener('click', () => selectOptionValue(option.value));
            item.addEventListener('keydown', event => {
                if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault();
                    selectOptionValue(option.value);
                } else if (event.key === 'ArrowDown') {
                    event.preventDefault();
                    focusItemByOffset(item, 1);
                } else if (event.key === 'ArrowUp') {
                    event.preventDefault();
                    focusItemByOffset(item, -1);
                } else if (event.key === 'Escape') {
                    event.preventDefault();
                    closeDropdown(true);
                }
            });
        }

        options.appendChild(item);
    }

    function refresh() {
        options.innerHTML = '';
        Array.from(selectEl.children).forEach(child => {
            if (child.tagName === 'OPTGROUP') {
                const groupOptions = Array.from(child.children).filter(option => option.tagName === 'OPTION');
                if (groupOptions.length > 0) {
                    const groupLabel = document.createElement('div');
                    groupLabel.className = 'voice-select-group-label';
                    const groupLabelText = document.createElement('span');
                    groupLabelText.className = 'voice-select-group-text';
                    groupLabelText.textContent = _panelNormalizeVoiceGroupLabel(child.label);
                    groupLabel.appendChild(groupLabelText);
                    options.appendChild(groupLabel);
                    groupOptions.forEach(appendOptionItem);
                }
            } else if (child.tagName === 'OPTION') {
                appendOptionItem(child);
            }
        });
        syncSelectionState();
        syncDisabledState();
        setOptionTabbability(container.classList.contains('active'));
        updateScrollbarState();
    }

    function handleDocumentClick(event) {
        if (!container.contains(event.target)) {
            closeDropdown();
        }
    }

    function handleDocumentKeydown(event) {
        if (event.key === 'Escape' && container.classList.contains('active')) {
            closeDropdown(true);
        }
    }

    function handleViewportChange(event) {
        if (!container.classList.contains('active') || event?.target === options) return;
        applyDropdownDirection();
    }

    function hasRunningAncestorTransformAnimation() {
        for (let ancestor = container.parentElement; ancestor; ancestor = ancestor.parentElement) {
            if (typeof ancestor.getAnimations !== 'function') continue;
            const hasRunningTransform = ancestor.getAnimations().some(animation => {
                if (!['pending', 'running'].includes(animation.playState)) return false;
                if (animation.transitionProperty === 'transform') return true;
                const keyframes = animation.effect?.getKeyframes?.() || [];
                return keyframes.some(
                    keyframe => Object.prototype.hasOwnProperty.call(keyframe, 'transform')
                );
            });
            if (hasRunningTransform) return true;
        }
        return false;
    }

    function stopTransformGeometryTracking() {
        if (geometryAnimationFrame === null) return;
        cancelAnimationFrame(geometryAnimationFrame);
        geometryAnimationFrame = null;
    }

    function trackTransformGeometry() {
        geometryAnimationFrame = null;
        if (!container.classList.contains('active')) return;
        applyDropdownDirection();
        if (hasRunningAncestorTransformAnimation()) {
            geometryAnimationFrame = requestAnimationFrame(trackTransformGeometry);
        }
    }

    function startTransformGeometryTracking() {
        if (geometryAnimationFrame !== null || !container.classList.contains('active')) return;
        geometryAnimationFrame = requestAnimationFrame(trackTransformGeometry);
    }

    function handleAncestorTransformTransition(event) {
        if (event.propertyName !== 'transform'
            || !(event.target instanceof Element)
            || !event.target.contains(container)) {
            return;
        }
        startTransformGeometryTracking();
    }

    header.addEventListener('click', toggleDropdown);
    header.addEventListener('keydown', event => {
        if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            toggleDropdown();
        } else if (event.key === 'ArrowDown') {
            event.preventDefault();
            if (!container.classList.contains('active')) openDropdown();
            const selectedItem = options.querySelector('.voice-select-option.selected:not(.disabled)');
            (selectedItem || getItems()[0])?.focus();
        }
    });
    selectEl.addEventListener('change', syncSelectionState);
    document.addEventListener('click', handleDocumentClick);
    document.addEventListener('keydown', handleDocumentKeydown);
    document.addEventListener('scroll', handleViewportChange, true);
    document.addEventListener('transitionrun', handleAncestorTransformTransition, true);
    document.addEventListener('transitionend', handleAncestorTransformTransition, true);
    document.addEventListener('transitioncancel', handleAncestorTransformTransition, true);
    window.addEventListener('resize', handleViewportChange);

    refresh();

    return {
        container,
        refresh,
        setDisabled,
        setOnReselect(handler) {
            onReselect = typeof handler === 'function' ? handler : null;
        },
        destroy() {
            closeDropdown();
            onReselect = null;
            selectEl.removeEventListener('change', syncSelectionState);
            document.removeEventListener('click', handleDocumentClick);
            document.removeEventListener('keydown', handleDocumentKeydown);
            document.removeEventListener('scroll', handleViewportChange, true);
            document.removeEventListener('transitionrun', handleAncestorTransformTransition, true);
            document.removeEventListener('transitionend', handleAncestorTransformTransition, true);
            document.removeEventListener('transitioncancel', handleAncestorTransformTransition, true);
            window.removeEventListener('resize', handleViewportChange);
            container.remove();
        }
    };
}

// 加载音色列表（完整复制原版逻辑）
async function _loadPanelVoices(selectEl, currentVoiceId) {
    if (!selectEl) return;
    const GSV_PREFIX = 'gsv:';
    const loadSeq = (selectEl._voiceLoadSeq || 0) + 1;
    selectEl._voiceLoadSeq = loadSeq;
    const isLatestLoad = () => selectEl._voiceLoadSeq === loadSeq;
    const getTargetVoiceId = () => (
        selectEl.dataset?.userChanged === 'true'
            ? String(selectEl._selectedVoiceId ?? selectEl.value ?? '').trim()
            : String(currentVoiceId || '').trim()
    );
    selectEl._voiceCatalogLoaded = false;

    try {
        const response = await fetch('/api/characters/voices');
        if (!isLatestLoad()) return;
        if (!response.ok) {
            console.warn('加载音色列表失败: HTTP', response.status);
        } else {
            const data = await response.json();
            if (!isLatestLoad()) return;

            if (data && data.voices && typeof data.voices === 'object') {
                selectEl._voiceCatalogLoaded = true;
                const targetVoiceId = getTargetVoiceId();
                // 清空现有选项
                while (selectEl.firstChild) selectEl.removeChild(selectEl.firstChild);
                const defaultOption = document.createElement('option');
                defaultOption.value = '';
                defaultOption.dataset.i18n = 'character.voiceNotSet';
                defaultOption.textContent = window.t ? window.t('character.voiceNotSet') : '未指定音色';
                selectEl.appendChild(defaultOption);

                // 置顶音色（海外免费 free_intl：yui + default），紧跟在"未指定音色"之后，
                // 排在列表最上面。展示名按 i18n_key 本地化；Leda 不去重，仍出现在 Gemini
                // 长列表里（default pin 的目标）。
                if (Array.isArray(data.pinned_voices) && data.pinned_voices.length > 0) {
                    data.pinned_voices.forEach(function (pin) {
                        if (!pin || !pin.voice_id) return;
                        const option = document.createElement('option');
                        option.value = pin.voice_id;
                        option.textContent = (window.t && pin.i18n_key)
                            ? window.t(pin.i18n_key)
                            : (pin.prefix || pin.voice_id);
                        option.title = pin.voice_id;
                        if (pin.voice_id === targetVoiceId) option.selected = true;
                        selectEl.appendChild(option);
                    });
                }

                // 注册的音色：按「provider · 来源」分组成 optgroup（source-first，§5）。来源取
                // voiceData.source（design=描述生成 / clone=克隆），缺省按 clone（存量克隆音色没有
                // source 字段）。同 (provider, 来源) 复用同一组；provider 缺失归到「其他 · …」。
                const _cloneGroups = {};
                Object.entries(data.voices).forEach(function ([voiceId, voiceData]) {
                    const provider = (voiceData && voiceData.provider) || '';
                    const source = (voiceData && voiceData.source === 'design') ? 'design' : 'clone';
                    const groupKey = provider + '|' + source;
                    if (!_cloneGroups[groupKey]) {
                        const grp = document.createElement('optgroup');
                        grp.label = _panelNormalizeVoiceGroupLabel(_panelVoiceSourceGroupLabel(provider, source));
                        grp.dataset.voiceSourceGroup = source;
                        _cloneGroups[groupKey] = grp;
                        selectEl.appendChild(grp);
                    }
                    const option = document.createElement('option');
                    option.value = voiceId;
                    // 克隆音色的可读名称存在 prefix 中，不能被角色占用信息或 voice_id 覆盖。
                    option.textContent = _panelGetRegisteredVoiceDisplayName(voiceId, voiceData);
                    option.title = voiceId;
                    if (voiceId === targetVoiceId) option.selected = true;
                    _cloneGroups[groupKey].appendChild(option);
                });

                // 免费预设音色
                if (data.free_voices && Object.keys(data.free_voices).length > 0) {
                    const freeGroup = document.createElement('optgroup');
                    freeGroup.label = _panelNormalizeVoiceGroupLabel(_panelVoiceSourceGroupLabel('free', 'preset'));
                    freeGroup.dataset.voiceSourceGroup = 'preset';
                    Object.entries(data.free_voices).forEach(function ([voiceKey, voiceId]) {
                        const option = document.createElement('option');
                        option.value = voiceId;
                        option.textContent = window.t ? window.t('voice.freeVoice.' + voiceKey) : voiceKey;
                        if (voiceId === targetVoiceId) option.selected = true;
                        freeGroup.appendChild(option);
                    });
                    selectEl.appendChild(freeGroup);
                }

                // 当前 Realtime Provider 的原生音色（由后端按 core_api_type 注入）
                // 去重范围：已注册自定义音色 + 已渲染的免费预设音色 ID，
                // 避免任一冲突时下拉里重复条目和多重 selected 视觉态。
                // 自定义/免费音色优先保留，与 _has_custom_tts 的路由优先级一致。
                if (data.native_voices && Object.keys(data.native_voices).length > 0) {
                    const renderedVoiceIds = new Set();
                    Object.keys(data.voices || {}).forEach(function (id) {
                        renderedVoiceIds.add(String(id).toLowerCase());
                    });
                    if (data.free_voices) {
                        Object.values(data.free_voices).forEach(function (id) {
                            if (id) renderedVoiceIds.add(String(id).toLowerCase());
                        });
                    }
                    const nativeEntries = Object.entries(data.native_voices)
                        .filter(function ([voiceId]) { return !renderedVoiceIds.has(String(voiceId).toLowerCase()); });
                    if (nativeEntries.length > 0) {
                        const nativeGroup = document.createElement('optgroup');
                        // native 预制：「<Provider> · 预制」（provider 取自 voiceData.provider_label/provider）
                        const _nativeProviderLabel = _panelGetNativeVoiceProviderLabel(nativeEntries)
                            || _panelVoiceI18n('voice.providerUnknown', 'Other');
                        nativeGroup.label = _panelNormalizeVoiceGroupLabel(
                            _nativeProviderLabel + ' · ' + _panelVoiceSourceLabel('preset')
                        );
                        nativeGroup.dataset.voiceSourceGroup = 'preset';
                        nativeEntries.forEach(function ([voiceId, voiceData]) {
                            const option = document.createElement('option');
                            option.value = voiceId;
                            option.textContent = _panelNativeVoiceDisplayName(voiceId, voiceData);
                            option.title = voiceId;
                            if (voiceId === targetVoiceId) option.selected = true;
                            nativeGroup.appendChild(option);
                        });
                        selectEl.appendChild(nativeGroup);
                    }
                }

                // 加载 GPT-SoVITS 声音列表
                await _loadPanelGsvVoices(selectEl, targetVoiceId, isLatestLoad);
                if (!isLatestLoad()) return;
            }
        }
    } catch (e) {
        if (!isLatestLoad()) return;
        console.warn('加载音色列表失败:', e);
    }

    if (!isLatestLoad()) return;

    // 保底：currentVoiceId 在任何分支都没渲染时（包括目录请求失败、Gemini 别名、
    // 免费版被过滤掉的 CosyVoice 云端 voice_id、catalog 没暴露的 ID 等），下拉里没匹配项
    // select 会回到首项；下次保存表单会被误判为"已清空"走 unregister_voice 分支，把
    // 用户保存的音色丢掉。给未知值补一条 "(?)" 占位条，保留原值供后端 normalize。
    const finalTargetVoiceId = getTargetVoiceId();
    const hasCurrentVoiceOption = !!(finalTargetVoiceId
        && Array.from(selectEl.options || []).some(opt => opt.value === finalTargetVoiceId));
    if (finalTargetVoiceId && !hasCurrentVoiceOption) {
        const fallbackGroup = document.createElement('optgroup');
        const fallbackLabel = window.t ? window.t('character.savedVoiceFallback') : '当前已保存音色';
        fallbackGroup.label = _panelNormalizeVoiceGroupLabel(fallbackLabel);
        fallbackGroup.dataset.savedVoiceFallbackGroup = 'true';
        const fallbackOption = document.createElement('option');
        fallbackOption.value = finalTargetVoiceId;
        fallbackOption.textContent = finalTargetVoiceId.startsWith(GSV_PREFIX)
            ? finalTargetVoiceId.substring(GSV_PREFIX.length) + ' (?)'
            : finalTargetVoiceId + ' (?)';
        fallbackOption.title = finalTargetVoiceId;
        fallbackOption.selected = true;
        fallbackGroup.appendChild(fallbackOption);
        selectEl.appendChild(fallbackGroup);
        selectEl.value = finalTargetVoiceId;
    } else if (hasCurrentVoiceOption) {
        selectEl.value = finalTargetVoiceId;
    }
}

// GPT-SoVITS 声音列表
async function _loadPanelGsvVoices(selectEl, currentVoiceId, isLatestLoad) {
    const GSV_PREFIX = 'gsv:';
    const isStaleLoad = () => typeof isLatestLoad === 'function' && !isLatestLoad();
    const getEffectiveVoiceId = () => (
        selectEl.dataset?.userChanged === 'true'
            ? String(selectEl._selectedVoiceId ?? selectEl.value ?? '').trim()
            : String(currentVoiceId || '').trim()
    );

    function ensureGsvFallback() {
        if (isStaleLoad()) return;
        const effectiveVoiceId = getEffectiveVoiceId();
        if (!effectiveVoiceId || !effectiveVoiceId.startsWith(GSV_PREFIX)) return;
        if (Array.from(selectEl.options || []).some(opt => opt.value === effectiveVoiceId)) {
            selectEl.value = effectiveVoiceId;
            return;
        }
        let gsvGroup = selectEl.querySelector('optgroup[data-gsv-group="true"]');
        if (!gsvGroup) {
            gsvGroup = document.createElement('optgroup');
            gsvGroup.label = _panelNormalizeVoiceGroupLabel(_panelVoiceSourceGroupLabel('gptsovits', 'clone'));
            gsvGroup.dataset.gsvGroup = 'true';
            gsvGroup.dataset.voiceSourceGroup = 'clone';
            selectEl.appendChild(gsvGroup);
        }
        const fallbackOpt = document.createElement('option');
        fallbackOpt.value = effectiveVoiceId;
        fallbackOpt.textContent = effectiveVoiceId.substring(GSV_PREFIX.length) + ' (?)';
        gsvGroup.appendChild(fallbackOpt);
        selectEl.value = effectiveVoiceId;
    }

    // GSV 不可用时把后端给的 code 翻成一行人话塞到下拉里——以前是静默丢，
    // 用户连"为啥没出现"都看不到，只能猜是 server 没起还是开关没勾。
    const _gsvT = (key, fallback) => (window.t && typeof window.t === 'function' && window.t(key)) || fallback;

    function _appendGsvDiagnosticOption(message) {
        if (isStaleLoad()) return;
        const diagGroup = document.createElement('optgroup');
        diagGroup.label = '── GPT-SoVITS ──';
        diagGroup.dataset.gsvDiagGroup = 'true';
        const diagOpt = document.createElement('option');
        diagOpt.value = '';
        diagOpt.disabled = true;
        diagOpt.textContent = message;
        diagGroup.appendChild(diagOpt);
        selectEl.appendChild(diagGroup);
    }

    function _diagnoseFailure(result, status) {
        const code = result && result.code;
        if (code === 'GPTSOVITS_NOT_ENABLED') {
            return _gsvT('character.gsvDiagNotEnabled', 'GPT-SoVITS 未启用 (请在 API 设置勾选)');
        }
        if (code === 'CUSTOM_API_NOT_ENABLED') {
            return _gsvT('character.gsvDiagUrlMissing', 'GPT-SoVITS URL 未配置 (请在 API 设置填写)');
        }
        if (code === 'TTS_CUSTOM_URL_NOT_CONFIGURED') {
            return _gsvT('character.gsvDiagUrlInvalid', 'GPT-SoVITS URL 未配置或不是 http(s)');
        }
        if (code === 'TTS_CUSTOM_URL_LOCALHOST_ONLY') {
            return _gsvT('character.gsvDiagUrlLocalhostOnly', 'GPT-SoVITS URL 必须是 localhost');
        }
        if (status === 502 || (result && /连接 GPT-SoVITS API 失败/.test(result.error || ''))) {
            return _gsvT('character.gsvDiagUnreachable', 'GPT-SoVITS server 未运行或不可达');
        }
        const base = _gsvT('character.gsvDiagLoadFailed', 'GPT-SoVITS 加载失败');
        return base + (result && result.error ? ': ' + result.error : '');
    }

    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 3000);

    try {
        const resp = await fetch('/api/characters/custom_tts_voices?provider=gptsovits', { signal: controller.signal });
        clearTimeout(timeoutId);
        if (isStaleLoad()) return;
        // 网关/反代可能返回 HTML 或空体，resp.json() 抛错会把 "Unexpected token <"
        // 这种技术细节经 catch 暴露给用户，这里兜底成空对象走正常诊断分支。
        const result = await resp.json().catch(() => ({}));
        if (isStaleLoad()) return;
        const effectiveVoiceId = getEffectiveVoiceId();
        if (result.success && Array.isArray(result.voices) && result.voices.length > 0) {
            const gsvGroup = document.createElement('optgroup');
            gsvGroup.label = _panelNormalizeVoiceGroupLabel(_panelVoiceSourceGroupLabel('gptsovits', 'clone'));
            gsvGroup.dataset.gsvGroup = 'true';
            gsvGroup.dataset.voiceSourceGroup = 'clone';
            result.voices.forEach(function (v) {
                const option = document.createElement('option');
                option.value = v.voice_id;
                option.textContent = v.name + (v.version ? ' (' + v.version + ')' : '');
                if (v.description) option.title = v.description;
                if (v.voice_id === effectiveVoiceId) option.selected = true;
                gsvGroup.appendChild(option);
            });
            selectEl.appendChild(gsvGroup);
            if (effectiveVoiceId && effectiveVoiceId.startsWith(GSV_PREFIX)
                    && !Array.from(selectEl.options || []).some(opt => opt.value === effectiveVoiceId)) {
                const fallbackOpt = document.createElement('option');
                fallbackOpt.value = effectiveVoiceId;
                fallbackOpt.textContent = effectiveVoiceId.substring(GSV_PREFIX.length) + ' (?)';
                gsvGroup.appendChild(fallbackOpt);
            }
            if (effectiveVoiceId && effectiveVoiceId.startsWith(GSV_PREFIX)) {
                selectEl.value = effectiveVoiceId;
            }
        } else if (result && result.success && Array.isArray(result.voices) && result.voices.length === 0) {
            _appendGsvDiagnosticOption(_gsvT('character.gsvDiagEmpty', 'GPT-SoVITS server 没有任何声音 (空列表)'));
        } else {
            _appendGsvDiagnosticOption(_diagnoseFailure(result, resp.status));
        }
        ensureGsvFallback();
    } catch (e) {
        clearTimeout(timeoutId);
        if (isStaleLoad()) return;
        console.debug('GPT-SoVITS voices not available:', e.message);
        if (e.name === 'AbortError') {
            _appendGsvDiagnosticOption(_gsvT('character.gsvDiagTimeout', 'GPT-SoVITS server 响应超时 (>3s)'));
        } else {
            const base = _gsvT('character.gsvDiagLoadFailed', 'GPT-SoVITS 加载失败');
            _appendGsvDiagnosticOption(base + (e && e.message ? ': ' + e.message : ''));
        }
        ensureGsvFallback();
    }
}

// 角色名 → 这张卡在本页发出过的所有保存都有结果。新建的卡还没有名字，不记。
// 有了结果也留着：存过以后列表里那份只是推测，再打开这张卡、或点取消，都要以后端存着的为准
const _catgirlSaves = new Map();

function trackCatgirlSave(name, saving) {
    if (!name) return saving;
    _catgirlSaves.set(name, Promise.allSettled([_catgirlSaves.get(name), saving]));
    return saving;
}

/** 等这张卡排着的保存都有结果，等的时候又排进来的也一起等 */
async function catgirlSavesSettled(name) {
    let waited;
    while (waited !== _catgirlSaves.get(name)) {
        waited = _catgirlSaves.get(name);
        await waited;
    }
}

/** 重读这张卡在后端存着的内容 */
async function loadStoredCatgirl(name) {
    try {
        const resp = await fetch('/api/characters', { cache: 'no-store' });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        return (await resp.json())['猫娘']?.[name];
    } catch (e) {
        console.error('重读角色卡失败:', e);
        return null;
    }
}

function listedCatgirl(name) {
    return window.characterCards?.find?.(card => card?.originalName === name)?.rawData;
}

/**
 * 锁住表单，等这张卡的保存都有了结果，再按后端存着的内容换一张新表单。
 * 没有存过东西就不用重读；读不到，或同名的已经是另一张卡，就用手上的
 */
function reloadCatgirlForm(form, name, opened) {
    const identityOf = card => catgirlDeleteIdentity(card?._reserved);
    const isOpenedCard = card => {
        const [before, now] = [identityOf(opened), identityOf(card)];
        return card && before?.expected_character_uid === now?.expected_character_uid
            && before?.expected_character_id === now?.expected_character_id;
    };
    form.inert = true;
    form._reloading = (async () => {
        let card = opened;
        if (_catgirlSaves.has(name)) {
            await catgirlSavesSettled(name);
            const stored = await loadStoredCatgirl(name);
            card = [stored, listedCatgirl(name)].find(isOpenedCard) || opened;
        }
        if (form._cardPanelClosed) return;
        try {
            if (card !== opened) {
                // 面板显示的换成了现在这一版，删除和之后的保存也跟着认这一版
                const selection = form.closest('.catgirl-panel-wrapper')
                    ?.querySelector('.card-panel-actions .delete-btn')?._deleteSelection;
                if (selection?.name === name) selection.expected = identityOf(card);
                syncCharacterCardCache(name, card);
            }
            buildCatgirlDetailForm(name, card, false, form.parentNode);
        } catch (e) {
            console.error('恢复猫娘数据失败:', e);
            closeCatgirlPanel();
        }
    })();
}

async function rebuildSavedCatgirlPanel(form, catgirlName) {
    const container = form?.parentNode;
    if (!container || !catgirlName) return;
    try {
        // 读不到就用刚存下、已经放进列表的那份，不能给一张空表单，不然下次保存会把内容清掉
        const rawData = await loadStoredCatgirl(catgirlName) || listedCatgirl(catgirlName) || {};
        const wrapper = container.closest('.catgirl-panel-wrapper');
        // 新建→已创建 原地切换：跟 openCatgirlPanel 那条路径对偶，给 wrapper 也补上
        // dataset.catgirlName，否则 _refreshOpenCatgirlPanelActions 找不到面板对应的角色名、
        // 切角色后这个 panel 的按钮态不会被刷新。catgirlName 在函数顶部已 guard 过。
        if (wrapper) {
            wrapper.dataset.catgirlName = catgirlName;
        }
        const leftSection = wrapper?.querySelector('.catgirl-panel-left');
        const metaBlock = leftSection?.querySelector('#card-meta-block');
        if (metaBlock && typeof renderCardMetaBlock === 'function') {
            renderCardMetaBlock(metaBlock, catgirlName, false, rawData);
        }
        if (leftSection) {
            leftSection.querySelector('.card-panel-actions')?.remove();
            leftSection.appendChild(buildCreatedCatgirlPanelActions(catgirlName, rawData));
        }
        buildCatgirlDetailForm(catgirlName, rawData, false, container);
    } catch (e) {
        console.warn('[角色面板] 切换到已创建角色状态失败:', e);
    }
}

async function saveCatgirlFromPanel(form, originalName, isNew, options = {}) {
    // 返回 true 表示真正落库成功；false 表示任一失败/早退分支（重复提交、
    // 校验失败、HTTP 错、success:false）。调用方（如 card-assist 的"应用并保存"）
    // 依赖这个返回值决定是否关闭面板/弹成功提示，否则会出现保存失败但 UI 报成功的假象。
    // 点了取消的表单（inert）马上会换成新的，不能再从它保存。
    if (form.dataset.submitting === 'true' || form._creatingTemporary || form.inert) {
        console.log('表单正在提交中，忽略重复提交');
        return false;
    }
    form.dataset.submitting = 'true';
    // 没存上、或只存上一部分时怎么告诉用户。这一页的 showMessage 会丢掉这些，所以弹窗；
    // 猫猫辅助生成自己写在聊天里，写了就返回真值，不再弹。弹窗不等人点掉，免得表单一直算在提交中
    const tellProblem = message => {
        if (options.tellProblem?.(message)) return;
        tellCardSaveProblem(originalName || form.querySelector('input[name="档案名"]')?.value.trim(), message);
    };
    const pendingCreation = form._autoCreated;
    // Save grants only the choice visible at this click, before any async form work.
    // A disabled/loading preference stays unknown; a late load cannot authorize history.
    const syncChoice = form.querySelector('[name="chat_sync_enabled"]');
    const syncEnabledAtSaveStart = syncChoice && !syncChoice.disabled ? syncChoice.checked : undefined;

    try {
        // 等待音色加载完成（含等待期间由 localechange 触发的最新刷新）
        while (form._voicesLoadPromise) {
            const activeVoicesLoad = form._voicesLoadPromise;
            await activeVoicesLoad;
            if (form._voicesLoadPromise === activeVoicesLoad) {
                break;
            }
        }

        // 收集表单数据
        const nameInput = form.querySelector('input[name="档案名"]');
        if (!nameInput || !nameInput.value.trim()) {
            await showAlertDialog(window.t ? window.t('character.profileNameRequired') : '请输入档案名', { type: 'warning' });
            return false;
        }
        const shouldUseStrictProfileNameRule = isNew || !nameInput.readOnly;
        if (shouldUseStrictProfileNameRule && !(await ensureValidCharacterProfileName(nameInput.value, nameInput))) {
            return false;
        }
        if (!shouldUseStrictProfileNameRule && !(await ensureSafeExistingCharacterPathName(nameInput.value, nameInput))) {
            return false;
        }

        const voiceSelect = form.querySelector('select[name="voice_id"]');
        const canUnregisterVoice = !!(voiceSelect && voiceSelect.dataset?.userChanged === 'true');
        const selectedVoiceId = canUnregisterVoice
            ? String(voiceSelect._selectedVoiceId ?? form._selectedVoiceId ?? voiceSelect.value ?? '').trim()
            : String(voiceSelect?.value || form._selectedVoiceId || '').trim();
        const previousVoiceId = form._previousVoiceId || '';
        const { data, duplicateKey, fieldOrder } = collectCharacterFields(form, {
            // 旧档案的原名可能带空格。更新和后续单独保存必须使用同一个名册键。
            baseData: { '档案名': isNew || pendingCreation ? nameInput.value.trim() : originalName },
            excludeFieldNames: ['档案名', 'voice_id', 'chat_sync_enabled'],
        });
        if (duplicateKey) {
            tellProblem(window.t ? window.t('character.fieldExists') : '该设定已存在');
            return false;
        }
        attachCharacterFieldOrderPayload(data, fieldOrder);

        // 助手保存后留在当前面板，但临时卡仍必须按最初的创建回执更新。
        const shouldSelectAfterSave = !!isNew;
        const profileName = data['档案名'];
        let temporary = form._autoCreated;
        if (!isNew && (temporary !== pendingCreation || (temporary
                ? temporary.name !== profileName
                : !originalName || form._isNew))) {
            tellProblem(catgirlDeleteTargetChangedMessage());
            return false;
        }
        if (isNew && temporary?.name !== profileName) {
            // Editing the name and changing it back must not turn a failed
            // cleanup into a POST that silently creates another copy.
            const matching = [...(form._temporaryCatgirls || [])].filter(item => item.name === profileName);
            if (matching.length > 1) {
                tellProblem(catgirlDeleteTargetChangedMessage());
                return false;
            }
            temporary = matching[0];
        }
        const effectiveIsNew = isNew && !temporary;
        let url = '/api/characters/catgirl';
        if (temporary) {
            if (temporary.deleting || temporary.targetUnavailable || !catgirlDeleteIdentity({ character_uid: temporary.uid })) {
                tellProblem(catgirlDeleteTargetChangedMessage());
                return false;
            }
            url += '/' + encodeURIComponent(temporary.name) + '/profile/checked?expected_character_uid='
                + encodeURIComponent(temporary.uid);
        } else if (!isNew) {
            url += '/' + encodeURIComponent(originalName);
        }
        const body = JSON.stringify(data);
        form._submittedFields = { ...data };
        const panelSave = trackCatgirlPanelSave(form, isNew || temporary ? null : originalName);
        // The backend persists the profile before refreshing its runtime.
        // A lost response or a failed refresh cannot authorize deleting it.
        const earlierSaveUncertain = temporary?.saveUnconfirmed;
        if (temporary) temporary.saveUnconfirmed = true;
        const response = await fetch(url, {
            method: effectiveIsNew ? 'POST' : 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body
        });

        if (!response.ok) {
            const errorText = await response.text();
            let errorJson;
            try {
                errorJson = JSON.parse(errorText);
            } catch (e) { /* keep the original text */ }
            if (temporary && isTemporaryCatgirlTargetUnavailable(response.status, errorJson)) {
                temporary.targetUnavailable = true;
                tellProblem(catgirlDeleteTargetChangedMessage());
                return false;
            }
            // Only an explicit pre-write rejection resolves this attempt.
            // It cannot resolve an earlier PUT whose response was lost.
            if (temporary && !earlierSaveUncertain && response.status === 400 && errorJson?.success === false) {
                temporary.saveUnconfirmed = false;
            }
            const errorMessage = characterApiErrorMessage(errorJson, errorText);
            tellProblem(window.t ? window.t('character.saveFailedWithError', { error: errorMessage }) : '保存失败: ' + errorMessage);
            return false;
        }

        const result = await response.json();
        if (result?.success === false || (temporary && result?.success !== true)) {
            const reason = result?.success === false ? characterApiErrorMessage(result, '') : '';
            tellProblem(reason
                ? (window.t ? window.t('character.saveFailedWithError', { error: reason }) : '保存失败: ' + reason)
                : (window.t ? window.t('character.saveFailed') : '保存失败'));
            return false;
        }
        // 只保留本次实际提交的临时卡，其他改名留下的回执仍按各自的窗口归属收尾。
        if (temporary) {
            form._temporaryCatgirls.delete(temporary);
            if (form._autoCreated === temporary) form._autoCreated = null;
        }
        const savedCatgirlName = effectiveIsNew ? String(result.character_name || profileName).trim() : profileName;
        panelSave.accept(result);
        if (savedCatgirlName && savedCatgirlName !== data['档案名']) {
            data['档案名'] = savedCatgirlName;
            if (nameInput) nameInput.value = savedCatgirlName;
        }
        const localRawData = buildLocalCatgirlRawData(savedCatgirlName, data, fieldOrder);
        if (isNew || temporary) {
            const uid = effectiveIsNew ? result.character_uid : temporary.uid;
            if (uid) {
                localRawData._reserved = { ...localRawData._reserved, character_uid: uid };
            }
        }
        let savedVoiceIdForLocalRawData = null;
        let savedRawDataForCache = localRawData;
        // 资料存上了、但别的没跟上的地方，最后合在一起说
        const partialProblems = [];
        panelSave.publish(savedCatgirlName, localRawData, { render: !shouldSelectAfterSave });
        if (form._temporaryCatgirls?.size) await rollbackAutoCreatedCatgirl(form);

        // voice_id 通过专用接口更新
        if (selectedVoiceId !== previousVoiceId) {
            if (selectedVoiceId) {
                const voiceSwitchOpId = createVoiceConfigSwitchOpId(savedCatgirlName);
                notifyVoiceConfigSwitching(savedCatgirlName, true, voiceSwitchOpId);
                try {
                    const voiceResp = await fetch('/api/characters/catgirl/voice_id/' + encodeURIComponent(savedCatgirlName), {
                        method: 'PUT',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ voice_id: selectedVoiceId })
                    });
                    const voiceResult = await voiceResp.json().catch(() => ({}));
                    // 留 console 痕迹：toast 一闪而过看不清，这里把 PUT 的完整 status/payload
                    // 持久打到 console，遇到 "保存后再打开 voice 又没了" 这类问题能直接定位
                    // 是 PUT 被拒、还是后续 cleanup_invalid_voice_ids 把它清掉了。
                    console.log(
                        '[character voice PUT]',
                        'name=', savedCatgirlName,
                        'voice_id=', selectedVoiceId,
                        'status=', voiceResp.status,
                        'response=', voiceResult,
                    );
                    if (!voiceResp.ok || voiceResult.success === false) {
                        const detail = (voiceResult && voiceResult.error) || (voiceResp.status + ' ' + voiceResp.statusText);
                        // available_voices 直接打出来，方便看到 backend 当前认到的合法音色
                        if (voiceResult && Array.isArray(voiceResult.available_voices)) {
                            console.warn('[character voice PUT] backend 当前合法音色:', voiceResult.available_voices);
                        }
                        partialProblems.push(
                            window.t ? window.t('character.partialSaveVoiceFailed', { error: detail }) : '角色已保存，但音色更新失败: ' + detail
                        );
                    } else {
                        panelSave.accept(voiceResult);
                        savedVoiceIdForLocalRawData = selectedVoiceId;
                        applyLocalVoiceIdToRawData(localRawData, savedVoiceIdForLocalRawData);
                    }
                } catch (voiceErr) {
                    partialProblems.push(
                        window.t ? window.t('character.partialSaveVoiceFailed', { error: voiceErr.message || String(voiceErr) }) : '角色已保存，但音色更新失败: ' + (voiceErr.message || String(voiceErr))
                    );
                } finally {
                    notifyVoiceConfigSwitching(savedCatgirlName, false, voiceSwitchOpId);
                }
            } else if (previousVoiceId && canUnregisterVoice) {
                const voiceSwitchOpId = createVoiceConfigSwitchOpId(savedCatgirlName);
                notifyVoiceConfigSwitching(savedCatgirlName, true, voiceSwitchOpId);
                try {
                    const clearResp = await fetch('/api/characters/catgirl/' + encodeURIComponent(savedCatgirlName) + '/unregister_voice', {
                        method: 'POST'
                    });
                    const clearResult = await clearResp.json().catch(() => ({}));
                    if (!clearResp.ok || clearResult.success === false) {
                        const detail = (clearResult && clearResult.error) || (clearResp.status + ' ' + clearResp.statusText);
                        partialProblems.push(
                            window.t ? window.t('character.partialSaveVoiceFailed', { error: detail }) : '角色已保存，但音色更新失败: ' + detail
                        );
                    } else {
                        panelSave.accept(clearResult);
                        savedVoiceIdForLocalRawData = '';
                        applyLocalVoiceIdToRawData(localRawData, savedVoiceIdForLocalRawData);
                    }
                } catch (clearErr) {
                    partialProblems.push(
                        window.t ? window.t('character.partialSaveVoiceFailed', { error: clearErr.message || String(clearErr) }) : '角色已保存，但音色更新失败: ' + (clearErr.message || String(clearErr))
                    );
                } finally {
                    notifyVoiceConfigSwitching(savedCatgirlName, false, voiceSwitchOpId);
                }
            }
        }

        // 只保存 Live2D 待机动作。角色资料保存不负责模型绑定；这里的表单快照可能已经过期，
        // 不能把 form._live2dModel 一并写回，否则辅助生成自动保存会恢复旧模型。
        if (!isNew && form._modelType === 'live2d' && form._live2dModel) {
            const motionSelect = (typeof document !== 'undefined' && typeof document.getElementById === 'function')
                ? document.getElementById('preview-motion-select')
                : null;
            const hasReadyMotionSelect = !!(
                motionSelect
                && !motionSelect.disabled
                && motionSelect.options
                && motionSelect.options.length > 0
            );
            if (hasReadyMotionSelect) {
                const idleAnimation = motionSelect.value || '';
                const previousIdleAnimation = String(form._previousLive2dIdleAnimation || '').trim();
                const previousIdleBaseName = previousIdleAnimation
                    ? previousIdleAnimation.split('/').pop()
                    : '';
                const motionUserChanged = motionSelect.dataset?.userChanged === 'true';
                const savedIdleMotionUnresolved = motionSelect.dataset?.savedIdleMotionUnresolved === 'true';
                const selectedMotionOption = (motionSelect.options
                    && motionSelect.selectedIndex >= 0
                    && motionSelect.options[motionSelect.selectedIndex])
                    || Array.from(motionSelect.options || []).find(opt => opt && opt.value === idleAnimation);
                const isUnresolvedPlaceholderSelected = !!(
                    selectedMotionOption && selectedMotionOption.dataset?.unresolvedSavedIdle === 'true'
                );
                const hasSavedMotionInOptions = !!(previousIdleAnimation && Array.from(motionSelect.options || []).some(opt => {
                    if (opt?.dataset?.unresolvedSavedIdle === 'true') {
                        return false;
                    }
                    const optVal = String(opt?.value || '');
                    return optVal === previousIdleAnimation
                        || (previousIdleBaseName && optVal.split('/').pop() === previousIdleBaseName);
                }));
                const shouldSkipUnresolvedIdleClear = isUnresolvedPlaceholderSelected
                    || (!idleAnimation
                        && !!previousIdleAnimation
                        && !motionUserChanged
                        && (savedIdleMotionUnresolved || !hasSavedMotionInOptions));
                if (!shouldSkipUnresolvedIdleClear) {
                    try {
                        const l2dResp = await fetch('/api/characters/catgirl/l2d/' + encodeURIComponent(savedCatgirlName), {
                            method: 'PUT',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({
                                live2d_idle_animation: idleAnimation
                            })
                        });
                        const l2dResult = await l2dResp.json().catch(() => ({}));
                        if (!l2dResp.ok || l2dResult.success === false) {
                            throw new Error(l2dResult.error || (l2dResp.status + ' ' + l2dResp.statusText));
                        }
                        panelSave.accept(l2dResult);
                        // 等的时候又换了一个的话，新选的还没存
                        if ((motionSelect.value || '') === idleAnimation) motionSelect.dataset.userChanged = 'false';
                    } catch (l2dErr) {
                        console.warn('[saveCatgirlFromPanel] 保存待机动作失败:', l2dErr);
                        // 没动过动作的话，存着的还是原来那个，不用打扰
                        if (motionUserChanged) {
                            const detail = l2dErr.message || String(l2dErr);
                            partialProblems.push(
                                window.t ? window.t('character.partialSaveMotionFailed', { error: detail }) : '角色已保存，但待机动作保存失败: ' + detail
                            );
                        }
                    }
                }
            }
        }

        let selectedAfterSave = !shouldSelectAfterSave;
        if (shouldSelectAfterSave) {
            try {
                selectedAfterSave = await applyCurrentCatgirlSelection(savedCatgirlName, { showError: false });
                if (!selectedAfterSave) {
                    partialProblems.push(window.t ? window.t('character.switchFailed') : '切换失败');
                }
            } catch (switchError) {
                console.warn('[角色面板] 新建角色已保存，但自动切换当前角色失败:', switchError);
                partialProblems.push(window.t ? window.t('character.switchError') : '切换猫娘时发生错误');
            }
        }
        if (partialProblems.length) tellProblem(partialProblems.join('\n'));

        if (result.recovery_backup_cleanup_failed) {
            // Show the warning before refresh requests can stall, without waiting for dismissal.
            void showAlertDialog(
                window.t ? window.t('memory.recoveryBackupCleanupFailed') : '对话已清空，但恢复副本未能全部清理。',
                { type: 'warning' }
            );
        } else if (!shouldSelectAfterSave || selectedAfterSave) {
            showMessage(isNew
                ? (window.t ? window.t('character.newCatgirlSuccess') : '新猫娘创建成功')
                : (window.t ? window.t('character.saveSuccess') : '保存成功'), 'success');
        }
        // Persist this click's consent before rebuilding the form: its switch
        // immediately reads the saved choice and must not reload the old value.
        if (window.nekoCharacterProfileSync) {
            await window.nekoCharacterProfileSync.afterCardSave(savedCatgirlName, syncEnabledAtSaveStart);
        }
        if (isNew) {
            const catgirlName = savedCatgirlName;
            const hasCardFace = window._cardFaceNames && window._cardFaceNames.has(catgirlName);
            if (!hasCardFace) {
                const makerParams = new URLSearchParams({
                    name: catgirlName,
                    mode: 'maker',
                    fallback_default_on_close: '1'
                });
                const makerUrl = `/card_maker?${makerParams.toString()}`;
                const makerWindow = openManagedPopup(
                    makerUrl,
                    CHARACTER_MANAGER_CARD_MAKER_WINDOW_NAME,
                    'width=1200,height=800'
                );
                if (!makerWindow) {
                    await showAlertDialog(window.t ? window.t('character.cardMakerPopupBlocked') : '卡面制作页面未能自动打开，请允许浏览器弹窗后重试，或点击卡面区域手动打开。', { type: 'warning' });
                    await rebuildSavedCatgirlPanel(form, catgirlName);
                } else {
                    closeCatgirlPanel();
                }
            } else {
                closeCatgirlPanel();
            }
        } else {
            const container = form.parentNode;
            const saveBtn = form.querySelector('#save-button');
            const cancelBtn = form.querySelector('#cancel-button');
            if (saveBtn) saveBtn.style.display = 'none';
            if (cancelBtn) cancelBtn.style.display = 'none';
            try {
                const freshData = await loadCharacterData();
                const freshRawData = freshData && freshData['猫娘'] && freshData['猫娘'][savedCatgirlName]
                    ? freshData['猫娘'][savedCatgirlName]
                    : {};
                if (panelSave.matches(freshRawData)) {
                    savedRawDataForCache = mergeFreshCatgirlRawDataWithLocal(freshRawData, localRawData);
                }
                if (savedVoiceIdForLocalRawData !== null) {
                    applyLocalVoiceIdToRawData(savedRawDataForCache, savedVoiceIdForLocalRawData);
                }
                setLocalRawDataFieldOrder(savedRawDataForCache, fieldOrder);
                panelSave.publish(savedCatgirlName, savedRawDataForCache);
                buildCatgirlDetailForm(savedCatgirlName, savedRawDataForCache, false, container);
            } catch (e) {
                console.error('重新加载猫娘数据失败:', e);
                if (savedVoiceIdForLocalRawData !== null) {
                    applyLocalVoiceIdToRawData(localRawData, savedVoiceIdForLocalRawData);
                }
                buildCatgirlDetailForm(savedCatgirlName, localRawData, false, container);
            }
        }
        await loadCharacterCards();
        setLocalRawDataFieldOrder(savedRawDataForCache, fieldOrder);
        panelSave.publish(savedCatgirlName, savedRawDataForCache);
        return true;
    } catch (error) {
        console.error('保存猫娘失败:', error);
        const errorMessage = error.message || String(error);
        tellProblem(window.t ? window.t('character.saveError', { error: errorMessage }) : '保存时发生错误: ' + errorMessage);
        return false;
    } finally {
        form.dataset.submitting = 'false';
        if (form._cardPanelClosed) await rollbackAutoCreatedCatgirl(form);
    }
}

function trackCatgirlPanelSave(form, name) {
    // 使用打开面板时选中的身份，不能按名从刚刷新的列表领取同名新卡的版本。
    const panel = form.closest?.('.catgirl-panel-wrapper');
    const selection = panel?.querySelector('.card-panel-actions .delete-btn')?._deleteSelection;
    let expected = name && selection?.name === name ? selection.expected : null;
    const previous = new Set();

    function matches(rawData) {
        if (!expected?.expected_character_id) return true;
        const candidate = catgirlDeleteIdentity(rawData?._reserved);
        return candidate?.expected_character_id === expected.expected_character_id
            && (candidate.expected_character_revision === expected.expected_character_revision
                || previous.has(candidate.expected_character_revision));
    }

    function accept(result) {
        const snapshot = result?.delete_snapshot;
        if (result?.success !== true || !expected?.expected_character_id) return;
        // 同一面板可能已经收到前一笔失焦保存的回执。只允许从该面板确认的版本继续。
        const current = form._cardPanelClosed ? expected : selection.expected;
        if (snapshot?.previous_revision !== current.expected_character_revision) return;
        const next = catgirlDeleteIdentity(snapshot);
        if (next?.expected_character_id !== expected.expected_character_id) return;
        previous.add(current.expected_character_revision);
        if (!form._cardPanelClosed) selection.expected = next;
        expected = next;
    }

    function publish(savedName, rawData, options) {
        // 列表刷新可能落后于回执，也可能已经加载了同名新卡。只更新本次写入涉及的版本。
        if (expected?.expected_character_id) {
            const cached = window.characterCards?.find?.(card => card?.originalName === name);
            if (savedName !== name || !matches(cached?.rawData) || !matches(rawData)) return;
            rawData._reserved = { ...rawData._reserved, delete_revision: expected.expected_character_revision };
        }
        syncCharacterCardCache(savedName, rawData, options);
    }

    return { accept, matches, publish };
}

async function ensureCanModifyCardsOutsideVoiceMode() {
    // 检查语音状态 - 先获取权威当前角色，再检查语音模式
    // cache: 'no-store' 防止浏览器/WebView 复用旧响应导致语音保护 fail-open
    try {
        const currentResp = await fetch('/api/characters/current_catgirl', { cache: 'no-store' });
        if (!currentResp.ok) {
            throw new Error(`current_catgirl request failed: ${currentResp.status}`);
        }
        const currentData = await currentResp.json();
        const currentCatgirl = currentData.current_catgirl || '';

        if (currentCatgirl) {
            if (isUnsafeCharacterPathSegment(currentCatgirl)) {
                console.warn('[CharacterCardManager] 当前角色名不能安全放进 URL path，跳过语音状态检查以允许救援切换:', currentCatgirl);
                return {
                    ok: true,
                    currentCatgirl,
                    switchRevision: currentData.switch_revision,
                    skippedVoiceCheckForInvalidName: true
                };
            }
            const voiceResp = await fetch(
                `/api/characters/catgirl/${encodeURIComponent(currentCatgirl)}/voice_mode_status`,
                { cache: 'no-store' }
            );
            if (!voiceResp.ok) {
                throw new Error(`voice_mode_status request failed: ${voiceResp.status}`);
            }
            const voiceData = await voiceResp.json();
            if (voiceData && voiceData.invalid_name) {
                console.warn('[CharacterCardManager] 当前角色名已被后端标记为非法，跳过语音状态检查以允许救援切换:', currentCatgirl);
                return {
                    ok: true,
                    currentCatgirl,
                    switchRevision: currentData.switch_revision,
                    skippedVoiceCheckForInvalidName: true
                };
            }
            if (voiceData.is_voice_mode) {
                const msg = window.t ? window.t('character.cannotModifyInVoiceMode') : '语音状态下无法切换或删除角色卡，请先关闭语音控制';
                showMessage(msg, 'error', 6000);
                await showAlertDialog(msg, { type: 'error' });
                return { ok: false };
            }
        }
        return { ok: true, currentCatgirl, switchRevision: currentData.switch_revision };
    } catch (error) {
        console.error('检查语音模式状态失败:', error);
        const msg = window.t ? window.t('character.voiceModeCheckFailed') : '检查语音模式状态失败，请稍后重试';
        showMessage(msg, 'error', 6000);
        await showAlertDialog(msg, { type: 'error' });
        return { ok: false };
    }
}

function isUnsafeCharacterPathSegment(name) {
    const value = String(name || '').trim();
    return !value
        || value === '.'
        || value === '..'
        || value.endsWith('.')
        || value.includes('..')
        || value.includes('/')
        || value.includes('\\')
        || /[\u0000-\u001F\u007F]/.test(value);
}

// 跨窗口通知主窗口（index.html / chat.html）热切换角色
// 后端的 WebSocket 通知只会送到已有活跃 session 的连接；用户从角色管理页直接切角色时，
// 主窗口未必握着 session（比如还没点过开始），WebSocket 路径会沉默。BroadcastChannel
// 兜底覆盖这一情况，且对端 handleCatgirlSwitch 自带 isSwitchingCatgirl/同名跳过的去重。
let _nekoPageChannelForCharaSwitch = null;
let _workshopCrossWindowRetrySeq = 0;
const _WORKSHOP_CROSS_WINDOW_RETRY_TIMEOUT_MS = 60000;

function _clearPendingCrossWindowRetry() {
    const pending = window._workshopPendingCrossWindowRetry;
    if (pending && pending.timeoutId) {
        clearTimeout(pending.timeoutId);
    }
    window._workshopPendingCrossWindowRetry = null;
}

function _getWorkshopRecoveryBySource() {
    if (!window._workshopSwitchRecoveryBySource || typeof window._workshopSwitchRecoveryBySource !== 'object') {
        window._workshopSwitchRecoveryBySource = Object.create(null);
    }
    return window._workshopSwitchRecoveryBySource;
}

function _getLocalModelRecoverySourceId() {
    if (typeof window.appCharacter?.getModelRecoverySourceId === 'function') {
        return String(window.appCharacter.getModelRecoverySourceId() || '__local__');
    }
    return '__local__';
}

function _pruneClearedLocalRecoverySource() {
    if (typeof window.appCharacter?.needsModelRecovery !== 'function') return;
    const bySource = _getWorkshopRecoveryBySource();
    const localId = _getLocalModelRecoverySourceId();
    const entry = bySource[localId];
    if (entry && entry.name && !window.appCharacter.needsModelRecovery(entry.name)) {
        delete bySource[localId];
    }
}

function _syncWorkshopRecoverySummary() {
    _pruneClearedLocalRecoverySource();
    const bySource = _getWorkshopRecoveryBySource();
    const current = String(window._workshopCurrentCatgirl || '').trim();
    let chosenName = '';
    let chosenRev = 0;
    for (const sourceId of Object.keys(bySource)) {
        const entry = bySource[sourceId];
        if (!entry || !entry.name) continue;
        const rev = Number.isSafeInteger(entry.revision) && entry.revision > 0 ? entry.revision : 0;
        if (current && entry.name === current) {
            if (chosenName !== current || rev >= chosenRev) {
                chosenName = entry.name;
                chosenRev = rev;
            }
        } else if ((!current || chosenName !== current) && (!chosenName || rev >= chosenRev)) {
            chosenName = entry.name;
            chosenRev = rev;
        }
    }
    const prevTarget = window._workshopSwitchRecoveryTarget || '';
    const prevRev = window._workshopSwitchRecoveryRevision || 0;
    window._workshopSwitchRecoveryTarget = chosenName;
    window._workshopSwitchRecoveryRevision = chosenRev;
    return prevTarget !== chosenName || prevRev !== chosenRev;
}

function _isRetryTargetStillCurrent(targetName, retryRevision) {
    const latestName = String(window._workshopCurrentCatgirl || '').trim();
    const latestRev = Number.isSafeInteger(window._workshopCurrentCatgirlRevision)
        ? window._workshopCurrentCatgirlRevision
        : 0;
    if (latestName && latestName !== targetName) return false;
    if (retryRevision > 0 && latestRev > retryRevision) return false;
    return true;
}

function _handleCharaSwitchChannelMessage(event) {
    const msg = event && event.data;
    if (!msg) return;
    if (msg.action === 'catgirl_switch_recovery_retry_superseded') {
        const msgRetryId = typeof msg.retry_id === 'string' ? msg.retry_id : '';
        const pendingRetry = window._workshopPendingCrossWindowRetry;
        if (pendingRetry && msgRetryId && pendingRetry.retryId === msgRetryId) {
            _clearPendingCrossWindowRetry();
        }
        return;
    }
    if (msg.action !== 'catgirl_switch_recovery_state') return;
    const catgirlName = String(msg.catgirl_name || '').trim();
    const sourceId = String(msg.source_id || '__legacy__').trim() || '__legacy__';
    const msgRev = Number.isSafeInteger(msg.switch_revision) && msg.switch_revision > 0 ? msg.switch_revision : 0;
    const bySource = _getWorkshopRecoveryBySource();

    if (msg.needs_recovery && catgirlName) {
        const existing = bySource[sourceId];
        const existingRev = Number.isSafeInteger(existing?.revision) && existing.revision > 0 ? existing.revision : 0;
        if (existingRev > 0 && msgRev > 0 && msgRev < existingRev) {
            return;
        }
        const changedEntry = !existing || existing.name !== catgirlName || existing.revision !== msgRev;
        bySource[sourceId] = { name: catgirlName, revision: msgRev };
        const summaryChanged = _syncWorkshopRecoverySummary();
        if (changedEntry || summaryChanged) {
            if (typeof renderCharaCardsView === 'function') renderCharaCardsView();
            _refreshOpenCatgirlPanelActions();
        }
        const pendingRetry = window._workshopPendingCrossWindowRetry;
        const msgReason = typeof msg.reason === 'string' ? msg.reason : '';
        const msgRetryId = typeof msg.retry_id === 'string' ? msg.retry_id : '';
        const isFailureOutcomeForPending = !!pendingRetry
            && pendingRetry.name === catgirlName
            && msgReason !== 'snapshot'
            && (
                (pendingRetry.retryId && msgRetryId === pendingRetry.retryId)
                || (!msgRetryId && (msgReason === 'retry_failed' || msgReason === 'roll_forward' || msgReason === 'watchdog'))
            );
        if (isFailureOutcomeForPending) {
            _clearPendingCrossWindowRetry();
            showMessage(window.t ? window.t('character.switchFailed') : '切换失败', 'error');
        }
    } else if (!msg.needs_recovery) {
        let deleted = false;
        if (Object.prototype.hasOwnProperty.call(bySource, sourceId)) {
            const entry = bySource[sourceId];
            const entryRev = Number.isSafeInteger(entry?.revision) && entry.revision > 0 ? entry.revision : 0;
            const sameCharacter = !catgirlName || !entry || entry.name === catgirlName;
            const revisionCoversEntry = entryRev === 0 || msgRev === 0 || msgRev >= entryRev;
            const otherCharacterCovered = sourceId !== '__legacy__'
                && (entryRev === 0 || (msgRev > 0 && msgRev >= entryRev));
            if (sameCharacter ? revisionCoversEntry : otherCharacterCovered) {
                delete bySource[sourceId];
                deleted = true;
            }
        }
        const summaryChanged = _syncWorkshopRecoverySummary();
        if (deleted || summaryChanged) {
            if (typeof renderCharaCardsView === 'function') renderCharaCardsView();
            _refreshOpenCatgirlPanelActions();
        }
        const pendingRetry = window._workshopPendingCrossWindowRetry;
        const msgReason = typeof msg.reason === 'string' ? msg.reason : '';
        const msgRetryId = typeof msg.retry_id === 'string' ? msg.retry_id : '';
        const isMatchingRecoveryClear = !!pendingRetry
            && (!catgirlName || pendingRetry.name === catgirlName)
            && msgReason !== 'snapshot'
            && (!msgRetryId || !pendingRetry.retryId || msgRetryId === pendingRetry.retryId)
            && !isCatgirlSwitchRetryable(pendingRetry.name);
        if (isMatchingRecoveryClear) {
            _clearPendingCrossWindowRetry();
            if (msgReason !== 'pagehide') {
                showMessage(window.t ? window.t('character.switchSuccess') : '切换成功', 'success');
            }
        }
    }
}

function _ensureCharaSwitchChannel() {
    if (typeof BroadcastChannel === 'undefined') return null;
    if (!_nekoPageChannelForCharaSwitch) {
        try {
            _nekoPageChannelForCharaSwitch = new BroadcastChannel('neko_page_channel');
            if (typeof _nekoPageChannelForCharaSwitch.addEventListener === 'function') {
                _nekoPageChannelForCharaSwitch.addEventListener('message', _handleCharaSwitchChannelMessage);
            } else {
                _nekoPageChannelForCharaSwitch.onmessage = _handleCharaSwitchChannelMessage;
            }
            _nekoPageChannelForCharaSwitch.postMessage({
                action: 'request_catgirl_switch_recovery_state',
                timestamp: Date.now()
            });
        } catch (e) {
            console.warn('[CharaCardManager] 初始化 BroadcastChannel 失败:', e);
            _nekoPageChannelForCharaSwitch = null;
        }
    }
    return _nekoPageChannelForCharaSwitch;
}

function isCatgirlSwitchRetryable(name) {
    const target = String(name || '').trim();
    if (!target) return false;
    if (typeof window.appCharacter?.needsModelRecovery === 'function'
        && window.appCharacter.needsModelRecovery(target)) {
        return true;
    }
    _pruneClearedLocalRecoverySource();
    const bySource = window._workshopSwitchRecoveryBySource;
    if (bySource && typeof bySource === 'object') {
        for (const sourceId of Object.keys(bySource)) {
            if (bySource[sourceId]?.name === target) return true;
        }
    }
    if (typeof window.appCharacter?.needsModelRecovery === 'function'
        && (!bySource || Object.keys(bySource).length === 0)) {
        return false;
    }
    return (window._workshopSwitchRecoveryTarget || '') === target;
}

_ensureCharaSwitchChannel();

// A card refresh can confirm a rename without going through this page's edit form.
// Compare only the installed roles. Imported templates are not role identities.
let _listedRoleNames = new Map();

function _observeListedRoleNames(roles) {
    if (window.document?.documentElement?.dataset?.nekoRoleRuntime !== '1') return;
    const next = new Map();
    for (const [name, role] of Object.entries(roles)) {
        const uid = role?._reserved?.character_uid;
        if (typeof uid === 'string' && uid) next.set(uid, next.has(uid) ? null : name);
    }
    for (const [uid, name] of next) {
        const before = _listedRoleNames.get(uid);
        if (before && name && before !== name) _broadcastCatgirlSwitched(name, before, 0, uid);
    }
    _listedRoleNames = next;
}

function _broadcastCommittedRename(result) {
    const renamed = result?.success && result.renamed_role;
    if (renamed?.character_uid) {
        // The edit form refreshes the list immediately after this receipt.
        if (_listedRoleNames.get(renamed.character_uid) === renamed.old_catgirl) {
            _listedRoleNames.set(renamed.character_uid, renamed.new_catgirl);
        }
        _broadcastCatgirlSwitched(renamed.new_catgirl, renamed.old_catgirl,
            renamed.switch_revision, renamed.character_uid);
    }
}

function _broadcastCatgirlSwitched(newCatgirl, oldCatgirl, switchRevision = 0, renamedUid = '') {
    if (!newCatgirl || newCatgirl === oldCatgirl) return;
    if (window.frameElement?.id === 'wardrobe-card-frame') {
        window.frameElement.dispatchEvent(new CustomEvent('wardrobe-selection', {detail: {name: newCatgirl, renamedFrom: renamedUid ? oldCatgirl : ''}}));
    }
    if (typeof BroadcastChannel === 'undefined') return;
    try {
        const channel = _ensureCharaSwitchChannel();
        if (!channel) return;
        const message = {
            action: renamedUid ? 'catgirl_renamed' : 'catgirl_switched',
            new_catgirl: newCatgirl,
            old_catgirl: oldCatgirl,
            timestamp: Date.now()
        };
        if (renamedUid) message.character_uid = renamedUid;
        if (Number.isSafeInteger(switchRevision) && switchRevision > 0) {
            message.switch_revision = switchRevision;
        }
        channel.postMessage(message);
    } catch (e) {
        console.warn('[CharaCardManager] catgirl_switched 广播失败:', e);
    }
}

function _broadcastCatgirlRecoveryRetry(catgirlName, switchRevision = 0, retryId = '') {
    if (!catgirlName) return;
    if (typeof BroadcastChannel === 'undefined') return;
    try {
        const channel = _ensureCharaSwitchChannel();
        if (!channel) return;
        const message = {
            action: 'catgirl_switch_recovery_retry',
            catgirl_name: catgirlName,
            new_catgirl: catgirlName,
            old_catgirl: catgirlName,
            timestamp: Date.now()
        };
        if (Number.isSafeInteger(switchRevision) && switchRevision > 0) {
            message.switch_revision = switchRevision;
        }
        if (retryId) {
            message.retry_id = retryId;
        }
        channel.postMessage(message);
    } catch (e) {
        console.warn('[CharaCardManager] catgirl_switch_recovery_retry 广播失败:', e);
    }
}

async function applyCurrentCatgirlSelection(name, options = {}) {
    const targetName = String(name || '').trim();
    if (!targetName) return false;

    let oldCatgirl = String(options.oldCatgirl || window._workshopCurrentCatgirl || '').trim();
    let oldRevision = options.oldRevision;
    if (!oldCatgirl) {
        try {
            const currentResp = await fetch('/api/characters/current_catgirl', { cache: 'no-store' });
            if (currentResp.ok) {
                const currentData = await currentResp.json();
                oldCatgirl = String(currentData.current_catgirl || '').trim();
                oldRevision = currentData.switch_revision;
            }
        } catch (e) {
            console.warn('[CharaCardManager] 读取当前角色失败，继续尝试切换:', e);
        }
    }

    const retrySameTarget = oldCatgirl === targetName && isCatgirlSwitchRetryable(targetName);
    if (oldCatgirl === targetName && !retrySameTarget) {
        // A no-op preflight is still a read and may predate a newer switch POST.
        return applyWorkshopCurrentCatgirlSnapshot(targetName, oldRevision);
    }

    if (retrySameTarget) {
        const retryRevision = Number.isSafeInteger(oldRevision) && oldRevision > 0
            ? oldRevision
            : (Number.isSafeInteger(window._workshopCurrentCatgirlRevision) && window._workshopCurrentCatgirlRevision > 0
                ? window._workshopCurrentCatgirlRevision
                : 0);
        // Advance a stale local cache (e.g. A/11) when preflight confirmed a newer
        // authoritative target (e.g. B/12), while still rejecting older targets against C/13.
        if (retryRevision > 0) {
            if (!applyWorkshopCurrentCatgirlSnapshot(targetName, retryRevision)) {
                return false;
            }
        } else if (!_isRetryTargetStillCurrent(targetName, 0)) {
            return false;
        }
        if (typeof window.handleCatgirlSwitch === 'function') {
            let localSwitchOk = true;
            try {
                const ok = await window.handleCatgirlSwitch(targetName, oldCatgirl, {
                    switchRevision: retryRevision,
                    recoveryRetry: true
                });
                if (ok === false) localSwitchOk = false;
            } catch (e) {
                localSwitchOk = false;
                console.warn('[CharaCardManager] 同页重试角色切换失败:', e);
            }
            if (!_isRetryTargetStillCurrent(targetName, retryRevision)) {
                return false;
            }
            const bySource = _getWorkshopRecoveryBySource();
            const localSourceId = _getLocalModelRecoverySourceId();
            if (localSwitchOk) {
                delete bySource[localSourceId];
                _syncWorkshopRecoverySummary();
            } else {
                bySource[localSourceId] = { name: targetName, revision: retryRevision };
                _syncWorkshopRecoverySummary();
            }
            renderCharaCardsView();
            _refreshOpenCatgirlPanelActions();
            _broadcastCatgirlRecoveryRetry(targetName, retryRevision);
            return localSwitchOk;
        }
        _clearPendingCrossWindowRetry();
        const retryId = `retry_${Date.now()}_${++_workshopCrossWindowRetrySeq}`;
        const retryTimeoutMs = Number.isFinite(window._workshopCrossWindowRetryTimeoutMs)
            && window._workshopCrossWindowRetryTimeoutMs > 0
            ? window._workshopCrossWindowRetryTimeoutMs
            : _WORKSHOP_CROSS_WINDOW_RETRY_TIMEOUT_MS;
        const timeoutId = setTimeout(() => {
            if (window._workshopPendingCrossWindowRetry?.retryId !== retryId) return;
            _clearPendingCrossWindowRetry();
            showMessage(window.t ? window.t('character.switchFailed') : '切换失败', 'error');
        }, retryTimeoutMs);
        window._workshopPendingCrossWindowRetry = {
            name: targetName,
            revision: retryRevision,
            retryId,
            timeoutId
        };
        _broadcastCatgirlRecoveryRetry(targetName, retryRevision, retryId);
        showMessage(
            window.t ? window.t('app.switchingCatgirl', { name: targetName }) : `正在切换到 ${targetName}...`,
            'info'
        );
        return 'requested';
    }

    const response = await fetch('/api/characters/current_catgirl', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ catgirl_name: targetName })
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || !result.success) {
        if (options.showError !== false) {
            showMessage(result.error || (window.t ? window.t('character.switchFailed') : '切换失败'), 'error');
        }
        return false;
    }

    if (result.runtime_refresh_failed) {
        console.warn('[CharaCardManager] 后端运行时刷新未完全成功，继续同步前端切换:', targetName);
    }

    const switchRevision = Number.isSafeInteger(result.switch_revision) && result.switch_revision > 0
        ? result.switch_revision
        : 0;
    if (!applyWorkshopCurrentCatgirlSnapshot(targetName, switchRevision)) return false;
    renderCharaCardsView();
    _refreshOpenCatgirlPanelActions();

    let localSwitchOk = true;
    if (typeof window.handleCatgirlSwitch === 'function') {
        const currentName = (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
        const needsLocalRecovery = typeof window.appCharacter?.needsCurrentCharacterRecovery === 'function'
            && window.appCharacter.needsCurrentCharacterRecovery(targetName, { switchRevision });
        if (currentName !== targetName || needsLocalRecovery) {
            try {
                const ok = await window.handleCatgirlSwitch(targetName, oldCatgirl, { switchRevision });
                if (ok === false) localSwitchOk = false;
            } catch (e) {
                localSwitchOk = false;
                console.warn('[CharaCardManager] 同页角色切换失败:', e);
            }
            const bySource = _getWorkshopRecoveryBySource();
            const localSourceId = _getLocalModelRecoverySourceId();
            if (!localSwitchOk && typeof window.appCharacter?.needsModelRecovery === 'function'
                && window.appCharacter.needsModelRecovery(targetName)) {
                bySource[localSourceId] = { name: targetName, revision: switchRevision };
                _syncWorkshopRecoverySummary();
                renderCharaCardsView();
                _refreshOpenCatgirlPanelActions();
            } else if (localSwitchOk) {
                delete bySource[localSourceId];
                if (_syncWorkshopRecoverySummary()) {
                    renderCharaCardsView();
                    _refreshOpenCatgirlPanelActions();
                }
            }
        }
    }
    _broadcastCatgirlSwitched(targetName, oldCatgirl, switchRevision);
    return localSwitchOk;
}

// 角色卡详情面板（modal）目前只读取 _workshopCurrentCatgirl 的初始值来决定按钮态，
// 切角色后必须主动同步开着的面板，否则用户在小窗里点完按钮会觉得"毫无反应"。
//
// 单一数据源：依赖 wrapper.dataset.catgirlName 判定面板对应角色。任何创建/重建面板的
// 路径都必须设这个 dataset（目前是 openCatgirlPanel 和 rebuildSavedCatgirlPanel）；
// 不从表单 [name="档案名"] 兜底读，避免拿到用户编辑中的脏值。
function _refreshOpenCatgirlPanelActions() {
    const wrapper = document.getElementById('catgirl-panel-wrapper');
    if (!wrapper) return;
    const panelName = wrapper.dataset.catgirlName || '';
    if (!panelName) return;
    const isCurrent = (window._workshopCurrentCatgirl || '') === panelName;
    const switchBtn = wrapper.querySelector('.card-panel-actions .switch-btn');
    if (switchBtn) {
        switchBtn.disabled = isCurrent && !isCatgirlSwitchRetryable(panelName);
    }
    const deleteBtn = wrapper.querySelector('.card-panel-actions .delete-btn');
    if (deleteBtn) {
        deleteBtn.classList.toggle('disabled', isCurrent);
        const deleteKey = isCurrent
            ? 'character.cannotDeleteCurrentCard'
            : 'character.deleteCard';
        const deleteLabel = isCurrent
            ? (window.t ? window.t('character.cannotDeleteCurrentCard') : '当前正在使用的角色卡无法删除，请先切换到其他角色卡')
            : (window.t ? window.t('character.deleteCard') : '删除角色卡');
        deleteBtn.dataset.i18nTitle = deleteKey;
        deleteBtn.dataset.i18nAria = deleteKey;
        deleteBtn.title = deleteLabel;
        deleteBtn.setAttribute('aria-label', deleteLabel);
    }
}

// 切换猫娘
async function workshopSwitchCatgirl(name) {
    const guard = await ensureCanModifyCardsOutsideVoiceMode();
    if (!guard.ok) {
        return;
    }

    const oldCatgirl = guard.currentCatgirl || window._workshopCurrentCatgirl || '';

    try {
        const switched = await applyCurrentCatgirlSelection(name, { oldCatgirl, oldRevision: guard.switchRevision });
        if (switched === true) {
            showMessage(window.t ? window.t('character.switchSuccess') : '切换成功', 'success');
        }
    } catch (error) {
        console.error('切换猫娘失败:', error);
        showMessage(window.t ? window.t('character.switchError') : '切换猫娘时发生错误', 'error');
    }
}

function catgirlDeleteIdentity(reserved) {
    const uid = reserved?.character_uid;
    if (typeof uid === 'string' && /^[0-9a-f]{32}$/.test(uid)) return { expected_character_uid: uid };
    const id = reserved?.character_id;
    const revision = reserved?.delete_revision;
    if (typeof id === 'string' && /^character_[0-9a-f]{32}$/.test(id)
            && typeof revision === 'string' && /^[0-9a-f]{64}$/.test(revision)) {
        return { expected_character_id: id, expected_character_revision: revision };
    }
    return null;
}

function requestCatgirlDeletion(name, expected, purpose) {
    if (!name || !expected || !purpose) throw new Error('Missing character identity or intent');
    // 旧后端会忽略额外的身份字段。使用独立入口，回退版本时也不能变成按名删除。
    return fetch('/api/characters/catgirl/delete-checked', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, purpose, ...expected })
    });
}

function catgirlDeleteTargetChangedMessage() {
    return window.t ? window.t('cloudsave.error.localCharacterChanged') : '本地角色已变更，请刷新列表后重试。';
}

// 删除猫娘
// 返回值约定：成功删除返回 true；任何早退/失败/用户取消都返回 false——给调用方据此决定是否关面板
function workshopDeleteCatgirl(card, options) {
    // 只读用户点击的存档，跨窗口改名或同名重建时不能从最新名单按名补身份。
    return confirmCatgirlDeletion(card?.originalName, catgirlDeleteIdentity(card?.rawData?._reserved), options);
}

async function confirmCatgirlDeletion(name, expected, options = {}) {
    if (!name || !expected) {
        await showAlertDialog(catgirlDeleteTargetChangedMessage(), { type: 'warning' });
        return false;
    }
    const shouldReload = options && options.skipReload ? false : true;
    // 先做语音态预检并拿到权威当前角色名，避免别窗口切换后本地缓存失效
    const guard = await ensureCanModifyCardsOutsideVoiceMode();
    if (!guard.ok) {
        return false;
    }

    // 用权威值校验“是否当前角色”——本地 window._workshopCurrentCatgirl 在跨窗口切换后可能过期
    const authoritativeCurrent = guard.currentCatgirl || window._workshopCurrentCatgirl;
    if (name === authoritativeCurrent) {
        const msg = window.t ? window.t('character.cannotDeleteCurrentCard') : '不能删除当前正在使用的角色卡';
        showMessage(msg, 'error', 6000);
        await showAlertDialog(msg, { type: 'error' });
        return false;
    }

    // 检查是否只剩一只猫娘
    try {
        const resp = await fetch('/api/characters', { cache: 'no-store' });
        if (resp.ok) {
            const allData = await resp.json();
            const catgirls = allData?.['猫娘'] || {};
            if (Object.keys(catgirls).length <= 1) {
                showMessage(window.t ? window.t('character.onlyOneCatgirlLeft') : '只剩一只猫娘，无法删除！', 'error');
                return false;
            }
        }
    } catch (e) {
        // 如果检查失败，继续让用户尝试（后端也有保护）
    }

    // 确认删除
    let confirmMsg;
    if (window.t) {
        const translated = window.t('character.confirmDeleteCard', { name: name });
        confirmMsg = (translated && translated.includes('{name}'))
            ? `确定要删除猫娘"${name}"？`
            : (translated || `确定要删除猫娘"${name}"？`);
    } else {
        confirmMsg = `确定要删除猫娘"${name}"？`;
    }

    // 统一使用与「导出角色卡」同款风格的 Confirm 弹窗
    const confirmTitle = window.t ? window.t('character.deleteCardTitle') : '删除角色卡';
    const okText = window.t ? window.t('common.delete') : '删除';
    const cancelText = window.t ? window.t('common.cancel') : '取消';
    const confirmed = await showConfirmDialog(confirmMsg, {
        title: confirmTitle,
        okText,
        cancelText,
        danger: true,
    });
    if (!confirmed) return false;

    try {
        const resp = await requestCatgirlDeletion(name, expected, 'confirmed');
        if (!resp.ok) {
            let serverMsg = '';
            try {
                const data = await resp.json();
                serverMsg = data?.error_code === 'character_delete_target_changed'
                    ? catgirlDeleteTargetChangedMessage()
                    : characterApiErrorMessage(data, '');
            } catch (_) { /* 响应不是 JSON 就退回到默认文案 */ }
            const msg = serverMsg || (window.t ? window.t('character.deleteError') : '删除猫娘时发生错误');
            showMessage(msg, 'error', 6000);
            await showAlertDialog(msg, { type: 'error' });
            return false;
        }
        if (typeof window.clearConversationLanguagePreference === 'function') {
            window.clearConversationLanguagePreference(name);
        }
        if (shouldReload) {
            // 重新加载角色卡列表
            await loadCharacterCards();
        }
        return true;
    } catch (error) {
        console.error('删除猫娘失败:', error);
        showMessage(window.t ? window.t('character.deleteError') : '删除猫娘时发生错误', 'error');
        return false;
    }
}

// ====== 占位符环形3D文字 ======
