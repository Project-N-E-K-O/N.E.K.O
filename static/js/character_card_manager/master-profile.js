// Part responsibility: master-profile rendering, persistence, hidden-character controls, and autosave helpers.

async function loadMasterProfile() {
    try {
        const resp = await fetch('/api/characters', { cache: 'no-store' });
        if (!resp.ok) return;
        const data = await resp.json();
        const master = data?.['主人'] || {};
        renderMasterForm(master);
        // 没选过头像的人看到的那张跟着「性别」走，档案变了就重读一次
        loadMyAvatar();
    } catch (e) {
        console.error('加载我的档案失败:', e);
    }
}

/** 这一页的 showMessage 只显示导入的进度和失败，别的会被悄悄丢掉，所以档案这块出错用共用弹窗说 */
function tellMasterProfileProblem(message) {
    return showAlert(message, window.t ? window.t('character.masterProfileTitle') : '我的档案');
}

let _masterSaveFailureShown = false;

/** 档案没存上。弹窗会抢走焦点，正在填的另一格也会跟着存一次；已经在说了就不再叠一个 */
async function tellMasterSaveFailed(resp) {
    if (_masterSaveFailureShown) return;
    _masterSaveFailureShown = true;
    try {
        const payload = await resp?.json().catch(() => null);
        const reason = payload && (payload.message_key || payload.error_code)
            ? characterApiErrorMessage(payload, '') : (payload?.error || '');
        const failed = window.t ? window.t('character.saveMasterError') : '保存我的档案失败';
        await tellMasterProfileProblem(reason ? `${failed}: ${reason}` : failed);
    } finally {
        _masterSaveFailureShown = false;
    }
}

const _cardSaveProblems = new Set();
let _cardSaveNotice = Promise.resolve();

/** 角色卡没存上，标题写是哪张卡。自动保存和手动保存共用：同一张卡已经在说了就不再说，别的卡等前一个弹窗点掉再弹 */
function tellCardSaveProblem(catgirlName, message) {
    if (_cardSaveProblems.has(catgirlName)) return;
    _cardSaveProblems.add(catgirlName);
    _cardSaveNotice = _cardSaveNotice
        .then(() => showAlert(message, catgirlName))
        .catch(e => console.error('保存失败的弹窗没能显示:', e))
        .finally(() => _cardSaveProblems.delete(catgirlName));
}

/** 左栏窄，删除钮只放一个小图标 */
function configureMasterFieldDeleteButton(button) {
    _panelConfigureFieldDeleteButton(button);
    button.className = 'btn sm delete row-action-btn delete-action setting-field-delete nk-btn nk-btn--danger';
    if (window.NekoIcons) button.replaceChildren(window.NekoIcons.create('trash', { className: 'nk-icon--xs' }));
}

/** 档案块最上面的名字。改名的笔跟在名字后面，展开时才出现 */
function renderMasterProfileName(profileName) {
    const section = document.getElementById('master-profile-section');
    const name = document.getElementById('master-profile-name');
    if (!section || !name) return;
    section.classList.toggle('is-unnamed', !profileName);
    if (profileName) {
        name.removeAttribute('data-i18n');
        name.textContent = profileName;
    } else {
        name.setAttribute('data-i18n', 'character.masterProfileNoName');
        name.textContent = window.t ? window.t('character.masterProfileNoName') : '还没有名字';
    }
    if (window.NekoUI) window.NekoUI.attachMarquee(name, name.closest('.master-profile-head'));
}

function renderMasterForm(master) {
    const form = document.getElementById('master-form');
    if (!form) return;
    form.innerHTML = '';
    const masterProfileName = normalizeCharacterFieldName(master['档案名']);
    const hasMasterProfileName = !!masterProfileName;
    renderMasterProfileName(masterProfileName);

    // 档案名
    const baseWrapper = document.createElement('div');
    baseWrapper.className = 'field-row-wrapper profile-row';
    const baseLabel = document.createElement('label');
    const profileNameText = window.t ? window.t('character.profileName') : '档案名';
    const requiredText = window.t ? window.t('character.required') : '*';
    baseLabel.innerHTML = '<span data-i18n="character.profileName">' + profileNameText + '</span><span class="field-required-mark" data-i18n="character.required">' + requiredText + '</span>';
    baseWrapper.appendChild(baseLabel);

    const fieldRow = document.createElement('div');
    fieldRow.className = 'field-row';
    const nameInput = document.createElement('input');
    nameInput.type = 'text';
    nameInput.name = '档案名';
    nameInput.required = true;
    nameInput.value = masterProfileName;
    nameInput.autocomplete = 'off';
    nameInput.readOnly = hasMasterProfileName;
    nameInput.setAttribute('aria-readonly', hasMasterProfileName ? 'true' : 'false');
    if (hasMasterProfileName) {
        nameInput.title = window.t
            ? window.t('character.profileNameRenameOnlyHint')
            : '请通过“修改名称”按钮修改档案名';
    }
    _panelAttachProfileNameLimiter(nameInput);
    fieldRow.appendChild(nameInput);
    baseWrapper.appendChild(fieldRow);

    // 重命名按钮
    const renameBtn = document.createElement('button');
    renameBtn.type = 'button';
    renameBtn.className = 'btn sm row-action-btn rename-action nk-btn nk-btn--secondary';
    const renameText = window.t ? window.t('character.rename') : '修改名称';
    const renameTitle = window.t ? window.t('character.renameMasterTitle') : '重命名我的档案';
    renameBtn.innerHTML = '<svg class="nk-icon nk-icon--sm edit-icon" data-nk-icon="edit" aria-hidden="true"></svg>'
        + '<span data-i18n="character.rename">' + renameText + '</span>';
    if (window.NekoIcons) window.NekoIcons.hydrate(renameBtn);
    renameBtn.title = renameTitle;
    renameBtn.setAttribute('aria-label', renameTitle);
    renameBtn.disabled = !hasMasterProfileName;
    renameBtn.onclick = renameMaster;
    baseWrapper.appendChild(renameBtn);

    form.appendChild(baseWrapper);

    // 自定义字段
    const renderedCustomFields = new Set();
    Object.keys(master).forEach(k => {
        const normalizedKey = normalizeCharacterFieldName(k);
        if (
            !normalizedKey
            || normalizedKey === '档案名'
            || isCharacterReservedFieldName(normalizedKey)
            || renderedCustomFields.has(normalizedKey)
        ) return;
        renderedCustomFields.add(normalizedKey);
        const wrapper = document.createElement('div');
        wrapper.className = 'field-row-wrapper custom-row setting-field-row';

        const label = document.createElement('label');
        _panelSetFieldLabel(label, normalizedKey);
        wrapper.appendChild(label);

        const row = document.createElement('div');
        row.className = 'field-row';
        const textarea = document.createElement('textarea');
        textarea.name = normalizedKey;
        textarea.rows = 1;
        textarea.placeholder = window.t
            ? window.t('character.detailDescriptionPlaceholder')
            : '可输入详细描述';
        textarea.value = master[k];
        row.appendChild(textarea);
        wrapper.appendChild(row);

        const delBtn = document.createElement('button');
        delBtn.type = 'button';
        configureMasterFieldDeleteButton(delBtn);
        delBtn.onclick = function () { deleteMasterField(this); };
        wrapper.appendChild(delBtn);

        form.appendChild(wrapper);

        // textarea自动调整
        _panelAttachTextareaAutoResize(textarea);
        // 自动保存和变化监听
        if (hasMasterProfileName) {
            attachAutoSaveListener(textarea, 'master');
        }
        textarea.addEventListener('input', showMasterActionButtons);
        textarea.addEventListener('change', showMasterActionButtons);
    });

    // 有改动才出现的保存 / 取消
    const btnArea = document.createElement('div');
    btnArea.className = 'btn-area settings-action-row';

    const saveBtn = document.createElement('button');
    saveBtn.type = 'button';
    saveBtn.id = 'save-master-btn';
    // 右上角「新增角色」是这一页点亮的那一颗，这里用浅底
    saveBtn.className = 'btn sm settings-save-action nk-btn nk-btn--tonal';
    saveBtn.style.display = hasMasterProfileName ? 'none' : '';
    const saveText = window.t ? window.t('common.save') : '保存';
    const saveTitle = window.t ? window.t('character.saveMaster') : '保存我的档案';
    saveBtn.innerHTML = '<span data-i18n="common.save">' + saveText + '</span>';
    saveBtn.title = saveTitle;
    saveBtn.setAttribute('aria-label', saveTitle);
    saveBtn.setAttribute('data-i18n-title', 'character.saveMaster');
    saveBtn.setAttribute('data-i18n-aria', 'character.saveMaster');
    saveBtn.onclick = saveMasterForm;
    btnArea.appendChild(saveBtn);

    const cancelBtn = document.createElement('button');
    cancelBtn.type = 'button';
    cancelBtn.id = 'cancel-master-btn';
    cancelBtn.className = 'btn sm settings-cancel-action nk-btn nk-btn--ghost';
    cancelBtn.setAttribute('data-nk-ghost-exit', 'true');
    cancelBtn.style.display = 'none';
    const cancelText = window.t ? window.t('character.cancel') : '取消';
    cancelBtn.innerHTML = '<span data-i18n="character.cancel">' + cancelText + '</span>';
    cancelBtn.onclick = function () {
        loadMasterProfile();
    };
    btnArea.appendChild(cancelBtn);

    form.appendChild(btnArea);

    const addFieldArea = document.createElement('div');
    addFieldArea.className = 'add-field-area';
    addFieldArea.id = 'master-profile-add-actions';

    const addBtn = document.createElement('button');
    addBtn.type = 'button';
    addBtn.className = 'btn sm add settings-primary-action nk-btn nk-btn--secondary';
    const addText = window.t ? window.t('character.addMasterField') : '新增设定';
    addBtn.innerHTML = '<svg class="nk-icon nk-icon--xs" data-nk-icon="plus" aria-hidden="true"></svg>'
        + '<span data-i18n="character.addMasterField">' + addText + '</span>';
    if (window.NekoIcons) window.NekoIcons.hydrate(addBtn);
    addBtn.onclick = addMasterField;
    addFieldArea.appendChild(addBtn);
    form.appendChild(addFieldArea);

    // 档案名只允许通过重命名接口修改，避免绕过改名事件记录。
    if (!hasMasterProfileName) {
        nameInput.addEventListener('input', showMasterActionButtons);
        nameInput.addEventListener('change', showMasterActionButtons);
    }
}

function showMasterActionButtons() {
    const form = document.getElementById('master-form');
    if (!form) return;
    const saveBtn = form.querySelector('#save-master-btn');
    const cancelBtn = form.querySelector('#cancel-master-btn');
    if (saveBtn) saveBtn.style.display = '';
    if (cancelBtn) cancelBtn.style.display = '';
}

function hasMasterFormProfileName(form) {
    const nameInput = form?.querySelector('input[name="档案名"]');
    return !!normalizeCharacterFieldName(nameInput?.value || '');
}

async function saveMasterForm() {
    const form = document.getElementById('master-form');
    if (!form) return;
    const nameInput = form.querySelector('input[name="档案名"]');
    if (!nameInput || !nameInput.value.trim()) {
        tellMasterProfileProblem(window.t ? window.t('character.profileNameRequired') : '档案名为必填项');
        return;
    }
    if (!nameInput.readOnly && !(await ensureValidCharacterProfileName(nameInput.value, nameInput))) {
        return;
    }
    const baseData = nameInput.readOnly
        ? {}
        : { '档案名': normalizeCharacterFieldName(nameInput.value) };
    const { data, duplicateKey } = collectCharacterFields(form, {
        baseData,
        excludeFieldNames: ['档案名'],
    });
    if (duplicateKey) {
        tellMasterProfileProblem(window.t ? window.t('character.fieldExists') : '该设定已存在');
        return;
    }
    try {
        const resp = await fetch('/api/characters/master', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (resp.ok) {
            showMessage(window.t ? window.t('character.saveMasterSuccess') : '我的档案保存成功', 'success');
            announceMyAvatarChange();
            await loadMasterProfile();
        } else {
            tellMasterSaveFailed(resp);
        }
    } catch (e) {
        tellMasterSaveFailed();
    }
}

// 自动保存相关
const _inputOriginalValues = new WeakMap();
function storeOriginalValue(input) {
    _inputOriginalValues.set(input, input.value);
}
function hasInputChanged(input) {
    return _inputOriginalValues.get(input) !== input.value;
}

function attachAutoSaveListener(input, type, catgirlName) {
    if (input.dataset.autoSaveAttached === 'true') return;
    input.dataset.autoSaveAttached = 'true';
    storeOriginalValue(input);
    // 去点自己这张表单的这几个按钮时不自动保存：取消是不想存，我的档案的保存会自己整份存
    const ownButtons = type === 'master'
        ? '.btn.delete, #save-master-btn, #cancel-master-btn'
        : '.btn.delete, #cancel-button';
    input.addEventListener('blur', function (e) {
        if (!hasInputChanged(input)) return;
        if (e.relatedTarget && e.relatedTarget.closest(ownButtons)) return;
        setTimeout(() => {
            const activeEl = document.activeElement;
            if (activeEl && activeEl.closest(ownButtons)) return;
            if (hasInputChanged(input)) {
                if (type === 'master') {
                    autoSaveMasterField(input);
                } else if (type === 'catgirl' && catgirlName) {
                    panelAutoSaveCatgirlField(input, catgirlName);
                }
            }
        }, 0);
    });
}

/**
 * 给一次自动保存记账，发出前调用，有了结果再调用 accept 或 reject。
 * 每次都是整份发，所以一发出就把这一份记成已保存；没存上，就忘掉这次改过的几格存的是什么，
 * 之后填成什么值、离开时都会再存。这样等回应时接着改、几次回应先后颠倒，都不会漏存
 */
function trackAutoSave(form) {
    const order = form._autoSaveOrder = (form._autoSaveOrder || 0) + 1;
    const fields = () => Array.from(form.querySelectorAll('input[name], textarea[name]'));
    const sentValues = new Map(fields().map(inp => [inp, inp.value]));
    const changed = fields().filter(hasInputChanged);
    const rememberSent = () => sentValues.forEach((value, inp) => _inputOriginalValues.set(inp, value));
    rememberSent();

    /** 存上了。返回这张表单是不是没有别的改动了；后面又存过一次的话，存没存全就看那一次 */
    function accept() {
        if (order !== form._autoSaveOrder) return false;
        rememberSent();
        return Array.from(sentValues.keys()).every(inp => inp.isConnected) && !fields().some(hasInputChanged);
    }

    function reject() {
        changed.forEach(inp => {
            if (_inputOriginalValues.get(inp) === sentValues.get(inp)) _inputOriginalValues.delete(inp);
        });
    }

    return { order, accept, reject };
}

async function autoSaveMasterField(input) {
    const form = input.closest('form');
    if (!form || form.id !== 'master-form') return;
    if (!hasMasterFormProfileName(form)) return;
    const fieldName = normalizeCharacterFieldName(input.name);
    if (!fieldName) return;
    if (fieldName === '档案名') return;
    const { data: allData, duplicateKey } = collectCharacterFields(form, {
        excludeFieldNames: ['档案名'],
    });
    if (duplicateKey) {
        tellMasterProfileProblem(window.t ? window.t('character.fieldExists') : '该设定已存在');
        return;
    }
    const autoSave = trackAutoSave(form);
    // 空对象用于持久化“清空最后一个自定义字段”的自动保存。
    try {
        const resp = await fetch('/api/characters/master', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(allData)
        });
        if (resp.ok) {
            loadMyAvatar();
            announceMyAvatarChange();
            if (autoSave.accept()) {
                const saveBtn = form.querySelector('#save-master-btn');
                const cancelBtn = form.querySelector('#cancel-master-btn');
                if (saveBtn) saveBtn.style.display = 'none';
                if (cancelBtn) cancelBtn.style.display = 'none';
            }
        } else {
            autoSave.reject();
            tellMasterSaveFailed(resp);
        }
    } catch (e) {
        console.error('自动保存我的档案失败:', e);
        autoSave.reject();
        tellMasterSaveFailed();
    }
}

async function panelAutoSaveCatgirlField(input, catgirlName) {
    if (!catgirlName) return;
    const form = input.closest('form');
    if (!form) return;
    const fieldName = normalizeCharacterFieldName(input.name);
    if (!fieldName || fieldName === '档案名' || fieldName === 'voice_id') return;
    if (fieldName === 'chat_sync_enabled') return;
    const { data, duplicateKey, fieldOrder } = collectCharacterFields(form, {
        baseData: { '档案名': catgirlName },
        excludeFieldNames: ['档案名', 'voice_id'],
    });
    if (duplicateKey) {
        tellCardSaveProblem(catgirlName, window.t ? window.t('character.fieldExists') : '该设定已存在');
        return;
    }
    attachCharacterFieldOrderPayload(data, fieldOrder);
    const panelSave = trackCatgirlPanelSave(form, catgirlName);
    const autoSave = trackAutoSave(form);
    const showActionButtons = visible => form.querySelectorAll('#save-button, #cancel-button').forEach(button => {
        button.style.display = visible ? '' : 'none';
    });
    let saved = false;
    let result = null;
    try {
        const resp = await fetch('/api/characters/catgirl/' + encodeURIComponent(catgirlName), {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        result = await resp.json().catch(() => null);
        saved = resp.ok && result?.success !== false;
    } catch (e) {
        console.error('自动保存猫娘字段失败:', e);
    }
    if (!saved) {
        // 几次回应可能先后颠倒。每次都是整份存，更晚发出的已经存上，这一次没存上也不缺什么
        if (autoSave.order < (form._autoSavedOrder || 0)) return;
        autoSave.reject();
        showActionButtons(true);
        // 面板已经关掉，或者点了取消（表单锁着等这次结果，或已经换了一张新的），
        // 就没有地方可以手动保存这些内容了，只说没存上
        const failed = form._cardPanelClosed || form.inert || !form.isConnected
            ? (window.t ? window.t('character.saveFailed') : '保存失败')
            : (window.t ? window.t('character.autoSaveFailed') : '自动保存失败，请手动保存后再关闭页面');
        const reason = result && (result.message_key || result.error_code) ? characterApiErrorMessage(result, '') : (result?.error || '');
        tellCardSaveProblem(catgirlName, reason ? `${failed}\n${reason}` : failed);
        return;
    }
    panelSave.accept(result);
    panelSave.publish(catgirlName, buildLocalCatgirlRawData(catgirlName, data, fieldOrder));
    form._autoSavedOrder = Math.max(autoSave.order, form._autoSavedOrder || 0);
    if (autoSave.accept() && !form._hasManualOnlyEdits) showActionButtons(false);
}

async function addMasterField() {
    const form = document.getElementById('master-form');
    if (!form) return;
    let key = '';
    if (typeof showPrompt === 'function') {
        key = await showPrompt(
            window.t ? window.t('character.addMasterFieldPrompt') : '请输入新设定的名称（键名）',
            '',
            window.t ? window.t('character.addMasterFieldTitle') : '新增我的档案字段'
        );
    } else {
        key = prompt(window.t ? window.t('character.addMasterFieldPrompt') : '请输入新设定的名称（键名）');
    }
    key = normalizeCharacterFieldName(key);
    if (!key || key === '档案名' || isCharacterReservedFieldName(key)) return;
    const exists = Array.from(form.querySelectorAll('textarea, input')).some(
        el => normalizeCharacterFieldName(el.name) === key
    );
    if (exists) {
        tellMasterProfileProblem(window.t ? window.t('character.fieldExists') : '该设定已存在');
        return;
    }
    const wrapper = document.createElement('div');
    wrapper.className = 'field-row-wrapper custom-row setting-field-row';
    const label = document.createElement('label');
    _panelSetFieldLabel(label, key);
    wrapper.appendChild(label);

    const row = document.createElement('div');
    row.className = 'field-row';
    const textarea = document.createElement('textarea');
    textarea.name = key;
    textarea.rows = 1;
    textarea.placeholder = window.t
        ? window.t('character.detailDescriptionPlaceholder')
        : '可输入详细描述';
    row.appendChild(textarea);
    wrapper.appendChild(row);

    const delBtn = document.createElement('button');
    delBtn.type = 'button';
    configureMasterFieldDeleteButton(delBtn);
    delBtn.onclick = function () { deleteMasterField(this); };
    wrapper.appendChild(delBtn);

    form.insertBefore(wrapper, form.querySelector('.btn-area'));
    _panelAttachTextareaAutoResize(textarea);
    if (hasMasterFormProfileName(form)) {
        attachAutoSaveListener(textarea, 'master');
    }
    textarea.addEventListener('input', showMasterActionButtons);
    textarea.addEventListener('change', showMasterActionButtons);
    textarea.focus();
    showMasterActionButtons();
}

function deleteMasterField(btn) {
    const wrapper = btn.parentNode;
    const label = wrapper.querySelector('label');
    if (label && label.textContent === (window.t ? window.t('character.profileName') : '档案名')) return;
    wrapper.remove();
    showMasterActionButtons();
}

async function renameMaster() {
    const form = document.getElementById('master-form');
    if (!form) return;
    const nameInput = form.querySelector('input[name="档案名"]');
    const oldName = normalizeCharacterFieldName(nameInput?.value || '');
    if (!oldName) {
        tellMasterProfileProblem(window.t ? window.t('character.profileNameRequired') : '档案名为必填项');
        return;
    }
    const promptText = window.t ? window.t('character.renameMasterPrompt') : '请输入新的档案名';
    const titleText = window.t ? window.t('character.renameMasterTitle') : '重命名我的档案';
    let newName;
    if (typeof showPrompt === 'function') {
        newName = await showPrompt(
            promptText,
            oldName,
            titleText
        );
    } else {
        newName = prompt(promptText, oldName);
    }
    const normalizedNewName = normalizeCharacterFieldName(newName);
    if (!normalizedNewName || normalizedNewName === oldName) return;
    if (!(await ensureValidCharacterProfileName(normalizedNewName, nameInput))) {
        return;
    }
    try {
        const useBodyFallback = /[\\/]/.test(oldName);
        let resp;
        if (useBodyFallback) {
            // 旧配置可能含路径分隔符，无法可靠放进 path 参数，改用普通保存接口修复档案名。
            const { data, duplicateKey } = collectCharacterFields(form, {
                baseData: { '档案名': normalizedNewName },
                excludeFieldNames: ['档案名'],
            });
            if (duplicateKey) {
                tellMasterProfileProblem(window.t ? window.t('character.fieldExists') : '该设定已存在');
                return;
            }
            resp = await fetch('/api/characters/master', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(data)
            });
        } else {
            resp = await fetch('/api/characters/master/' + encodeURIComponent(oldName) + '/rename', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ new_name: normalizedNewName })
            });
        }
        const result = await resp.json();
        if (result.success) {
            showMessage(window.t ? window.t('character.renameSuccess') : '重命名成功', 'success');
            await loadMasterProfile();
        } else {
            tellMasterProfileProblem(characterApiErrorMessage(result, window.t ? window.t('character.renameFailed') : '重命名失败'));
        }
    } catch (e) {
        const errorMessage = e.message || String(e);
        tellMasterProfileProblem(window.t ? window.t('character.renameError', { error: errorMessage }) : '重命名失败: ' + errorMessage);
    }
}

/** 档案在原地往下展开、收起。窄窗口里左栏是顶上一行，展开的是从这一行垂下来的一张 */
function toggleMasterSection(open) {
    const section = document.getElementById('master-profile-section');
    const header = document.getElementById('master-profile-header');
    const content = document.getElementById('master-profile-content');
    if (!section || !header || !content) return;
    const next = typeof open === 'boolean' ? open : !section.classList.contains('open');
    if (next === section.classList.contains('open')) return;
    if (!next && content.contains(document.activeElement)) header.focus({ preventScroll: true });
    section.classList.toggle('open', next);
    header.setAttribute('aria-expanded', String(next));
    content.toggleAttribute('inert', !next);
    if (next) {
        // 收着的时候量不出字有多高，展开这一刻补量一次
        content.querySelectorAll('textarea').forEach(textarea => _panelRequestTextareaAutoResize(textarea));
    }
}

/** 垂下来的那张盖在别的东西上面，按 Esc、点别处就收起；宽窗口里它占着自己的位置，不用收 */
function closeMasterSheetOnLeave(event) {
    const section = document.getElementById('master-profile-section');
    const content = document.getElementById('master-profile-content');
    if (!section?.classList.contains('open') || document.querySelector('.modal-overlay, .ccm-modal-overlay')) return;
    if (getComputedStyle(content).position !== 'absolute') return;
    if (event.type === 'keydown' ? event.key === 'Escape' : !section.contains(event.target)) toggleMasterSection(false);
}
document.addEventListener('keydown', closeMasterSheetOnLeave);
document.addEventListener('pointerdown', closeMasterSheetOnLeave);

// ===================== 隐藏猫娘 =====================

function getHiddenCatgirlKeys() {
    try {
        const stored = localStorage.getItem('hidden_catgirls');
        if (!stored) return [];
        const parsed = JSON.parse(stored);
        if (!Array.isArray(parsed)) return [];
        return parsed.filter(x => typeof x === 'string');
    } catch (e) {
        return [];
    }
}

async function workshopHideCatgirl(name) {
    if (name === window._workshopCurrentCatgirl) {
        showMessage(window.t ? window.t('character.cannotHideCurrentNeko') : '不能隐藏当前正在使用的猫娘', 'error');
        return;
    }
    const hiddenKeys = getHiddenCatgirlKeys();
    if (!hiddenKeys.includes(name)) {
        hiddenKeys.push(name);
        localStorage.setItem('hidden_catgirls', JSON.stringify(hiddenKeys));
    }
    renderCharaCardsView();
    renderHiddenCatgirls();
}

function workshopUnhideCatgirl(name) {
    const hiddenKeys = getHiddenCatgirlKeys();
    const newKeys = hiddenKeys.filter(k => k !== name);
    localStorage.setItem('hidden_catgirls', JSON.stringify(newKeys));
    renderCharaCardsView();
    renderHiddenCatgirls();
}

function renderHiddenCatgirls() {
    const area = document.getElementById('hidden-catgirl-area');
    const list = document.getElementById('hidden-catgirl-list');
    const countSpan = document.getElementById('hidden-catgirl-count');
    const toggleBtn = document.getElementById('toggle-hidden-btn');
    if (!area || !list) return;

    const hiddenKeys = getHiddenCatgirlKeys();

    // 更新 toolbar 按钮显示状态
    if (toggleBtn) {
        toggleBtn.style.display = hiddenKeys.length > 0 ? 'inline-flex' : 'none';
        const btnText = toggleBtn.querySelector('span');
        if (btnText) {
            btnText.textContent = window._showHiddenCatgirls
                ? (window.t ? window.t('character.hideHidden') : '隐藏已隐藏')
                : (window.t ? window.t('character.showHidden') : '显示已隐藏');
        }
        toggleBtn.classList.toggle('active', !!window._showHiddenCatgirls);
        // 「显示已隐藏」是睁眼，点开以后字变成「隐藏已隐藏」，图标跟着换成划掉的眼睛
        const eyeIcon = toggleBtn.querySelector('.toggle-hidden-icon');
        const eyeName = window._showHiddenCatgirls ? 'eye-off' : 'eye';
        if (eyeIcon && window.NekoIcons && eyeIcon.getAttribute('data-nk-icon') !== eyeName) {
            window.NekoIcons.set(eyeIcon, eyeName);
        }
    }

    if (hiddenKeys.length === 0) {
        area.style.display = 'none';
        return;
    }

    area.style.display = 'block';
    const hiddenText = window.t ? window.t('character.hiddenCatgirls') : '已隐藏猫娘';
    if (countSpan) countSpan.textContent = hiddenText + ' (' + hiddenKeys.length + ')';

    list.innerHTML = '';
    hiddenKeys.forEach(key => {
        const item = document.createElement('div');
        item.className = 'hidden-catgirl-item';

        const nameSpan = document.createElement('span');
        nameSpan.className = 'catgirl-name';
        nameSpan.textContent = key;
        item.appendChild(nameSpan);

        const unhideBtn = document.createElement('button');
        unhideBtn.type = 'button';
        unhideBtn.className = 'btn sm nk-btn nk-btn--secondary';
        unhideBtn.textContent = window.t ? window.t('character.show') : '显示';
        unhideBtn.onclick = function () {
            workshopUnhideCatgirl(key);
        };
        item.appendChild(unhideBtn);

        list.appendChild(item);
    });
}

function toggleHiddenCatgirlsHeader() {
    const list = document.getElementById('hidden-catgirl-list');
    const arrow = document.getElementById('hidden-catgirl-arrow');
    const btn = document.querySelector('.hidden-catgirl-header-btn');
    if (!list) return;
    const isHidden = list.style.display === 'none';
    list.style.display = isHidden ? 'block' : 'none';
    if (arrow) arrow.classList.toggle('expanded', isHidden);
    if (btn) btn.setAttribute('aria-expanded', isHidden ? 'true' : 'false');
}

function toggleShowHiddenCatgirls() {
    window._showHiddenCatgirls = !window._showHiddenCatgirls;
    renderCharaCardsView();
    renderHiddenCatgirls();
}

// ===================== 面板自动保存（供 buildCatgirlDetailForm 调用） =====================

function panelAttachAutoSaveListener(input, catgirlName) {
    if (input.dataset.autoSaveAttached === 'true') return;
    input.dataset.autoSaveAttached = 'true';
    storeOriginalValue(input);
    const handlesEdit = target => {
        if (target?.closest?.('.btn.delete, #cancel-button, #rename-catgirl-btn')) return true;
        const save = target?.closest?.('#save-button');
        return save && save.form === input.form;
    };
    input.addEventListener('blur', function (e) {
        // 同一张表单的保存按钮将提交全部字段，不能在 click 前并发写入相同内容。
        if (!hasInputChanged(input) || handlesEdit(e.relatedTarget)) return;
        setTimeout(() => {
            // 表单重建、点取消时锁住表单，也会触发 blur，旧表单不能再次写回。
            if (!input.isConnected || input.form.inert || handlesEdit(document.activeElement)) return;
            if (hasInputChanged(input)) {
                trackCatgirlSave(catgirlName, panelAutoSaveCatgirlField(input, catgirlName));
            }
        }, 0);
    });
}

// ===================== 猫猫辅助生成猫娘设定（陪伴式聊天面板） =====================
// 设计：点击「✨ 猫猫辅助生成」会在屏幕右侧拉出一个驻留的聊天面板，扮演一只
// 「设定捏人助手猫娘」（暂用 YUI 的卡面顶替，未来会换成开发猫角色）。面板里：
//   - 先一句话描述 → AI 抛 2-4 道带 chip 的澄清问题 → AI 一次性生成全部字段
//     并自动应用到表单 → 进入自由聊天模式
//   - 聊天模式下用户可以随时让助手再调字段（"让她更外向"、"招牌台词换一句"），
//     LLM 在 /api/card-assist/chat 返回结构化 actions，前端自动 patch 表单
//   - 同时监视表单：用户在面板外手改字段时，把这条改动以「你刚改了 X」的
//     system 气泡告诉助手 + 用户，保持双方对当前状态的共识
// 助手不主动调 LLM 评论（成本考虑）；用户随时可以用 quick chip 让她审一审。

// 判断某字段名是否是「系统/工坊保留字段」——AI 不该把它当普通设定去写。
// ⚠ 之前这里维护一份写死的部分列表，漏了 live3d_sub_type / vrm_animation / lighting /
// live2d_item_id 等：那些 key 会被渲染成普通 AI 字段、autosave 报成功，但后端保存时被
// collectCharacterFields / _filter_mutable_catgirl_fields 丢掉，刷新后字段消失、改动静默
// 丢失（Codex #3331668038）。改成复用角色编辑器同一套 isCharacterReservedFieldName（走后端
// 实时配置 + ReservedFieldsUtils 兜底，与后端 CHARACTER_RESERVED_FIELDS 同源），再叠加
// card-assist 特有的 '档案名'（表单元数据 input 的固定 name，不在保留字段配置里）。
