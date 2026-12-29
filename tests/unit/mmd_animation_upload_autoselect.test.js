// After a VMD upload the model manager should select the uploaded animation.
// The options are built by the real loadMMDAnimations() from a list payload
// shaped like GET /api/model/mmd/animations, and the upload result is shaped
// like POST /api/model/mmd/upload_animation, so a mismatch between what the
// list stores and what the upload returns fails here.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const PROJECT_ROOT = path.resolve(__dirname, '..', '..');
const PAGE_CONTROLLER_JS = path.join(
    PROJECT_ROOT, 'static', 'js', 'model_manager', 'page-controller.js');
const source = fs.readFileSync(PAGE_CONTROLLER_JS, 'utf8');

class FakeOption {
    constructor() {
        this.value = '';
        this.textContent = '';
        this.attrs = {};
    }
    setAttribute(name, value) { this.attrs[name] = String(value); }
    getAttribute(name) { return Object.hasOwn(this.attrs, name) ? this.attrs[name] : null; }
}

class FakeSelect {
    constructor() {
        this.options = [];
        this.disabled = true;
        this.selectedIndex = -1;
    }
    set innerHTML(_html) {
        // loadMMDAnimations() resets the select with a single placeholder option.
        const placeholder = new FakeOption();
        this.options = [placeholder];
        this.selectedIndex = 0;
    }
    appendChild(option) { this.options.push(option); }
    // Like HTMLSelectElement: an unknown value selects nothing.
    get value() {
        const selected = this.options[this.selectedIndex];
        return selected ? selected.value : '';
    }
    set value(next) {
        this.selectedIndex = this.options.findIndex(opt => opt.value === String(next));
    }
}

function loadMMDAnimationHelpers(listPayload) {
    const start = source.indexOf('function findUploadedMMDAnimationOption(');
    const end = source.indexOf('function updateMMDAnimationDropdown(', start);
    assert.ok(start >= 0 && end > start, 'MMD animation upload-selection helper block not found');
    const select = new FakeSelect();
    const sandbox = {
        RequestHelper: { fetchJson: async () => listPayload },
        document: { createElement: () => new FakeOption() },
        t: (_key, fallback) => fallback,
        console,
        mmdAnimations: [],
        mmdAnimationSelect: select,
        mmdAnimationSelectBtn: null,
        updateMMDAnimationDropdown() {},
        updateMMDAnimationSelectButtonText() {},
    };
    vm.createContext(sandbox);
    vm.runInContext(source.slice(start, end) + `
        globalThis.helpers = { findUploadedMMDAnimationOption, loadMMDAnimations };`, sandbox);
    return { helpers: sandbox.helpers, select };
}

// Mirrors get_mmd_animations() / _handle_mmd_file_upload() in main_routers/mmd_router.py.
function listEntry(dirUrl, filename) {
    return {
        name: filename.replace(/\.vmd$/, ''),
        filename,
        url: `${dirUrl}/${filename}`,
        type: 'vmd',
        size: 1,
    };
}

function uploadResult(filename) {
    return {
        success: true,
        message: `VMD 动画 ${filename} 上传成功`,
        filename,
        file_path: `/user_mmd/animation/${filename}`,
    };
}

const NAMES = [
    'dance.vmd',
    'my dance.vmd',
    '待机动作.vmd',
    'take#2.vmd',
    '100%.vmd',
    '舞 #1 50%.vmd',
];

for (const filename of NAMES) {
    test(`uploaded VMD "${filename}" is selected after the list reloads`, async () => {
        const others = [listEntry('/user_mmd/animation', 'other.vmd')];
        const uploaded = listEntry('/user_mmd/animation', filename);
        const { helpers, select } = loadMMDAnimationHelpers({
            success: true,
            animations: [...others, uploaded],
        });
        await helpers.loadMMDAnimations();

        const match = helpers.findUploadedMMDAnimationOption(select.options, uploadResult(filename));
        assert.ok(match, `no option matched upload of ${filename}`);
        // The list keeps the raw URL; escaping only happens when the player loads it.
        assert.equal(match.value, `/user_mmd/animation/${filename}`);
    });
}

test('uploaded VMD wins over a built-in animation with the same file name', async () => {
    const filename = 'shared name.vmd';
    const { helpers, select } = loadMMDAnimationHelpers({
        success: true,
        animations: [
            listEntry('/static/mmd/animation', filename),
            listEntry('/user_mmd/animation', filename),
        ],
    });
    await helpers.loadMMDAnimations();

    const match = helpers.findUploadedMMDAnimationOption(select.options, uploadResult(filename));
    assert.ok(match);
    assert.equal(match.value, '/user_mmd/animation/shared name.vmd');
});

test('no match leaves the caller to restore the previous selection', async () => {
    const { helpers, select } = loadMMDAnimationHelpers({
        success: true,
        animations: [listEntry('/user_mmd/animation', 'other.vmd')],
    });
    await helpers.loadMMDAnimations();

    assert.equal(helpers.findUploadedMMDAnimationOption(select.options, uploadResult('missing.vmd')), null);
    assert.equal(helpers.findUploadedMMDAnimationOption(select.options, { success: true }), null);
    assert.equal(helpers.findUploadedMMDAnimationOption(select.options, null), null);
    // Placeholder / "no motion" options have values '' and '_no_motion_' and must never match.
    assert.equal(helpers.findUploadedMMDAnimationOption(select.options, { file_path: '' }), null);
});

// Drives the real VMD upload change handler: the list reload, the selection
// assignment and the button-text refresh all run from page-controller.js.
function loadVmdUploadHandler({ listBefore, listAfter, uploadResponse, modelLoaded = true }) {
    const helpersStart = source.indexOf('function findUploadedMMDAnimationOption(');
    const helpersEnd = source.indexOf('function updateMMDAnimationDropdown(', helpersStart);
    // Located by code, not by the surrounding comments.
    const handlerStart = source.indexOf(
        "if (mmdAnimationFileUpload) {\n        mmdAnimationFileUpload.addEventListener('change'");
    const handlerEnd = source.indexOf('if (uploadMmdAnimationBtn) {', handlerStart);
    assert.ok(helpersStart >= 0 && helpersEnd > helpersStart, 'MMD animation helper block not found');
    assert.ok(handlerStart >= 0 && handlerEnd > handlerStart, 'VMD upload handler block not found');

    const select = new FakeSelect();
    let listPayload = listBefore;
    let changeHandler = null;
    const buttonTextUpdates = [];
    const notices = [];
    const sandbox = {
        RequestHelper: { fetchJson: async () => listPayload },
        document: { createElement: () => new FakeOption() },
        t: (_key, fallback) => fallback,
        console,
        window: { _modelManagerCharacterName: 'B', wardrobeCardUid: () => 'replacement', mmdManager: modelLoaded ? { currentModel: {} } : null },
        FormData: class { append() {} },
        modelManagerMutationFetch: async () => {
            listPayload = listAfter;
            return { json: async () => uploadResponse };
        },
        showStatus(message) { notices.push(message); },
        setControlsDisabled() {},
        mmdAnimations: [],
        mmdAnimationSelect: select,
        mmdAnimationSelectBtn: null,
        uploadMmdAnimationBtn: null,
        // Disabled by default in templates/model_manager.html.
        playMmdAnimationBtn: { disabled: true },
        getMmdSettingsUid: () => null,
        characterRevision: 1,
        manualMmdOwner: {name:'B', uid:'original', revision:1},
        getSelectedIdleAnimations: () => [],
        loadMmdIdleAnimationOptions: async ({catalog}) => {
            assert.equal(catalog, await listAfter);
            return true;
        },
        mmdMotionSelection: null,
        isMmdAnimationUploading: false,
        isMmdAnimationPlaying: false,
        pendingMmdPreview: null,
        mmdAnimationFileUpload: {
            value: '',
            addEventListener(type, handler) {
                if (type === 'change') changeHandler = handler;
            },
        },
        updateMMDAnimationDropdown() {},
        updateMMDAnimationSelectButtonText() {
            buttonTextUpdates.push(select.value);
        },
    };
    vm.createContext(sandbox);
    vm.runInContext(
        source.slice(helpersStart, helpersEnd) + source.slice(handlerStart, handlerEnd)
            + '\nglobalThis.helpers = { loadMMDAnimations };',
        sandbox,
    );
    assert.equal(typeof changeHandler, 'function', 'VMD upload handler was not registered');
    return {
        select,
        buttonTextUpdates,
        notices,
        playButton: sandbox.playMmdAnimationBtn,
        get playing() { return sandbox.isMmdAnimationPlaying; },
        set loading(value) { if (value) sandbox.beginMmdPreview(); },
        switchModel() { sandbox.window.mmdManager.currentModel = {}; },
        set playing(value) { sandbox.isMmdAnimationPlaying = value; },
        choose(value) {
            select.value = value;
            sandbox.mmdMotionSelection = {value};
        },
        switchCharacter() { sandbox.characterRevision++; },
        get uploadOwner() { return sandbox.mmdMotionSelection?.owner; },
        loadInitialList: () => sandbox.helpers.loadMMDAnimations(),
        upload: filename => changeHandler({ target: { files: [{ name: filename }] } }),
    };
}

test('VMD upload does not select the previous character’s motion after a switch', async () => {
    const previous = listEntry('/user_mmd/animation', 'previous.vmd');
    const uploaded = listEntry('/user_mmd/animation', 'new.vmd');
    let finish;
    const page = loadVmdUploadHandler({
        listBefore: { success: true, animations: [previous] },
        listAfter: new Promise(resolve => { finish = resolve; }),
        uploadResponse: uploadResult('new.vmd'),
    });
    await page.loadInitialList();
    page.select.value = previous.url;
    const uploading = page.upload('new.vmd');
    await new Promise(resolve => setImmediate(resolve));
    page.switchCharacter();
    finish({success:true,animations:[previous,uploaded]});
    await uploading;
    assert.equal(page.select.value,previous.url);
    assert.equal(page.uploadOwner,undefined);
});

for (const playing of [true, false]) {
    test('VMD upload preserves a playback '+(playing ? 'start' : 'stop')+' during refresh', async () => {
        const previous = listEntry('/user_mmd/animation', 'previous.vmd');
        const uploaded = listEntry('/user_mmd/animation', 'new.vmd');
        let finish;
        const page = loadVmdUploadHandler({
            listBefore: { success: true, animations: [previous] },
            listAfter: new Promise(resolve => { finish = resolve; }),
            uploadResponse: uploadResult('new.vmd'),
        });
        await page.loadInitialList();
        page.select.value = previous.url;
        page.playing = !playing;
        const upload = page.upload('new.vmd');
        await new Promise(resolve => setImmediate(resolve));
        page.playing = playing;
        finish({ success: true, animations: [previous, uploaded] });
        await upload;
        assert.equal(page.playing, playing);
        assert.equal(page.select.value, playing ? previous.url : uploaded.url);
        assert.equal(page.buttonTextUpdates.at(-1), page.select.value);
        assert.match(page.notices.at(-1), /上传成功/);
    });
}

test('VMD upload ignores a pending preview for the previous model', async () => {
    const current = listEntry('/user_mmd/animation', 'current.vmd');
    const uploaded = listEntry('/user_mmd/animation', 'new.vmd');
    const page = loadVmdUploadHandler({
        listBefore: { success: true, animations: [current] },
        listAfter: { success: true, animations: [current, uploaded] },
        uploadResponse: uploadResult('new.vmd'),
    });
    await page.loadInitialList();
    page.choose(current.url);
    page.loading = true;
    page.switchModel();
    await page.upload('new.vmd');
    assert.equal(page.select.value, uploaded.url);
    assert.equal(page.playing, false);
});

for (const state of ['playing', 'loading']) {
    test('VMD upload keeps the selected motion while a preview is '+state, async () => {
        const current = listEntry('/user_mmd/animation', 'current.vmd');
        const uploaded = listEntry('/user_mmd/animation', 'new.vmd');
        const page = loadVmdUploadHandler({
            listBefore: { success: true, animations: [current] },
            listAfter: { success: true, animations: [current, uploaded] },
            uploadResponse: uploadResult('new.vmd'),
        });
        await page.loadInitialList();
        page.choose(current.url);
        page.playButton.disabled = false;
        page.playing = state === 'playing';
        page.loading = state === 'loading';
        await page.upload('new.vmd');
        assert.equal(page.select.value, current.url);
        assert.equal(page.buttonTextUpdates.at(-1), current.url);
        assert.equal(page.playing, state === 'playing');
        assert.equal(page.playButton.disabled, false);
        assert.equal(page.uploadOwner, undefined);
        assert.ok(page.select.options.some(option => option.value === uploaded.url));
        assert.match(page.notices.at(-1), /上传成功/);
    });
}

test('VMD upload does not replace a newer manual selection', async () => {
    const manual = listEntry('/user_mmd/animation', 'manual.vmd');
    const uploaded = listEntry('/user_mmd/animation', 'new.vmd');
    let finish;
    const page = loadVmdUploadHandler({
        listBefore: { success: true, animations: [manual] },
        listAfter: new Promise(resolve => { finish = resolve; }),
        uploadResponse: uploadResult('new.vmd'),
    });
    await page.loadInitialList();
    const upload = page.upload('new.vmd');
    await new Promise(resolve => setImmediate(resolve));
    page.choose(manual.url);
    finish({ success: true, animations: [manual, uploaded] });
    await upload;
    assert.equal(page.select.value, manual.url);
    assert.equal(page.buttonTextUpdates.at(-1), manual.url);
    assert.equal(page.uploadOwner, undefined);
});

test('superseded VMD upload refresh still reports success without changing selection', async () => {
    let finish;
    const page = loadVmdUploadHandler({
        listBefore: { success: true, animations: [] },
        listAfter: new Promise(resolve => { finish = resolve; }),
        uploadResponse: uploadResult('new.vmd'),
    });
    const upload = page.upload('new.vmd');
    await new Promise(resolve => setImmediate(resolve));
    const newer = page.loadInitialList();
    finish({ success: true, animations: [listEntry('/user_mmd/animation', 'new.vmd')] });
    await Promise.all([upload, newer]);
    assert.equal(page.uploadOwner, undefined);
    assert.equal(page.select.value, '');
    assert.equal(page.playButton.disabled, true);
    assert.ok(page.buttonTextUpdates.every(value => value === ''));
    assert.match(page.notices.at(-1), /上传成功/);
});

for (const filename of NAMES) {
    test(`upload handler selects the uploaded VMD "${filename}"`, async () => {
        const previous = listEntry('/user_mmd/animation', 'previous.vmd');
        const uploaded = listEntry('/user_mmd/animation', filename);
        const page = loadVmdUploadHandler({
            listBefore: { success: true, animations: [previous] },
            listAfter: { success: true, animations: [previous, uploaded] },
            uploadResponse: uploadResult(filename),
        });
        await page.loadInitialList();
        page.select.value = previous.url;
        page.buttonTextUpdates.length = 0;

        await page.upload(filename);

        assert.equal(page.uploadOwner?.uid, 'original');
        assert.equal(page.select.value, `/user_mmd/animation/${filename}`);
        assert.equal(page.buttonTextUpdates.at(-1), `/user_mmd/animation/${filename}`);
        // The play button starts disabled (nothing previewed yet) and must be usable now.
        assert.equal(page.playButton.disabled, false);
    });
}

test('upload handler restores the previous selection when the upload is not listed', async () => {
    const previous = listEntry('/user_mmd/animation', 'previous.vmd');
    const page = loadVmdUploadHandler({
        listBefore: { success: true, animations: [previous] },
        // e.g. an upload the list endpoint does not return
        listAfter: { success: true, animations: [previous] },
        uploadResponse: uploadResult('unlisted.vmd'),
    });
    await page.loadInitialList();
    page.select.value = previous.url;
    page.buttonTextUpdates.length = 0;

    await page.upload('unlisted.vmd');

    assert.equal(page.select.value, previous.url);
    assert.equal(page.buttonTextUpdates.at(-1), previous.url);
    // Fallback path keeps the play button state it had before the upload.
    assert.equal(page.playButton.disabled, true);
});

const NORMALIZATION_CASES = [
    // HFS+ lists names decomposed while the upload result keeps the browser's NFC.
    { label: 'list NFD, upload NFC', listForm: 'NFD', uploadForm: 'NFC' },
    // Some browsers on macOS send decomposed names; the list may hold the composed form.
    { label: 'list NFC, upload NFD', listForm: 'NFC', uploadForm: 'NFD' },
];

for (const { label, listForm, uploadForm } of NORMALIZATION_CASES) {
    test(`upload handler matches across Unicode normalization (${label})`, async () => {
        const base = 'café 待机.vmd';
        const listed = base.normalize(listForm);
        const uploaded = base.normalize(uploadForm);
        assert.notEqual(listed, uploaded);
        const page = loadVmdUploadHandler({
            listBefore: { success: true, animations: [] },
            listAfter: { success: true, animations: [listEntry('/user_mmd/animation', listed)] },
            uploadResponse: uploadResult(uploaded),
        });
        await page.loadInitialList();

        await page.upload(uploaded);

        // The option keeps the listed (on-disk) spelling so loading requests the real file.
        assert.equal(page.select.value, `/user_mmd/animation/${listed}`);
        assert.equal(page.playButton.disabled, false);
    });
}

for (const uploadForm of ['NFC', 'NFD']) {
    test(`upload handler prefers the exact spelling when both are listed (upload ${uploadForm})`, async () => {
        // Linux keeps both spellings as separate files; list the other one first.
        const base = 'café.vmd';
        const uploaded = base.normalize(uploadForm);
        const other = base.normalize(uploadForm === 'NFC' ? 'NFD' : 'NFC');
        const page = loadVmdUploadHandler({
            listBefore: { success: true, animations: [] },
            listAfter: {
                success: true,
                animations: [
                    listEntry('/user_mmd/animation', other),
                    listEntry('/user_mmd/animation', uploaded),
                ],
            },
            uploadResponse: uploadResult(uploaded),
        });
        await page.loadInitialList();

        await page.upload(uploaded);

        assert.equal(page.select.value, `/user_mmd/animation/${uploaded}`);
    });
}

test('upload handler keeps the play button disabled while no MMD model is loaded', async () => {
    const uploaded = listEntry('/user_mmd/animation', 'dance.vmd');
    const page = loadVmdUploadHandler({
        listBefore: { success: true, animations: [] },
        listAfter: { success: true, animations: [uploaded] },
        uploadResponse: uploadResult('dance.vmd'),
        modelLoaded: false,
    });
    await page.loadInitialList();

    await page.upload('dance.vmd');

    // Still selected; the model load path enables the button once it finishes.
    assert.equal(page.select.value, uploaded.url);
    assert.equal(page.playButton.disabled, true);
});
