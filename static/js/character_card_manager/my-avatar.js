// Part responsibility: the user's own avatar in "My Profile" (presets, uploaded picture, default look).

const MY_AVATAR_ENDPOINT = '/api/characters/master/avatar';
// 别的页面靠这个频道知道头像换了：聊天页（user-avatar.ts 在听），和同时开着的另一个角色卡页。
// 收发用同一个对象，自己发的自己收不到
const _myAvatarChannel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('neko-user-avatar') : null;
if (_myAvatarChannel) _myAvatarChannel.onmessage = () => { loadMyAvatar(); };
const MY_AVATAR_LABELS = {
    'cartoon-girl': ['character.avatarGirl', '女生'],
    'cartoon-boy': ['character.avatarBoy', '男生'],
    custom: ['character.avatarCustom', '我自己的图'],
};

let _myAvatar = null;
// 读和写各拿一个号；只用比已采用的更新的结果，所以后一次读失败不会连累还在路上的前一次
let _myAvatarSent = 0;
let _myAvatarApplied = 0;
let _myAvatarSaves = Promise.resolve();
let _myAvatarPendingSaves = 0;

function myAvatarText(key, fallback) {
    return window.t ? window.t(key) : fallback;
}

/** 这一页的 showMessage 只显示导入的进度和失败，别的会被悄悄丢掉，所以换头像出错用共用弹窗说 */
function tellMyAvatarProblem(key, fallback) {
    return showAlert(myAvatarText(key, fallback), myAvatarText('character.myAvatar', '我的头像'));
}

/** 名字和悬停提示都跟着界面语言走 */
function labelMyAvatarControl(element, key, fallback) {
    element.title = myAvatarText(key, fallback);
    element.setAttribute('aria-label', element.title);
    element.setAttribute('data-i18n-title', key);
    element.setAttribute('data-i18n-aria', key);
}

async function loadMyAvatar() {
    const request = ++_myAvatarSent;
    try {
        const response = await fetch(MY_AVATAR_ENDPOINT, { cache: 'no-store' });
        const body = response.ok ? await response.json() : null;
        // 读不到就保持原样
        if (!body || !body.success || request < _myAvatarApplied) return;
        _myAvatarApplied = request;
        _myAvatar = body;
        if (!_myAvatarPendingSaves) renderMyAvatar();
    } catch (error) {
        console.error('加载头像失败:', error);
    }
}

/** 告诉别的页面重读头像：换了头像，或者档案改了（没选过头像时，默认那张跟着性别走） */
function announceMyAvatarChange() {
    if (_myAvatarChannel) _myAvatarChannel.postMessage({});
}

function renderMyAvatar() {
    const photo = document.getElementById('master-profile-photo');
    const picker = document.getElementById('master-avatar-picker');
    if (!photo || !picker || !_myAvatar) return;

    const current = photo.querySelector('img');
    if (!_myAvatar.url) {
        if (current) photo.replaceChildren(NekoIcons.create('user', { entry: true, className: 'nk-icon--lg' }));
    } else if (!current || current.getAttribute('src') !== _myAvatar.url) {
        const image = new Image();
        image.alt = '';
        image.draggable = false;
        // 新图解出来了再换上，中间不闪空
        image.onload = () => {
            if (_myAvatar.url === image.getAttribute('src')) photo.replaceChildren(image);
        };
        image.src = _myAvatar.url;
    }

    const focused = picker.contains(document.activeElement) ? document.activeElement.dataset.avatarControl : '';
    picker.setAttribute('role', 'group');
    picker.setAttribute('aria-label', myAvatarText('character.myAvatar', '我的头像'));
    picker.setAttribute('data-i18n-aria', 'character.myAvatar');
    picker.hidden = false;

    // 一排三个：两张预制，第三格是自己的图；还没传过就是加号
    picker.replaceChildren(
        ..._myAvatar.presets.map(preset => createMyAvatarOption(preset.id, preset.url)),
        _myAvatar.custom_url ? createMyAvatarCustomOption() : createMyAvatarUploadButton(),
    );
    if (focused) picker.querySelector(`[data-avatar-control="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
}

function createMyAvatarOption(id, url) {
    const option = document.createElement('label');
    option.className = 'master-avatar-option';
    const input = document.createElement('input');
    input.type = 'radio';
    input.name = 'master-avatar';
    input.value = id;
    input.dataset.avatarControl = id;
    // 没选过的人看到的默认那张，也算现在这张
    input.checked = _myAvatar.choice === id || (_myAvatar.choice === 'default' && _myAvatar.url === url);
    const [key, fallback] = MY_AVATAR_LABELS[id] || [];
    if (key) labelMyAvatarControl(input, key, fallback);
    input.addEventListener('change', () => {
        saveMyAvatar('', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ choice: id }),
        });
    });
    const image = document.createElement('img');
    image.src = url;
    image.alt = '';
    image.draggable = false;
    option.append(input, image);
    if (key) option.title = input.title;
    return option;
}

function createMyAvatarCustomOption() {
    // 记住这一格画的是哪张：删的就是它。别处已经换了新图时，后端会拒绝，不会误删新的
    const picture = new URL(_myAvatar.custom_url, window.location.origin);
    const wrapper = document.createElement('span');
    wrapper.className = 'master-avatar-custom';
    const edit = document.createElement('button');
    edit.type = 'button';
    edit.className = 'master-avatar-edit';
    edit.dataset.avatarControl = 'mine';
    edit.append(NekoIcons.create('edit', { className: 'nk-icon--xs' }));
    labelMyAvatarControl(edit, 'character.avatarEdit', '换掉或删掉这张图');
    edit.addEventListener('click', async () => {
        const choice = await showDecisionPrompt({
            title: myAvatarText('character.avatarCustom', '我自己的图'),
            message: myAvatarText('character.avatarEditPrompt', '要换一张，还是删掉？删掉后找不回来。'),
            dismissValue: null,
            closeOnClickOutside: true,
            closeOnEscape: true,
            buttons: [
                { value: null, text: myAvatarText('character.cancel', '取消'), variant: 'secondary' },
                { value: 'remove', text: myAvatarText('common.delete', '删除'), variant: 'danger' },
                { value: 'replace', text: myAvatarText('character.avatarReplace', '换一张'), variant: 'primary' },
            ],
        });
        if (choice === 'replace') pickMyAvatarFile();
        if (choice === 'remove') await saveMyAvatar('/image' + picture.search, { method: 'DELETE' });
    });
    wrapper.append(createMyAvatarOption('custom', _myAvatar.custom_url), edit);
    return wrapper;
}

function createMyAvatarUploadButton() {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'master-avatar-upload';
    button.dataset.avatarControl = 'mine';
    button.append(NekoIcons.create('plus'));
    labelMyAvatarControl(button, 'character.avatarUpload', '用自己的图');
    button.addEventListener('click', pickMyAvatarFile);
    return button;
}

function pickMyAvatarFile() {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = 'image/png,image/jpeg,image/webp,image/gif,image/bmp';
    input.addEventListener('change', () => {
        if (input.files && input.files[0]) uploadMyAvatar(input.files[0]);
    });
    input.click();
}

async function uploadMyAvatar(file) {
    const limits = (_myAvatar && _myAvatar.limits) || {};
    const tooLarge = () => tellMyAvatarProblem('character.avatarTooLarge', '图片太大了，请换一张 10 MB 以内、尺寸小一点的');
    if (limits.source_max_bytes && file.size > limits.source_max_bytes) {
        tooLarge();
        return;
    }
    let picture;
    try {
        picture = await openMyAvatarCropper(file, limits.normalized_size || 320, limits.source_max_pixels);
    } catch (error) {
        if (error && error.code === 'too-many-pixels') tooLarge();
        else tellMyAvatarProblem('character.avatarUnreadable', '这张图打不开，换一张试试');
        return;
    }
    if (!picture) return;
    await saveMyAvatar('/image', { method: 'PUT', headers: { 'Content-Type': 'image/png' }, body: picture });
}

/** 一次存一个，后点的排在后面，最后停在用户最后选的那张。全存完才重画，中途选中的那一颗不来回跳 */
function saveMyAvatar(path, options) {
    _myAvatarPendingSaves += 1;
    _myAvatarSaves = _myAvatarSaves.then(() => sendMyAvatar(path, options));
    return _myAvatarSaves;
}

/** 存一次改动。没存上就把选中的那一颗拨回真正在用的那张 */
async function sendMyAvatar(path, options) {
    const request = ++_myAvatarSent;
    let failed = false;
    try {
        const response = await _charTransferMutationFetch(MY_AVATAR_ENDPOINT + path, options);
        const body = await response.json().catch(() => null);
        if (!response.ok || !body || !body.success) throw new Error((body && (body.code || body.error)) || `HTTP ${response.status}`);
        _myAvatar = body;
        // 写的时候又起了一次读（填完信息马上点头像，自动保存会重读）：那次读到的可能是旧的，作废重读
        const overlapped = request !== _myAvatarSent;
        _myAvatarApplied = ++_myAvatarSent;
        if (overlapped) loadMyAvatar();
        announceMyAvatarChange();
    } catch (error) {
        console.error('保存头像失败:', error);
        failed = true;
        // 没拿到回应不等于没存上（也可能图已经被别的页面换掉），以后端为准重读一次
        loadMyAvatar();
    }
    _myAvatarPendingSaves -= 1;
    if (!_myAvatarPendingSaves) renderMyAvatar();
    if (failed) tellMyAvatarProblem('character.avatarSaveFailed', '头像没换成，请再试一次');
}
