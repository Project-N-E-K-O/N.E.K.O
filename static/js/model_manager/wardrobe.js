(() => {
    const picker = document.querySelector('#model-select');
    const panel = document.querySelector('#sidebar');
    const forms = panel.querySelector('.holo-forms');
    const rail = document.querySelector('.holo-rail');
    let touchHost;
    const controls = document.querySelector('#sidebar-controls');
    const tr = (key, values) => window.i18next?.isInitialized
        ? window.i18next.t('wardrobe.' + key, values) : '';
    const liveEditor = window.createLiveEditors(panel, tr, framePreview);
    const labels = ['model','pose','mood','face','stats'];
    const status = document.querySelector('#status');
    new MutationObserver(() => {
        status.getAnimations().forEach(animation => {
            if (animation.animationName === 'salon-status') animation.currentTime = 0;
        });
    }).observe(document.querySelector('#status-text'), {childList:true, subtree:true});

    let moodFrame;
    const is3D = () => panel.classList.contains('mode-vrm');
    const models = panel.querySelector('#vrm-model-select');
    const formats = panel.querySelectorAll('[data-format]');
    const touchShortcut = rail.children[1];
    const face = rail.querySelector('[data-target="#parameter-editor-btn"]');
    const lightIcon = face.querySelector('svg:last-of-type');
    const faceIcon = face.querySelector("svg");


    function syncFormats() {
        for (const button of formats) {
            const format = button.dataset.format;
            button.disabled = models.disabled || !models.querySelector(`option[data-sub-type="${format}"]:not(:disabled)`);
            button.setAttribute('aria-pressed', String(models.selectedOptions[0]?.dataset.subType === format));
        }
    }
    for (const button of formats) {
        button.onclick = () => {
            const format = button.dataset.format;
            if (models.selectedOptions[0]?.dataset.subType === format) return;
            const option = models.querySelector(`option[data-sub-type="${format}"]:not(:disabled)`);
            if (!option || models.disabled) return;
            models.value = option.value;
            models.dispatchEvent(new Event('change', { bubbles:true }));
        };
    }
    const formatObserver = new MutationObserver(syncFormats);
    formatObserver.observe(models, {childList:true, subtree:true, attributes:true});
    formatObserver.observe(panel.querySelector('#vrm-model-select-text'), {childList:true, subtree:true});
    models.addEventListener('change', syncFormats);
    window.addEventListener('neko-model-manager-mode-set', syncFormats);
    syncFormats();

    const pngRail = document.querySelector('.png-rail');
    const pngContainer = document.querySelector('#pngtuber-container');
    const placement = panel.querySelector('.png-placement');
    const isPNG = () => panel.classList.contains('mode-pngtuber');

    let pngReady = false;
    function pngManager() {
        const manager = window.pngtuberManager;
        return isPNG() && pngReady && manager?.image && manager.config && !picker.disabled &&
            picker.selectedOptions[0]?.dataset.optionalUnavailable !== 'true' ? manager : null;
    }
    function updatePlacement() {
        const manager = pngManager();
        const current = manager?.getActivePlacement();
        const coords = manager?.getRenderPlacement(current);
        for (const row of placement.querySelectorAll('[data-placement]')) {
            const field = row.dataset.placement;
            const value = coords?.[field];
            row.querySelector('output').textContent = !coords ? '—' : field === 'scale'
                ? Math.round(value * 100) + '%' : Math.round(value) + ' px';
        }
        placement.querySelectorAll('button').forEach(btn => btn.disabled = !manager);
    }
    function centerPNG(reset = false) {
        const manager = window.pngtuberManager;
        const pos = !reset && manager?.config && manager.getRenderPlacement(manager.getActivePlacement());
        // A temporary viewport shift must never be written to the desktop placement.
        pngContainer.style.setProperty('--png-center-x', -(pos?.offsetX || 0) + 'px');
        pngContainer.style.setProperty('--png-center-y', -(pos?.offsetY || 0) + 'px');
    }
    placement.addEventListener('click', event => {
        const button = event.target.closest('button');
        const manager = pngManager();
        if (!button || !manager) return;
        centerPNG(true);
        manager.beginModelManagerPositionEditing();
        const {scale, offsetX, offsetY} = manager.getActivePlacement();
        const step = Number(button.dataset.step);
        const field = button.closest('[data-placement]')?.dataset.placement;
        if (field === 'scale') manager.setActiveScale(scale + step * .05);
        else if (field === 'offsetX') manager.setActiveOffsets(offsetX + step * 10, offsetY);
        else if (field === 'offsetY') manager.setActiveOffsets(offsetX, offsetY + step * 10);
        else {
            manager.setActiveScale(1);
            manager.setActiveOffsets(0, 0);
        }
        manager.applyTransform();
        if (manager.isLayeredActive()) manager.drawLayeredState();
        window.stageModelManagerPNGTuberPlacement(manager.config);
    });
    window.addEventListener('pngtuber-model-loading', () => {
        pngReady = false;
        updatePlacement();
    });
    window.addEventListener('pngtuber-model-loaded', () => {
        pngReady = isPNG();
        centerPNG(true);
        updatePlacement();
    });
    window.addEventListener('wardrobe:png-placement', updatePlacement);
    new MutationObserver(updatePlacement).observe(picker, {attributes:true, attributeFilter:['disabled']});

    let framedCamera;
    let previousType;
    const artwork = new Set(['yui-lolita', 'yui-origin', 'yui-sister', 'mao_pro']);
    const portraits = new Map();
    let target = '';
    let roster = {};
    let skinOptions = [];

    // Appearance groups belong to the editing target, not the active chat session.
    const intent = panel.querySelector('.salon-intent');
    const addRole = panel.querySelector('.salon-add');
    const addSkin = panel.querySelector('.skin-add');
    const choices = new WeakMap();
    // The combined VRM/MMD select recreates its option nodes on format changes.
    let pendingPreview;
    let deferredPreview;
    let groups = [];
    let activeGroup;
    let addMode = '';
    let stripSignature = '';
    const family = () => is3D() ? 'live3d' : isPNG() ? 'pngtuber' : 'live2d';
    const selector = () => is3D() ? models : picker;
    const cardUid = name => roster[name]?._reserved?.character_uid || roster[name]?.character_uid || '';
    window.wardrobeCardUid = cardUid;
    const groupKey = (name, mode = family(), uid = cardUid(name)) => 'neko.wardrobe.' + mode +
        (uid ? '.v2:' + uid : '.v1:' + name);
    let groupSnapshot = null;
    let pendingTransfer = null;
    function modelKey(option) {
        if (!option) return;
        if (option.dataset.subType) return option.dataset.subType + ':' + option.value;
        if (option.dataset.modelType === 'pngtuber') return 'png:' + (option.dataset.url || option.value);
        return option.dataset.modelPath || option.value;
    }
    function catalog() {
        return Array.from(selector().options).filter(o => o.value && !o.disabled &&
            (is3D() ? ['vrm','mmd'].includes(o.dataset.subType) :
                o.dataset.modelType === family() && o.dataset.optionalUnavailable !== 'true'));
    }
    function parseGroups(raw, uidOwner = null) {
        const entries = JSON.parse(raw ?? '[]');
        if (!Array.isArray(entries) || !entries.every(g => typeof g?.name === 'string' &&
            Array.isArray(g.keys) && g.keys.every(k => typeof k === 'string'))) {
            throw new Error('Invalid wardrobe');
        }
        // The UID partition survives renames, including edits in a separate window.
        if (uidOwner) for (const entry of entries) {
            if (!entry.card || typeof entry.card !== 'string') continue;
            if (entry.name === entry.card) entry.name = uidOwner;
            entry.card = uidOwner;
        }
        return entries;
    }
    function readGroups(owner, previewOnly = false, {retryMigration = true, uid} = {}) {
        const key = groupKey(owner, family(), uid);
        const legacy = 'neko.wardrobe.' + family() + '.v1:' + owner;
        let raw = localStorage.getItem(key);
        let migration = null;
        if (raw === null && key !== legacy) {
            const old = localStorage.getItem(legacy);
            if (old !== null) {
                if (previewOnly) {
                    migration = { key: legacy, raw: old };
                } else {
                    const snapshot = {key, raw, migration:{key:legacy, raw:old}};
                    storeGroupRaw(snapshot, old);
                    try {
                        finishMigration(snapshot);
                    } catch (error) {
                        // A read can retry once with the latest version. Staged
                        // transfers must instead rebase their edits on retry.
                        if (retryMigration && error instanceof WardrobeConflictError) {
                            return readGroups(owner, false, {retryMigration:false});
                        }
                        throw error;
                    }
                    raw = old;
                }
            }
        }
        const entries = parseGroups(migration?.raw ?? raw, key !== legacy ? owner : null);
        return { key, raw, entries, migration };
    }
    function loadGroups(preview = null) {
        try {
            // Reuse the staged objects and their original storage revision on a
            // round trip through another model type. Retry tracks groups by identity.
            const draft = pendingTransfer;
            const resume = draft && draft.type === family() && draft.name === target &&
                (draft.detached || (draft.uid === (cardUid(target) || null) && draft.destination.key === groupKey(target)));
            groupSnapshot = preview || (resume ? draft.destination : readGroups(target));
            groups = groupSnapshot.entries;
        } catch (error) {
            groupSnapshot = null;
            groups = [];
            console.warn('Cannot read wardrobe', error);
        }
        pendingPreview = null;
        activeGroup = null;
        stripSignature = '';
        skinOptions = [];
        forms.replaceChildren();
    }
    class WardrobeConflictError extends Error {}

    const previewPrefix = 'neko.skin.preview:';
    function storeGroupRaw(snapshot, raw, destination = null) {
        let previews;
        // Revision checks limit stale writes but cannot make localStorage
        // compare-and-set atomic across windows, including during rollback.
        for (;;) {
            if (!snapshot || (destination && localStorage.getItem(destination.key) !== destination.raw) ||
                (snapshot.migration && localStorage.getItem(snapshot.migration.key) !== snapshot.migration.raw) ||
                localStorage.getItem(snapshot.key) !== snapshot.raw) {
                throw new WardrobeConflictError('Wardrobe changed in another window');
            }
            try {
                localStorage.setItem(snapshot.key, raw);
                snapshot.raw = raw;
                return;
            } catch (error) {
                if (error.name !== 'QuotaExceededError') throw error;
                // Snapshot keys once so retries are bounded even if another
                // window is capturing portraits. Never evict user settings.
                previews ??= Array.from({length:localStorage.length}, (_, i) => localStorage.key(i))
                    .filter(key => key?.startsWith(previewPrefix));
                if (!previews.length) throw error;
                localStorage.removeItem(previews.pop());
            }
        }
    }

    function writeGroups(snapshot, entries, destination = null) {
        storeGroupRaw(snapshot, JSON.stringify(entries), destination);
        finishMigration(snapshot);
    }
    function finishMigration(snapshot) {
        const legacy = snapshot.migration;
        if (!legacy) return;
        if (localStorage.getItem(snapshot.key) !== snapshot.raw) {
            throw new WardrobeConflictError('UID wardrobe changed in another window');
        }
        const current = localStorage.getItem(legacy.key);
        // An older window can still save to the name partition during
        // publication. Only retract our unchanged copy so it cannot mask
        // the newer edit on reload. A missing key may already be migrated.
        if (current !== null && current !== legacy.raw) {
            if (localStorage.getItem(snapshot.key) === snapshot.raw) {
                localStorage.removeItem(snapshot.key);
                snapshot.raw = null;
            }
            throw new WardrobeConflictError('Legacy wardrobe changed in another window');
        }
        if (current !== null) localStorage.removeItem(legacy.key);
        snapshot.migration = null;
    }
    function groupWriteFailed(error) {
        console.warn('Cannot store wardrobe', error);
        // Keep ordinary selections usable when local storage is full or unreadable.
        // Concurrent ownership changes must still invalidate the stale snapshot.
        if (pendingTransfer || error instanceof WardrobeConflictError ||
            (groupSnapshot && groupSnapshot.key !== groupKey(target))) loadGroups();
        window.dispatchEvent(new CustomEvent('wardrobe:error', {detail:tr('retry')}));
    }
    // Only one link can await source cleanup in this window.
    let deferredDestination = null;
    function persistGroups() {
        try {
            if (pendingTransfer?.detached && groupSnapshot === pendingTransfer.destination) return true;
            if (groupSnapshot?.key !== groupKey(target)) throw new Error('Wardrobe owner changed');
            // Selecting a different skin can also persist groups while linking.
            // Keep all edits to this staged snapshot local until the model PUT succeeds.
            if (pendingTransfer?.destination !== groupSnapshot) {
                // Advance only from our own last publication. A reload after a
                // foreign edit must not silently authorize deleting the source.
                const ours = deferredDestination?.key === groupSnapshot.key
                    && deferredDestination.raw === groupSnapshot.raw;
                writeGroups(groupSnapshot, groups);
                if (ours) deferredDestination.raw = groupSnapshot.raw;
            }
            return true;
        } catch (error) {
            groupWriteFailed(error);
            return false;
        }
    }
    function thumbnail(key) {
        if (!portraits.has(key)) {
            try {
                const url = localStorage.getItem(previewPrefix + key);
                if (url?.startsWith('data:image/webp')) portraits.set(key, url);
            } catch { /* Optional browser cache. */ }
        }
        return portraits.get(key);
    }
    const bindingButton = panel.querySelector('.salon-binding');
    function ownedGroup() {
        return groups.find(group => group.card === target);
    }
    function savedOptions(options, owner = target) {
        return (window.wardrobeSavedOptions?.(roster[owner], family(), binding(owner)) || [])
            .filter(option => options.includes(option));
    }
    function initGroups(options) {
        if (!options.length) return;
        // A replacement card's saved model must not absorb a recovered group.
        const saved = pendingTransfer?.detached && pendingTransfer.destination === groupSnapshot
            ? [] : savedOptions(options);
        let owned = ownedGroup();
        if (!owned) {
            // Old groups only carried display names. Only migrate the original YUI
            // collection and exact saved model keys, never infer owners from labels.
            if (family() === 'live2d' && target === 'YUI' && groups[0]?.name === target) {
                owned = groups[0];
                owned.card = target;
            } else {
                owned = {name:target, card:target, keys:[]};
                if (!groups.length && target === 'YUI' && family() === 'live2d') {
                    owned.keys = options.filter(o => ['yui-lolita','yui-origin','yui-sister'].includes(o.dataset.modelName)).map(modelKey);
                }
                groups.unshift(owned);
            }
        }
        for (const option of saved) {
            const key = modelKey(option);
            if (!owned.keys.includes(key)) mergeKeys(owned, [key]);
        }
        if (!groups.includes(activeGroup)) activeGroup = null;
        if (!activeGroup) {
            const selected = options.find(o => o.selected);
            activeGroup = groups.find(g => g.keys.includes(modelKey(selected))) || owned;
        }
    }
    function mergeKeys(owned, keys) {
        groups = mergeInto(groups, owned, keys);
        // mergeInto filters empty groups into a new array. Keep additions made
        // after that merge in the draft when switching away and back.
        if (groupSnapshot) groupSnapshot.entries = groups;
    }
    function mergeInto(entries, owned, keys) {
        owned.keys = [...new Set([...owned.keys, ...keys])];
        for (const group of entries) {
            if (group !== owned) group.keys = group.keys.filter(key => !keys.includes(key));
        }
        return entries.filter(g => g === owned || g.keys.length);
    }
    window.wardrobeHasRecoveryDraft = () => !!(pendingTransfer?.detached || pendingTransfer?.recovering);
    window.wardrobeHasForeignDraft = type => !!pendingTransfer && pendingTransfer.type !== type;
    window.wardrobeStagedOption = type => {
        if (switching || !pendingTransfer || pendingTransfer.type !== type || family() !== type ||
            pendingTransfer.destination !== groupSnapshot) return null;
        const options = catalog();
        const last = ownedGroup()?.last;
        return options.find(o => modelKey(o) === last) ||
            options.find(o => pendingTransfer.keys.includes(modelKey(o))) || null;
    };
    // A mode change dirties the page too. Only a successful manual selection
    // in this editing session can override a card's saved appearance.
    const manualSkins = new Map();
    window.clearWardrobeManualOptions = () => manualSkins.clear();
    window.wardrobeManualOption = type => {
        const draft = manualSkins.get(type);
        if (!draft || !target || switching || family() !== type || !wide.matches ||
            draft.owner !== groupKey(target, type)) return null;
        return catalog().find(option => modelKey(option) === draft.key) || null;
    };
    window.wardrobePreferredOption = type => {
        if (!target || switching || family() !== type || !wide.matches) return null;
        const options = catalog();
        initGroups(options);
        const draft = window.wardrobeStagedOption(type) || window.wardrobeManualOption(type);
        const owned = ownedGroup();
        if (draft || !owned) return draft;
        return savedOptions(options)[0] || options.find(o => modelKey(o) === owned.last)
            || options.find(o => owned.keys.includes(modelKey(o)));
    };
    function translateIntent() {
        if (!addMode || intent.hidden) return;
        const mode = addMode;
        intent.querySelector('strong').textContent = mode === 'skin'
            ? (tr('addSkin') + ' · ') + (activeGroup?.name || '')
            : mode === 'manage' ? (is3D() ? '3D ' : '') + (tr('models')) : (tr('addRole'));
    }
    function beginAdd(mode, expand = true) {
        if (family() === 'live2d') view('settings');
        else {
            view('looks', true);
        }
        addMode = mode;
        intent.hidden = false;
        translateIntent();
        if (!expand) return;
        const prefix = is3D() ? 'vrm' : 'live2d';
        const trigger = document.getElementById(prefix + '-model-select-btn');
        trigger.focus();
        requestAnimationFrame(() => {
            if (addMode === mode && !trigger.disabled && !document.getElementById(prefix + '-model-dropdown').offsetHeight) trigger.click();
        });
    }
    addRole.onclick = () => beginAdd('role');
    addSkin.onclick = () => beginAdd('skin');
    for (const select of [picker, models]) select.addEventListener('change', event => {
        if (select === selector()) {
            const choice = {mode:addMode, automatic:event.automaticModelSelection, group:event.detail?.wardrobeGroup || activeGroup, owner:target, family:family()};
            choices.set(event, choice);
            if (choice.family !== 'live2d') pendingPreview = {key:modelKey(select.selectedOptions[0]), choice};
        }
    }, true);
    window.addEventListener('wardrobe:model-chosen', ({detail:{option, change}}) => {
        if (touchHost) view('looks');
        commitChoice(option, choices.get(change));
    });
    window.addEventListener('wardrobe:preview-loaded', ({detail:{option, manual}}) => {
        if (!catalog().includes(option) || !option.selected) return;
        const choice = manual && pendingPreview?.key === modelKey(option) && pendingPreview.choice;
        if (choice) pendingPreview = null;
        if (switching || !target) deferredPreview = option;
        else if (choice) commitChoice(option, choice);
        else {
            restorePreview(option);
            sync();
        }
        capturePortrait(option);
    });
    function restorePreview(option) {
        const key = modelKey(option);
        initGroups(catalog());
        activeGroup = groups.find(g => g.keys.includes(key));
        if (!activeGroup) {
            activeGroup = {name:option.text, keys:[key]};
            groups.push(activeGroup);
        }
    }
    function commitChoice(option, choice) {
        if (!choice || !target || choice.owner !== target || choice.family !== family() || switching) return;
        const key = modelKey(option);
        initGroups(catalog());
        const existing = groups.find(g => g.keys.includes(key));
        if (groups.includes(choice.group) && (choice.mode === 'skin' || choice.group.keys.includes(key))) {
            activeGroup = choice.group;
        } else if (existing) {
            activeGroup = existing;
        } else {
            activeGroup = {name:option.text, keys:[]};
            groups.push(activeGroup);
        }
        if (choice.mode === 'skin' && activeGroup === ownedGroup()) {
            // Only explicit additions extend a staged transfer. Re-selecting a
            // skin already owned by the destination must not consume the source.
            if (pendingTransfer && pendingTransfer.destination === groupSnapshot &&
                choice.group === activeGroup && !activeGroup.keys.includes(key) && !pendingTransfer.keys.includes(key)) {
                pendingTransfer.keys.push(key);
            }
            mergeKeys(activeGroup, [key]);
        } else if (!activeGroup.keys.includes(key)) activeGroup.keys.push(key);
        activeGroup.last = key;
        if (!choice.automatic) manualSkins.set(choice.family, {owner:groupKey(target), key});
        if (!persistGroups()) return sync();
        if (choice.mode && addMode === choice.mode && choice.mode !== 'manage') view('looks');
        sync();
        if (choice.mode === 'role' && !activeGroup.card) showBinding();
    }

    function binding(name) {
        const config = roster[name];
        const live = config?._reserved?.avatar?.live2d ?? config?.avatar?.live2d ?? config?.live2d;
        const path = live?.model_path ?? live;
        if (typeof path !== 'string') return '';
        const parts = path.replaceAll('\\', '/').split('/');
        const id = parts.at(-2) || parts.at(-1).replace(/\.model3\.json$/i, '');
        try { return decodeURIComponent(id); } catch { return id; }
    }

    function reveal(row, item) {
        if (!item || !row.clientWidth) return;
        const offset = item.getBoundingClientRect().left - row.getBoundingClientRect().left;
        if (offset < 0) row.scrollLeft += offset - 4;
        else if (offset + item.offsetWidth > row.clientWidth) row.scrollLeft += offset + item.offsetWidth - row.clientWidth + 4;
    }

    function enableWheel(row) {
        row.addEventListener('wheel', event => {
            if (event.ctrlKey || event.shiftKey || event.deltaX || !event.deltaY || row.scrollWidth <= row.clientWidth) return;
            event.preventDefault();
            row.scrollLeft += Math.sign(event.deltaY) * Math.max(row.firstElementChild.offsetWidth, Math.abs(event.deltaY));
        }, {passive:false});
    }
    function carousel(row, prev, next) {
        enableWheel(row);
        function update() {
            prev.disabled = row.scrollLeft < 1;
            next.disabled = row.scrollLeft + row.clientWidth >= row.scrollWidth - 1;
        }
        row.addEventListener('scroll', update);
        new ResizeObserver(() => {
            reveal(row, row.querySelector('[aria-pressed=true]'));
            update();
        }).observe(row);
        for (const arrow of [prev, next]) {
            arrow.onclick = () => row.scrollBy({
                left:(arrow === next ? 1 : -1) * row.clientWidth,
                behavior:matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'
            });
        }
        return update;
    }
    const pages = panel.querySelector('.skin-pages');
    const updatePages = carousel(forms, ...pages.children);

    function skinCard(option) {
        const card = document.createElement('button');
        card.type = 'button';
        card.dataset.model = option.value;
        card.title = option.text;
        card.setAttribute('aria-label', option.text);
        const model = option.dataset.modelName || option.value;
        const image = new Image();
        image.alt = '';
        if (family() === 'live2d' && artwork.has(model)) {
            image.src = '/static/assets/wardrobe/' + model + '.webp';
            card.append(image);
        } else {
            const label = document.createElement('span');
            label.className = 'skin-label';
            label.textContent = option.text;
            const portrait = thumbnail(modelKey(option));
            if (portrait || (family() === 'live2d' && model === binding(target))) {
                image.className = 'skin-portrait';
                image.onerror = () => image.remove();
                image.src = portrait || '/api/characters/catgirl/' + encodeURIComponent(target) + '/card-face';
                card.append(image);
            }
            card.append(label);
        }
        if (option.dataset.subType) {
            const badge = document.createElement('span');
            badge.className = 'skin-kind';
            badge.textContent = option.dataset.subType.toUpperCase();
            card.append(badge);
        }
        card.onclick = () => {
            const picker = selector();
            if (picker.disabled || option.selected || option.index < 0) return;
            picker.selectedIndex = option.index;
            picker.dispatchEvent(new Event('change', {bubbles:true}));
        };
        return card;
    }

    function syncSkins() {
        if (!target) return;
        const all = catalog();
        initGroups(all);
        if (!activeGroup || !all.length) {
            renderStrip(all);
            skinOptions = [];
            const empty = document.createElement('span');
            empty.className = 'skin-empty';
            empty.textContent = all.length ? (tr('loading')) :
                (tr('choose'));
            forms.replaceChildren(empty);
            pages.hidden = true;
            return;
        }
        renderStrip(all);
        const options = activeGroup.keys.map(key => all.find(o => modelKey(o) === key)).filter(Boolean);
        if (options.length !== skinOptions.length || options.some((o,i) => o !== skinOptions[i]) || !forms.childElementCount) {
            pages.hidden = options.length <= 3;
            skinOptions = options;
            forms.replaceChildren(...options.map(skinCard));
            updatePages();
            if (!options.length) {
                const empty = document.createElement('span');
                empty.className = 'skin-empty';
                empty.textContent = tr('choose');
                forms.append(empty);
            }
        }
        options.forEach((option,i) => {
            const card = forms.children[i];
            card.disabled = selector().disabled || option.disabled;
            if (option.selected && card.getAttribute('aria-pressed') !== 'true') requestAnimationFrame(() => reveal(forms, card));
            card.setAttribute('aria-pressed', String(option.selected));
        });
    }

    // Only capture the loaded model. Never render additional Live2D instances for thumbnails.
    window.addEventListener('wardrobe:model-ready', () => {
        const option = picker.selectedOptions[0];
        if (family() !== 'live2d' || !option?.value) return;
        if (!target || switching) deferredPreview = option;
        else if (!addMode) {
            restorePreview(option);
            sync();
        }
        capturePortrait(option);
    });
    async function capturePortrait(option) {
        const picker = selector();
        const key = modelKey(option);
        if (!key || !window.avatarPortrait || artwork.has(option.dataset.modelName) || thumbnail(key)) return;
        try {
            const result = await window.avatarPortrait.capture({width:180,height:220,modelType:option.dataset.subType || option.dataset.modelType,
                shape:'square',radius:0,cropMode:'headshot',background:'transparent'});
            if (!result?.canvas || picker !== selector() || !option.selected || picker.selectedOptions[0] !== option) return;
            portraits.set(key, result.canvas.toDataURL('image/webp'));
            try { localStorage.setItem(previewPrefix + key, portraits.get(key)); }
            catch { /* Keep the in-memory thumbnail if storage is full. */ }
            stripSignature = '';
            if (activeGroup && picker === selector()) renderStrip(catalog());
            const index = skinOptions.indexOf(option);
            if (index >= 0) {
                forms.children[index].replaceWith(skinCard(option));
                syncSkins();
            }
            const active = panel.querySelector('.salon-list [aria-pressed=true]');
            if (active && !active.querySelector('img') && option.dataset.modelName === binding(target)) {
                const img = new Image();
                img.alt = '';
                img.src = portraits.get(key);
                active.replaceChildren(img);
            }
        } catch (error) { console.warn('Skin preview unavailable', error); }
    }

    function sync() {
        const live = panel.classList.contains('mode-live2d');
        const type = live ? 'live2d' : is3D() ? 'live3d' : 'pngtuber';
        rail.hidden = !live && !is3D();
        pngRail.hidden = !isPNG();
        if (previousType !== type) {
            if (framedCamera && !is3D()) {
                framedCamera.clearViewOffset();
                framedCamera = null;
            }
            if (!isPNG()) pngReady = false;
            previousType = type;
            syncTouchShortcut();
            if (target) loadGroups();
            view('looks');
            if (live) requestAnimationFrame(framePreview);
            translateFace();
            lightIcon.style.display = is3D() ? '' : 'none';
            faceIcon.style.display = is3D() ? 'none' : '';
        }
        syncSkins();
        addRole.disabled = !target;
        addSkin.disabled = !target || !activeGroup || selector().disabled;
        const name = panel.querySelector('.salon-name');
        const selected = selector().selectedOptions[0];
        name.textContent = selected && activeGroup?.keys.includes(modelKey(selected))
            ? selected.text : activeGroup?.name || target;
        const choice = currentChoice();
        const bound = !!choice && choice.group.card === target && !pendingTransfer?.detached && isListedCard(target);
        bindingButton.disabled = !choice || selector().disabled;
        bindingButton.textContent = !choice ? (tr('loading')) :
            bound ? (tr('linked') + ' · ') + target : (tr('unlinked'));
        bindingButton.title = bound ? (tr('saveTo') + ' · ') + target : bindingButton.textContent;
        name.title = name.textContent;
        panel.querySelector('.salon-folder').disabled = !activeGroup || document.querySelector('#upload-btn').disabled;
        panel.querySelector('.salon-delete').disabled = document.querySelector('#delete-model-btn').disabled;
    }
    const observer = new MutationObserver(sync);
    observer.observe(panel, { attributes: true, attributeFilter: ['class'] });
    observer.observe(models, {childList:true, attributes:true, subtree:true});
    observer.observe(picker, { childList: true, attributes: true, subtree: true });
    observer.observe(document.querySelector('#live2d-model-select-text'), { childList: true });
    for (const proxy of panel.querySelectorAll('[data-action]')) {
        const action = document.getElementById(proxy.dataset.action);
        observer.observe(action, { attributes:true, attributeFilter:['disabled'] });
        proxy.onclick = () => {
            if (proxy.classList.contains('salon-folder')) beginAdd('skin', false);
            action.click();
        };
    }
    picker.addEventListener('change', sync);
    sync();

    // Frame the preview without modifying the model transform saved for the desktop.
    const canvas = document.querySelector('#live2d-canvas');
    const wide = matchMedia('(min-width:850px) and (min-height:520px)');
    function framePreview() {
        const app = window.live2dManager?.pixi_app;
        const model = window.live2dManager?.getCurrentModel?.();
        if (!app?.stage || !model || model.destroyed) return;
        const desktop = app.renderer.nekoDesktopPreview;
        if (!wide.matches && !desktop) {
            app.stage.position.set(0);
            app.stage.scale.set(1);
            return;
        }
        // PIXI keeps a desktop-sized canvas. Frame only the part visible in the window.
        const { screen } = app.renderer;
        const width = desktop ? Math.min(screen.width, window.innerWidth) : screen.width;
        const height = desktop ? Math.min(screen.height, window.innerHeight) : screen.height;
        if (!model.height || !height || !width) return;
        // In the compact layout the sidebar is on the left and has a fixed pixel width.
        const left = wide.matches ? 0 : Math.max(0, panel.getBoundingClientRect().right);
        const availableWidth = width - left;
        if (availableWidth <= 0) return;
        const focusX = wide.matches ? width * .35 : left + availableWidth / 2;
        const centerX = model.x + (0.5 - model.anchor.x) * model.width;
        const centerY = model.y + (0.5 - model.anchor.y) * model.height;
        // Scale before rasterization to keep the full figure sharp in the dressing room.
        if (panel.hasAttribute('data-closeup')) {
            const magnification = Math.min(2.1 * height / model.height, 1.08 * width / model.width);
            app.stage.scale.set(magnification);
            app.stage.position.set(focusX - centerX * magnification,
                height * .42 - (centerY - model.height * .32) * magnification);
            return;
        }
        const fitWidth = Math.min(0.54 * width, 0.94 * availableWidth);
        const zoom = Math.min(0.87 * height / model.height, fitWidth / model.width);
        app.stage.scale.set(zoom);
        app.stage.position.set(focusX - centerX * zoom, height * 0.55 - centerY * zoom);
    }
    window.addEventListener('wardrobe:model-ready', framePreview);
    const previewResize = new ResizeObserver(framePreview);
    previewResize.observe(canvas);
    previewResize.observe(canvas.parentElement);
    const center = panel.querySelector('.holo-center');

    // Crop only the preview camera. Model position, scale and rotation belong to the desktop.
    function frame3D() {
        framedCamera?.clearViewOffset();
        framedCamera = null;
        if (!wide.matches || !is3D()) return;
        const mmd = window._modelManagerCurrentLive3dSubType === 'mmd';
        const manager = mmd ? window.mmdManager : window.vrmManager;
        const model = manager?.currentModel;
        const root = mmd ? model?.mesh : model?.vrm?.scene || model?.scene;
        const camera = manager?.camera;
        const THREE = window.THREE;
        if (!root || !camera?.isPerspectiveCamera || !THREE) return;
        root.updateMatrixWorld(true);
        camera.updateMatrixWorld();
        const bounds = new THREE.Box3().setFromObject(root);
        if (bounds.isEmpty()) return;
        const top = bounds.getCenter(new THREE.Vector3());
        const bottom = top.clone();
        top.y = bounds.max.y;
        bottom.y = bounds.min.y;
        top.project(camera);
        bottom.project(camera);
        const height = top.y - bottom.y;
        if (!Number.isFinite(height) || height <= 0) return;
        const w = innerWidth, h = innerHeight;
        const targetHeight = 0.77;
        // Projected coordinates span -1 to 1. Keep the feet on the floor at 92% height.
        const scale = height / (2 * targetHeight);
        camera.setViewOffset(w, h, w * ((top.x + bottom.x + 2) / 4 - .35 * scale),
            h * ((1 - bottom.y) / 2 - .92 * scale), w * scale, h * scale);
        framedCamera = camera;
    }
    window.addEventListener('wardrobe:3d-ready', () => requestAnimationFrame(frame3D));
    let resizeTimer;
    window.addEventListener('resize', () => {
        // The renderer restores placement asynchronously after resizing its canvas.
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(() => {
            if (is3D()) frame3D();
            else if (panel.classList.contains('mode-live2d')) framePreview();
        }, 350);
    });
    center.addEventListener('click', () => {
        if (panel.hasAttribute('data-closeup')) panel.querySelector('.le-zoom').click();
        else if (isPNG()) centerPNG();
        else if (is3D()) frame3D();
        else framePreview();
    });


    function translateFace() {
        const label = tr(is3D() ? 'light' : 'face');
        if (label) face.querySelector('span').textContent = label;
    }
    function syncTouchShortcut() {
        const target = document.getElementById('touch-anim-btn');
        const touch = panel.classList.contains('mode-live2d');
        touchShortcut.disabled = touch && (!target || target.disabled);
        if (!window.i18next?.isInitialized) return;
        touchShortcut.querySelector('span').textContent = touch ? (tr('touch')) : (tr('pose'));
        touchShortcut.title = touch ? (tr('touch')) : (tr('preview'));
    }
    new MutationObserver(syncTouchShortcut).observe(panel.querySelector('#touch_set'),
        {childList:true, subtree:true, attributes:true, attributeFilter:['disabled']});
    syncTouchShortcut();


    function syncMoodFrame(mode) {
        const selected = models.selectedOptions[0];
        const type = selected?.dataset.subType === 'mmd' ? 'mmd' : 'vrm';
        const path = selected?.value || '';
        if (moodFrame && (!is3D() || moodFrame.dataset.path !== path || moodFrame.dataset.type !== type)) {
            moodFrame.remove();
            moodFrame = null;
        }
        if (mode !== 'mood' || moodFrame) return;
        moodFrame = document.createElement('iframe');
        moodFrame.id = 'salon-3d-emotion';
        moodFrame.emotionDraft = liveEditor.emotionDraft;
        moodFrame.title = type.toUpperCase() + (' ' + tr('mapping'));
        Object.assign(moodFrame.dataset, {path, type, model:selected?.textContent.trim() || ''});
        moodFrame.src = '/' + type + '_emotion_manager';
        controls.after(moodFrame);
    }
    document.getElementById('live3d-emotion-config-btn').addEventListener('click', event => {
        if (!is3D() || !wide.matches) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        view('mood');
    }, true);

    let persistentSectionVisited = false;
    function view(mode, library = false) {
        if (mode === 'settings' && wide.matches && !persistentSectionVisited) {
            document.getElementById('persistent-disclosure').open = true;
            persistentSectionVisited = true;
        }
        if (library) panel.dataset.library = '';
        else delete panel.dataset.library;
        addMode = "";
        intent.hidden = true;
        if (touchHost) {
            if (mode === 'touch' && touchHost.querySelector('.hitarea-config')) return;
            touchHost.dispatchEvent(new Event('touch-config-close'));
            touchHost.remove();
            touchHost = null;
            delete panel.dataset.touch;
        }
        liveEditor.close();
        if (mode === 'touch') {
            panel.dataset.touch = '';
            touchHost = document.createElement('section');
            touchHost.className = 'touch-config-overlay salon-touch';
            touchHost.setAttribute('aria-label', touchShortcut.textContent);
            controls.prepend(touchHost);
            window.touchPage_open({ inlineHost: touchHost });
        }
        syncMoodFrame(mode);
        panel.dataset.salon = mode;
        controls.scrollTop = 0;
        if (mode === 'placement') updatePlacement();
        for (const button of document.querySelectorAll('.salon-tools button, .png-rail button')) {
            button.setAttribute('aria-pressed', String(button.dataset.view === (library && button.closest('.salon-tools') ? 'settings' : mode)));
        }
        Array.from(rail.children).forEach((button, index) => {
            button.setAttribute('aria-pressed', String(index === ({ looks:0, settings:0, touch:1, preview:1, mood:2, lighting:3, stats:4 })[mode]));
        });
    }
    window.prepareWardrobeTutorial = () => {
        if (!wide.matches || panel.dataset.salon !== 'looks' || panel.hasAttribute('data-library') || isPNG()) return;
        const type = family();
        const visited = persistentSectionVisited;
        view('settings');
        return () => {
            if (family() !== type || panel.dataset.salon !== 'settings' || panel.dataset.editor) return;
            persistentSectionVisited = visited;
            view('looks');
        };
    };
    const tools = document.querySelector('.salon-tools');

    document.querySelectorAll('[data-view]').forEach(button => {
        button.onclick = () => {
            if (button.dataset.view === 'settings' && family() !== 'live2d') beginAdd('manage', false);
            else view(button.dataset.view);
        };
    });
    for (const [id, kind, index] of [['emotion-config-btn', 'mood', 2], ['parameter-editor-btn', 'face', 3]]) {
        document.getElementById(id).addEventListener('click', event => {
            if (!panel.classList.contains('mode-live2d')) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            view('settings');
            for (const button of document.querySelectorAll('.salon-tools button, .holo-rail button')) {
                button.setAttribute('aria-pressed', String(button === rail.children[index]));
            }
            liveEditor.open(kind);
        }, true);
    }
    wide.addEventListener('change', () => {
        if (!wide.matches && (panel.dataset.editor || touchHost || panel.dataset.salon === 'mood')) view('looks');
    });
    view('looks');
    Array.from(rail.children).forEach((button, index) => {

        const target = document.querySelector(button.dataset.target);
        button.onclick = () => {
            if (index === 0) view('looks');
            else if (index === 1) view(is3D() ? 'preview' : 'touch');
            else if (is3D() && index === 2) panel.querySelector('#live3d-emotion-config-btn').click();
            else if (is3D() && index === 3) view('lighting');
            else if (index === 4) {
                view('stats');
                target.querySelector('.profiler-panel.collapsed .profiler-header')?.click();
            } else target.click();
        };
    });

    const manage = panel.querySelector('.salon-manage');
    let switching = false;
    async function selectCharacter(name, uid = null) {
        if (switching || window.wardrobeSaving?.()) return;
        switching = true;
        panel.inert = true;
        try {
            if (touchHost?.flushPending && !await touchHost.flushPending()) {
                window.dispatchEvent(new CustomEvent('wardrobe:error', {detail: tr('retry')}));
                return;
            }
            if (!await window.previewWardrobeCharacter(name, false, uid)) return false;
            pendingTransfer = null;
            window.clearWardrobeManualOptions?.();
            view('looks');
            await characters();
            return true;
        } finally {
            panel.inert = false;
            switching = false;
        }
    }

    function currentChoice() {
        const key = modelKey(selector().selectedOptions[0]);
        if (!target || !key || !activeGroup?.keys.includes(key)) return null;
        return {key, group:activeGroup, owner:target, type:family()};
    }

    // Commit only the preview that was saved. Never remove the source before
    // the destination has been written with its original storage revision.
    window.commitWardrobeTransfer = (name, uid, result = {}) => {
        const transfer = pendingTransfer;
        if (!transfer) return;
        if (transfer.detached) return false;
        if (transfer.name !== name || transfer.uid !== uid || target !== name ||
            groupSnapshot?.key !== groupKey(name)) return false;
        if (transfer.type !== family()) {
            // A confirmed binding in another family supersedes the draft.
            // Never publish the old family or consume its source collection.
            pendingTransfer = null;
            return true;
        }
        if (transfer.destination !== groupSnapshot) return false;
        // The saved skin may differ from the initial preview, but it must
        // belong to this transfer, not an existing skin of the destination.
        const choice = currentChoice();
        const owned = ownedGroup();
        if (!owned || choice?.group !== owned) {
            // Keep the draft so returning to the staged group can finish the transfer.
            return false;
        }
        try {
            if (!transfer.keys.includes(choice.key)) {
                // Saving a destination skin cancels the move, not edits made
                // independently in this preview. Never consume the source here.
                const keys = transfer.keys.filter(key => !transfer.linkedKeys.has(key));
                const hasAdditions = groups.some(group => !group.card &&
                    group.keys.some(key => !transfer.initialKeys.get(group)?.has(key)));
                if (keys.length || hasAdditions) {
                    const latest = readGroups(name, true);
                    if (!latest.entries.some(g => g.card === name && g.keys.includes(choice.key))) {
                        // initGroups can supply the card's saved model before its first local write.
                        // Seed only that preview baseline, never a removed or reassigned skin.
                        const previous = transfer.originalOwners.get(choice.key);
                        const partitionChanged = latest.raw !== transfer.destination.raw ||
                            latest.migration?.raw !== transfer.destination.migration?.raw;
                        if (!transfer.initialKeys.get(owned)?.has(choice.key) || previous?.card ||
                            (!previous && partitionChanged) ||
                            (previous && !latest.entries.some(g => !g.card && g.name === previous.name &&
                                g.keys.includes(choice.key)))) {
                            throw new WardrobeConflictError('Destination selection changed');
                        }
                        keys.unshift(choice.key);
                    }
                    const edits = { ...transfer, keys, source: null };
                    writeGroups(latest, retrySkins(latest.entries, edits, choice.key));
                    result.groupSaved = true;
                }
                pendingTransfer = null;
                loadGroups();
                return true;
            }
            if (!transfer.keys.every(key => owned.keys.includes(key))) throw new Error('Incomplete transfer');
            const source = transfer.source;
            const original = source && JSON.parse(source.group);
            // A UID partition survives renames. Match only an unchanged,
            // unambiguous group and leave concurrent siblings untouched.
            function withoutOriginal(raw) {
                const entries = parseGroups(raw);
                const remaining = entries.filter(group => JSON.stringify(group) !== source.group);
                if (remaining.length !== entries.length - 1 || remaining.some(group =>
                    group.name === original.name || group.keys.some(key => source.keys.includes(key)))) return null;
                return remaining;
            }
            if (source) {
                // The saved name can now belong to a different character.
                if (transfer.retry) {
                    const owners = source.uid
                        ? Object.keys(roster).filter(key => cardUid(key) === source.uid) : [source.owner];
                    if (owners.length !== 1 || groupKey(owners[0]) !== source.key) {
                        throw new WardrobeConflictError('Source wardrobe changed');
                    }
                }
                const raw = localStorage.getItem(source.key);
                if (raw !== source.raw) {
                    const remaining = transfer.retry && withoutOriginal(raw);
                    if (!remaining) throw new WardrobeConflictError('Source collection changed');
                    transfer.remaining = remaining;
                    source.raw = raw;
                }
            }
            // Keep the staged preview intact on failure. On retry merge only
            // explicitly transferred skins into the latest destination.
            const dest = transfer.retry ? readGroups(name, true) : groupSnapshot;
            const entries = transfer.retry ? retrySkins(dest.entries, transfer, choice.key) : groups;
            owned.last = choice.key;
            const priorDestination = dest.raw;
            writeGroups(dest, entries);
            const publishedDestination = dest.raw;
            // Check publication immediately. A lost destination write must leave
            // the source intact and all pending keys available for retry.
            if (source && localStorage.getItem(dest.key) !== dest.raw) {
                throw new WardrobeConflictError('Destination changed before source cleanup');
            }
            // Keep the original on disk through preview and binding verification.
            if (source) {
                const destination = { key: dest.key, raw: dest.raw };
                let replacement;
                deferredDestination = destination;
                function retainDraft(draft) {
                    pendingTransfer = draft;
                    window._modelManagerDraftExitConfirmed = false;
                    window.hasUnsavedChanges = true;
                    window._savedModelSnapshot = null;
                    deferredDestination = null;
                    result.reselectTarget = true;
                    if (target === name && family() === transfer.type) {
                        loadGroups(draft.destination);
                        activeGroup = ownedGroup();
                        sync();
                    }
                }
                // Keep both revisions on the receipt until compensation succeeds.
                // Recovery must not require a working preview or a live target.
                function rollback(cleaned, before) {
                    const prior = before ?? JSON.stringify([...transfer.remaining, original]);
                    const restore = () => {
                        try {
                            const current = localStorage.getItem(source.key);
                            if (current === cleaned || (current === null && source.uid)) {
                                storeGroupRaw({key:source.key, raw:current}, prior);
                            } else if (!withoutOriginal(current)) {
                                return false;
                            }
                            delete result.restoreSource;
                            return true;
                        } catch (error) {
                            console.warn('Cannot recover source wardrobe', error);
                            return false;
                        }
                    };
                    if (source.uid) {
                        result.restoreSource = restore;
                        return restore();
                    }
                    // A name partition may now belong to a different card. Never
                    // reuse a previous owner check, including on quota retries.
                    result.restoreSource = async () => {
                        try {
                            const data = await RequestHelper.fetchJson('/api/characters', {cache:'no-store'});
                            const cards = data?.['猫娘'];
                            if (!cards || typeof cards !== 'object' || Array.isArray(cards)) return false;
                            if (!Object.hasOwn(cards, source.owner)) {
                                // The name-only source may have been renamed. If the UID destination
                                // also vanished, keep our own skins for explicit re-linking only.
                                const profiles = Object.values(cards);
                                if (!uid || profiles.some(profile =>
                                    !profile || typeof profile !== 'object' || Array.isArray(profile) ||
                                    (profile._reserved?.character_uid || profile.character_uid) === uid) ||
                                    pendingTransfer || deferredDestination !== destination ||
                                    localStorage.getItem(source.key) !== cleaned ||
                                    localStorage.getItem(dest.key) !== publishedDestination) return false;
                                const draft = detachedEdits(transfer, publishedDestination, priorDestination, false);
                                roster = cards;
                                delete result.restoreSource;
                                retainDraft(draft);
                                return false;
                            }
                            const card = cards[source.owner];
                            if (!card || typeof card !== 'object' || Array.isArray(card) ||
                                card._reserved?.character_uid || card.character_uid) return false;
                            return restore();
                        } catch (error) {
                            console.warn('Cannot verify legacy wardrobe owner', error);
                            return false;
                        }
                    };
                    // Synchronous storage failures leave this recovery on the receipt.
                    return false;
                }
                // Use the same owner normalization as readGroups, without writing
                // back the old name over another window's rename. Legacy keys stay exact.
                const destinationGroups = raw => parseGroups(raw, uid ? name : null);
                function ownsCollection(latest) {
                    const matches = latest.filter(group => group.card === name);
                    return matches.length === 1 && source.keys.every(key => matches[0].keys.includes(key)) &&
                        !latest.some(group => group !== matches[0] &&
                            group.keys.some(key => source.keys.includes(key)));
                }
                result.finishSource = () => {
                    if (result.restoreSource && (!source.uid || !result.restoreSource())) return false;
                    const published = destination.raw;
                    const revision = { ...source };
                    let before = source.raw;
                    let removed = false;
                    let checked;
                    let refreshed;
                    try {
                        if (destination !== deferredDestination) return false;
                        checked = localStorage.getItem(dest.key);
                        const owned = parseGroups(published).find(group => group.card === name);
                        // A retry may have dropped an unrelated added skin. Only
                        // the collection being removed must be complete here.
                        if (!owned || !source.keys.every(key => owned.keys.includes(key))) return false;
                        if (checked !== published) {
                            // An unrelated group may have changed during preview. Accept
                            // that revision without republishing our stale destination.
                            if (!uid || groupKey(name) !== dest.key) return false;
                            const latest = destinationGroups(checked);
                            if (!ownsCollection(latest)) return false;
                            refreshed = {key:dest.key, raw:checked, entries:latest};
                        }
                        let remaining = transfer.remaining;
                        if (source.uid) {
                            before = localStorage.getItem(source.key);
                            if (before !== source.raw) {
                                remaining = withoutOriginal(before);
                                if (!remaining) return false;
                                revision.raw = before;
                            }
                        }
                        writeGroups(revision, remaining, {key:dest.key, raw:checked});
                        removed = true;
                        if (localStorage.getItem(dest.key) !== checked) {
                            throw new WardrobeConflictError('Destination changed during source cleanup');
                        }
                        // A legacy name can gain a new owner during cleanup too.
                        result.verifyCleanup = async (verifyBinding) => {
                            delete result.verifyCleanup;
                            let state;
                            try {
                                state = await result.checkSource();
                                // A concurrent save can change the model without changing the owner.
                                // Check the local collection after the last asynchronous read.
                                if (state === 'present' && (!verifyBinding || await verifyBinding() === true) &&
                                    ownsCollection(destinationGroups(localStorage.getItem(dest.key)))) {
                                    deferredDestination = null;
                                    return true;
                                }
                            } catch (error) {
                                console.warn('Cannot verify wardrobe cleanup', error);
                            }
                            rollback(revision.raw, before);
                            if (!source.uid) await result.restoreSource();
                            // Retract only our exact publication, after recovering the
                            // source. Never overwrite an intervening edit or UID partition.
                            if (state === 'replaced' && !result.restoreSource && checked === publishedDestination) {
                                try {
                                    const draft = detachedEdits(transfer, publishedDestination, priorDestination);
                                    if (localStorage.getItem(dest.key) !== checked || (draft && pendingTransfer)) return false;
                                    if (priorDestination != null) {
                                        storeGroupRaw({key:dest.key, raw:checked}, priorDestination);
                                    } else {
                                        localStorage.removeItem(dest.key);
                                    }
                                    if (draft) {
                                        // Keep the unpublished edits in this window across list refreshes.
                                        // Neither the old name nor the successor UID owns this draft.
                                        roster[name] = replacement;
                                        retainDraft(draft);
                                    }
                                } catch (error) {
                                    console.warn('Cannot retract legacy wardrobe transfer', error);
                                }
                            }
                            return false;
                        };
                    } catch (error) {
                        console.warn('Cannot finish wardrobe transfer', error);
                        result.conflict = error instanceof WardrobeConflictError;
                        if (removed && !rollback(revision.raw, before)) return false;
                        try {
                            // If another writer intervened during the cleanup itself,
                            // retry only unpublished edits from the same live draft.
                            if (checked === published && localStorage.getItem(dest.key) !== published && !pendingTransfer &&
                                groupSnapshot === dest && groupSnapshot.raw === published) {
                                transfer.destination = dest;
                                recordPublishedEdits(transfer);
                                transfer.retry = true;
                                pendingTransfer = transfer;
                                deferredDestination = null;
                                result.retryTransfer = true;
                            }
                        } catch (retryError) {
                            console.warn('Cannot stage wardrobe retry', retryError);
                        }
                        return false;
                    }
                    if (refreshed && groupSnapshot?.key === dest.key) {
                        loadGroups(refreshed);
                        activeGroup = ownedGroup();
                        sync();
                    }
                    return true;
                };
                // On a failed preview, report an orphan only after a fresh
                // UID lookup. Never recreate a group another window removed.
                result.checkSource = async () => {
                    const data = await RequestHelper.fetchJson('/api/characters', {cache:'no-store'}).catch(() => null);
                    const cards = data?.['猫娘'];
                    if (!cards || typeof cards !== 'object' || Array.isArray(cards)) return;
                    const ownerUid = card => card?._reserved?.character_uid || card?.character_uid;
                    if (!uid) {
                        const owner = Object.hasOwn(cards, name) && cards[name];
                        if (!owner || typeof owner !== 'object' || Array.isArray(owner)) return;
                        if (!ownerUid(owner)) return 'present';
                        replacement = owner;
                        return 'replaced';
                    }
                    const owners = Object.values(cards).map(ownerUid);
                    if (owners.includes(uid)) return 'present';
                    if (Object.hasOwn(cards, name) && !ownerUid(cards[name])) return;
                    if (!source.uid || !owners.includes(source.uid)) return 'conflict';
                    try {
                        return withoutOriginal(localStorage.getItem(source.key)) ? 'retained' : 'conflict';
                    } catch (error) {
                        console.warn('Cannot check source wardrobe', error);
                        return 'conflict';
                    }
                };
            }
            result.groupSaved = true;
            pendingTransfer = null;
            if (dest !== groupSnapshot) {
                dest.entries = entries;
                loadGroups(dest);
                activeGroup = ownedGroup();
            }
            return true;
        } catch (error) {
            result.conflict = error instanceof WardrobeConflictError;
            console.warn('Cannot commit wardrobe transfer', error);
            transfer.retry = true;
            return false;
        }
    };

    // Recover our edits and any unrestored source collection, never the
    // target's pre-existing groups or another writer's keys.
    function detachedEdits(transfer, published, prior, sourceRestored = true) {
        const known = new Set([...parseGroups(prior).flatMap(group => group.keys), ...transfer.source.keys]);
        for (const initial of transfer.initialKeys.values()) {
            for (const key of initial) known.add(key);
        }
        const additions = [];
        for (const group of parseGroups(published)) {
            const keys = group.keys.filter(key => !known.has(key));
            if (keys.length) additions.push({name:group.name, keys, last:keys.includes(group.last) ? group.last : keys[0]});
        }
        if (sourceRestored && !additions.length) return null;
        const keys = [...transfer.source.keys];
        const preview = {name:transfer.name, card:transfer.name, keys, last:keys[0]};
        return {name:transfer.name, type:transfer.type, keys, detached:true, restoredKeys:new Set(sourceRestored ? keys : []),
            destination:{entries:[preview, ...additions]}};
    }

    function snapshotGroupKeys() {
        return new Map(groups.map(group => [group, new Set(group.keys)]));
    }

    function recordPublishedEdits(transfer) {
        // Once a destination write is confirmed and not rolled back, only later
        // additions are pending. Restoring the source does not undo publication.
        // A later link can move a skin we just published in an unbound group.
        // Remember only our additions, never adopt another window's ownership.
        transfer.publishedOwners ??= new Map();
        for (const group of groups) {
            if (group.card) continue;
            const initial = transfer.initialKeys.get(group);
            for (const key of group.keys) {
                if (!initial?.has(key)) {
                    transfer.publishedOwners.set(key, { name: group.name, card: group.card });
                }
            }
        }
        transfer.initialKeys = snapshotGroupKeys();
        transfer.publishedKeys = new Set(transfer.keys);
    }

    function retrySkins(entries, transfer, selected) {
        const pending = transfer.keys.filter(key => !transfer.publishedKeys?.has(key));
        if (transfer.publishedKeys) {
            const current = entries.find(g => g.card === transfer.name);
            // Do not clear the source if the transferred collection no longer
            // exists at the destination, or silently restore a deleted selection.
            if (transfer.source?.keys.some(key => !current?.keys.includes(key)) ||
                (transfer.publishedKeys.has(selected) && !current?.keys.includes(selected)) ||
                pending.some(key => transfer.publishedOwners.has(key) && !entries.some(g => g.keys.includes(key)))) {
                throw new WardrobeConflictError('Published transfer changed');
            }
        }
        // A concurrent reassignment must not be silently undone by mergeInto.
        for (const entry of entries) {
            if (entry.card === transfer.name) continue;
            for (const key of entry.keys) {
                if (!pending.includes(key)) continue;
                const previous = transfer.publishedOwners?.get(key) ?? transfer.originalOwners.get(key);
                if (!previous || previous.name !== entry.name || previous.card !== entry.card) {
                    throw new WardrobeConflictError('Transferred skin was reassigned');
                }
            }
        }
        const merged = stageSkins(entries, transfer.name, pending, selected);
        for (const group of groups) {
            if (group.card) continue;
            const initial = transfer.initialKeys.get(group);
            const added = group.keys.filter(key => !initial?.has(key));
            if (!added.length) continue;

            // Unbound groups have no UID. A name alone is not enough to
            // identify a group that was removed or replaced in another window.
            const matches = merged.filter(g => !g.card && g.name === group.name);
            const existing = matches[0];
            if (initial && (matches.length !== 1 || !existing.keys.some(key => initial.has(key)))) {
                throw new WardrobeConflictError('Staged collection changed');
            }
            if (!initial && existing) throw new WardrobeConflictError('New collection name already in use');
            if (merged.some(g => g !== existing && g.keys.some(key => added.includes(key)))) {
                throw new WardrobeConflictError('Staged skin was reassigned');
            }
            if (existing) {
                existing.keys = [...new Set([...existing.keys, ...added])];
                if (added.includes(group.last)) existing.last = group.last;
            } else {
                merged.push({...group, keys:added});
            }
        }
        return merged;
    }

    function stageSkins(entries, name, keys, selected) {
        let owned = entries.find(group => group.card === name);
        if (!owned) {
            owned = {name, card:name, keys:[]};
            entries.unshift(owned);
        }
        owned.last = selected;
        return mergeInto(entries, owned, keys);
    }

    function isListedCard(name) {
        return Object.prototype.propertyIsEnumerable.call(roster, name);
    }
    // An ownerless draft can explicitly target a new namesake. Keep the
    // candidate out of the loaded roster until the link is confirmed.
    function recoveryCandidate() {
        if (!pendingTransfer?.detached || pendingTransfer.destination !== groupSnapshot ||
            Object.hasOwn(roster, target)) return;
        const replacement = replacementPortraits.get(roster);
        if (replacement?.name === target) return replacement;
    }
    function bindingCandidates() {
        const candidates = new Map(Object.keys(roster).map(name => [name, cardUid(name)]));
        const replacement = recoveryCandidate();
        if (replacement) candidates.set(replacement.name, replacement.uid);
        return candidates;
    }
    async function linkCard(name, choice) {
        const replacement = name === target && recoveryCandidate();
        if (switching || window.wardrobeSaving?.() || (!isListedCard(name) && !replacement)
            || choice.owner !== target || choice.type !== family() || choice.key !== currentChoice()?.key) return;
        const recovering = pendingTransfer?.detached && pendingTransfer.destination === groupSnapshot;
        const keys = choice.group.card && !recovering ? [choice.key] : [...choice.group.keys];
        const uid = replacement ? replacement.uid : cardUid(name);
        if (!recovering && pendingTransfer && name === target && pendingTransfer.type === choice.type) {
            // Reconfirming the same link must not replace the source snapshot,
            // original ownership or retry state with the staged destination.
            const owned = ownedGroup();
            if (!owned || pendingTransfer.name !== name || pendingTransfer.uid !== (uid || null) ||
                pendingTransfer.destination !== groupSnapshot || groupSnapshot.key !== groupKey(name) ||
                choice.group !== currentChoice()?.group || !groups.includes(choice.group)) return;
            // Only a newly linked local group adds skins. Choosing an existing
            // destination skin must still allow Save to cancel the original move.
            if (!choice.group.card) {
                pendingTransfer.keys = [...new Set([...pendingTransfer.keys, ...keys])];
                mergeKeys(owned, keys);
            }
            owned.last = choice.key;
            activeGroup = owned;
            window.hasUnsavedChanges = true;
            view('looks');
            sync();
            return;
        }
        switching = true;
        panel.inert = true;
        try {
            if (pendingTransfer && !recovering) {
                const previous = pendingTransfer;
                if (!await window.confirmWardrobeDiscard() || previous !== pendingTransfer ||
                    window.wardrobeSaving?.() || choice.owner !== target || choice.type !== family() ||
                    choice.key !== currentChoice()?.key || cardUid(name) !== uid) return;
            }
            const source = groupSnapshot;
            if (!source || (!recovering && (source.key !== groupKey(target) || localStorage.getItem(source.key) !== source.raw))) {
                throw new Error('Wardrobe owner or groups changed');
            }
            const sourceUid = cardUid(target);
            const destination = !recovering && name === target
                ? { ...source, entries: groups.map(group => ({ ...group, keys: [...group.keys] })) }
                : readGroups(name, true, {uid});
            const originalOwners = new Map(destination.entries.flatMap(g => g.keys.map(key => [key, g])));
            destination.entries = stageSkins(destination.entries, name, keys, choice.key);
            const recovered = recovering ? groups.filter(group => !group.card && group !== choice.group) : [];
            if (recovering && !choice.group.card) {
                // The restored source still belongs to its original card. Only
                // carry skins added to the preview after the rollback.
                const main = ownedGroup();
                const added = main.keys.filter(key => !pendingTransfer.restoredKeys.has(key));
                if (added.length) {
                    const index = recovered.findIndex(group => group.name === main.name);
                    const prior = recovered[index];
                    const extra = {
                        name:main.name, keys:[...(prior?.keys || []), ...added],
                        last:added.includes(main.last) ? main.last : prior?.last || added[0]
                    };
                    if (prior) recovered[index] = extra;
                    else recovered.push(extra);
                }
            }
            if (recovered.some(group => destination.entries.some(entry =>
                (entry.name === group.name && !entry.card) || group.keys.some(key => entry.keys.includes(key))))) {
                throw new WardrobeConflictError('Recovery destination already has these groups or skins');
            }
            // Recovery during preview can replace the draft. Never publish keys
            // calculated from the previous selection over that recovered group.
            const staged = pendingTransfer;
            const applyLink = await window.previewWardrobeCharacter(name, true, uid || null, {deferLink:true});
            if (!applyLink || staged !== pendingTransfer) return;
            const current = replacement && recoveryCandidate();
            const valid = replacement ? current && current.uid === uid : isListedCard(name) && cardUid(name) === uid;
            if (!valid) return bindingChanged();
            applyLink();
            pendingTransfer = {
                name, uid: uid || null, type: choice.type, keys, destination, originalOwners, recovering,
                linkedKeys: new Set(keys),
                // A second link must never flush the first link's unconfirmed preview.
                // Renaming a card keeps its UID. Do not clean up the destination as a source.
                source: name !== target && destination.key !== source.key && !choice.group.card && pendingTransfer?.destination !== source
                    ? { key: source.key, raw: source.raw, owner: target, uid: sourceUid,
                        keys: [...keys], group: JSON.stringify(choice.group) } : null,
                remaining: groups.filter(group => group !== choice.group)
            };
            if (target !== name) window.clearWardrobeManualOptions?.();
            if (current) roster = {...roster, [name]:current.card};
            target = name;
            loadGroups(destination);
            initGroups(catalog());
            pendingTransfer.initialKeys = snapshotGroupKeys();
            // Keep these outside initialKeys so a retry can merge them as new groups.
            groups.push(...recovered);
            activeGroup = ownedGroup();
        } catch (error) {
            groupWriteFailed(error);
            sync();
            return;
        } finally {
            switching = false;
            panel.inert = false;
        }
        window.hasUnsavedChanges = true;
        view('looks');
        sync();
    }

    function showBinding(preferred = '') {
        const choice = currentChoice();
        if (!choice || switching || window.wardrobeSaving?.() || document.getElementById('wardrobe-bind')) return;
        const dialog = document.createElement('dialog');
        dialog.id = 'wardrobe-bind';
        dialog.className = 'nk-surface-enter';
        dialog.setAttribute('aria-labelledby', 'wardrobe-bind-title');
        dialog.innerHTML = '<h2 id="wardrobe-bind-title"></h2><p></p><select class="mm-native-select"></select><footer>' +
            '<button class="nk-btn nk-btn--secondary nk-btn--sm"></button><button class="nk-btn nk-btn--secondary nk-btn--sm"></button>' +
            '<button class="nk-btn nk-btn--primary nk-btn--sm"></button></footer>';
        const select = dialog.querySelector('select');
        const [create, cancel, link] = dialog.querySelectorAll('button');
        dialog.querySelector('h2').textContent = tr('link');
        const model = choice.group.card ? selector().selectedOptions[0].text : choice.group.name;
        dialog.querySelector('p').textContent = tr('linkHint', {model});
        const prompt = tr('chooseCard');
        select.setAttribute('aria-label', prompt);
        select.add(new Option(prompt, ''));
        const candidates = bindingCandidates();
        for (const name of candidates.keys()) select.add(new Option(name, name));
        if (replacementPortraits.has(roster) && !recoveryCandidate()) {
            dialog.querySelector('p').textContent += ' ' + tr('bindingChangedRetry');
        }
        select.value = preferred || (pendingTransfer?.detached ? '' : choice.group.card) || '';
        create.textContent = '＋ ' + tr('newCard');
        cancel.textContent = tr('cancel');
        link.textContent = tr('confirm');
        select.onchange = () => { link.disabled = !select.value; };
        select.onchange();
        let closing = false;
        function close(next) {
            if (closing) return;
            closing = true;
            window.NekoUI.playLeave(dialog, () => {
                dialog.close();
                dialog.remove();
                next?.();
            });
        }
        cancel.onclick = () => close();
        dialog.oncancel = event => { event.preventDefault(); close(); };
        dialog.onclick = event => {
            if (event.target !== dialog) return;
            const rect = dialog.getBoundingClientRect();
            if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) close();
        };
        create.onclick = () => close(() => openCards(true));
        link.onclick = () => close(() => {
            const name = select.value;
            if (!candidates.has(name) || candidates.get(name) !== bindingCandidates().get(name)) {
                return bindingChanged();
            }
            return linkCard(name, choice);
        });
        document.body.append(dialog);
        dialog.showModal();
    }
    bindingButton.onclick = () => showBinding();
    window.wardrobeCanSave = async (type, restoreTarget = null, canCheckSource = false) => {
        if (!target && !await refreshBindings()) return false;
        if (switching || type !== family() ||
            (new URLSearchParams(location.search).get('lanlan_name') || target) !== target) {
            return null;
        }
        // Switching model families does not confirm the identity of a replaced card.
        if (pendingTransfer?.detached) {
            if (!currentChoice() || selector().disabled) return null;
            showBinding();
            return false;
        }
        // A read-only restore validates the saved binding, not a possibly empty picker.
        if (restoreTarget) return restoreTarget === target && (canCheckSource || Object.hasOwn(roster, target));
        const choice = currentChoice();
        if (selector().disabled) return null;
        if (!choice) {
            // A failed preview or local write need not invalidate a valid server selection.
            const option = selector().selectedOptions?.[0];
            if (pendingTransfer || !option || !catalog().includes(option)) return null;
            return Object.hasOwn(roster, target);
        }
        // Ordinary saves include the edited settings. Only explicit links transfer identity alone.
        return Object.hasOwn(roster, target) && (!choice.group.card || choice.group.card === target);
    };

    // Keep the iframe alive while editing a model so returning restores the
    // exact form, including unsaved fields and any temporary profile receipt.
    let suspendedCards = null;
    window.resumeWardrobeCards = () => {
        if (!suspendedCards) return false;
        if (!switching && !window.wardrobeSaving?.()) {
            const resume = suspendedCards;
            suspendedCards = null;
            resume();
        }
        return true;
    };
    function openCards(create = false) {
        if (window.resumeWardrobeCards()) return;
        if (switching || window.wardrobeSaving?.()) return;
        const existing = document.querySelector('#wardrobe-cards');
        if (existing) return existing.reopenForRestore?.(create);
        const dialog = document.createElement('dialog');
        dialog.id = 'wardrobe-cards';
        dialog.classList.add('nk-surface-enter');
        const title = tr('cards');
        dialog.setAttribute('aria-label', title);
        const header = document.createElement('header');
        const back = document.createElement('button');
        back.type = 'button';
        back.className = 'nk-btn nk-btn--ghost wardrobe-back';
        back.title = tr('back');
        back.setAttribute('aria-label', back.title);
        const label = document.createElement('h2');
        label.textContent = title;
        const frame = document.createElement('iframe');
        frame.id = 'wardrobe-card-frame';
        function setLinkedCard() {
            delete frame.dataset.positioned;
            if (!create && activeGroup?.card) frame.dataset.linkedCard = activeGroup.card;
            else delete frame.dataset.linkedCard;
        }
        setLinkedCard();
        frame.title = title;
        frame.src = '/character_card_manager';
        let previous = new Set(Object.keys(roster));
        let selected = '';
        frame.addEventListener('wardrobe-selection', event => {
            const { name, renamedFrom } = event.detail;
            // UID partitions already follow renames. A legacy name-only key
            // can belong to an earlier occupant, so never move it on rename.
            if (!renamedFrom || (selected || target) === renamedFrom) selected = name;
        });
        header.append(label, back);
        const shell = document.createElement('div');
        shell.className = 'wardrobe-card-shell nk-glass--sky';
        shell.append(header, frame);
        dialog.append(window.NekoUI.createEars(), shell);
        document.body.append(dialog);
        function activeCardEditor() {
            const doc = frame.contentDocument;
            return doc?.getElementById('card-cloudsave-frame') ||
                doc?.querySelector('.catgirl-panel-overlay, dialog[open], #master-profile-backdrop:not([aria-hidden="true"])');
        }
        function canReturn() {
            const editor = activeCardEditor();
            if (!editor) return true;
            if (editor.id === 'card-cloudsave-frame') {
                editor.dispatchEvent(new CustomEvent('cloudsave-dismiss'));
                return false;
            }
            label.textContent = tr('closeEditor');
            frame.focus();
            return false;
        }
        let leaving = false;
        frame.openWardrobeModel = async (name, uid = cardUid(name) || null) => {
            if (!dialog.open || leaving || switching || window.wardrobeSaving?.() || !name) return false;
            suspendedCards = () => {
                frame.dispatchEvent(new Event('wardrobe-resume'));
                dialog.showModal();
                frame.focus();
            };
            dialog.close();
            try {
                if (name !== target || uid !== (cardUid(name) || null)) {
                    if (!await selectCharacter(name, uid)) {
                        window.resumeWardrobeCards();
                        return false;
                    }
                }
                selected = name;
                view('looks');
                return true;
            } catch (error) {
                console.warn('Cannot open embedded model', error);
                window.resumeWardrobeCards();
                return false;
            }
        };
        function returnToAppearance() {
            if (leaving || !canReturn()) return;
            leaving = true;
            window.NekoUI.playLeave(dialog, () => dialog.close());
        }
        back.onclick = returnToAppearance;
        dialog.onkeydown = event => {
            if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing) return;
            event.preventDefault();
            event.stopPropagation();
            returnToAppearance();
        };
        dialog.oncancel = event => {
            event.preventDefault();
            returnToAppearance();
        };
        frame.addEventListener('load', () => {
            const doc = frame.contentDocument;
            if (create) {
                doc.querySelector('.chara-add-btn')?.click();
            }
            frame.contentDocument?.addEventListener('click', () => { label.textContent = title; });
        });
        // A timed-out download can still finish after both dialogs close.
        // Keep the same frame (and its per-card retry guards) until the last
        // bounded verification settles. Never tear down an editor reopened meanwhile.
        const checks = new Set();
        frame.refreshRestoredWardrobe = () => {
            if (dialog.reopenForRestore) refreshBindings();
        };
        frame.trackRestoreCheck = check => {
            checks.add(check);
            check.then(() => {
                checks.delete(check);
                if (!dialog.reopenForRestore) return;
                if (!checks.size) dialog.remove();
                refreshBindings();
            });
        };
        function reopenForRestore(startCreate) {
            delete dialog.reopenForRestore;
            create = startCreate;
            selected = '';
            previous = new Set(Object.keys(roster));
            leaving = false;
            label.textContent = title;
            setLinkedCard();
            dialog.classList.remove('nk-surface-leave');
            dialog.showModal();
            if (create) frame.contentDocument?.querySelector('.chara-add-btn')?.click();
            else frame.focus();
        }
        dialog.onclose = async () => {
            if (suspendedCards || dialog.open) return;
            // Chromium can deliver a non-cancelable close after repeated Escape.
            // Keep the live iframe and do not dispatch another dismissal.
            if (!leaving && activeCardEditor()) {
                dialog.showModal();
                frame.focus();
                return;
            }
            if (checks.size) dialog.reopenForRestore = reopenForRestore;
            else dialog.remove();
            try {
                if (create) {
                    const before = previous;
                    const owner = target;
                    const initialRoster = roster;
                    ++portraitGeneration;
                    const data = await RequestHelper.fetchJson('/api/characters', {cache:'no-store'});
                    // A reopened dialog owns a new selection.
                    if (before !== previous || owner !== target || dialog.open || suspendedCards || switching) return;
                    // A newer request may still be pending. Only a published
                    // roster can supply newer choices to the dialog.
                    if (roster === initialRoster) mergeRosterKeepingPreview(data['猫娘'] || {});
                    const added = Object.keys(roster).filter(name => !before.has(name));
                    showBinding(added.length === 1 ? added[0] : '');
                } else await characters(selected, previous, true);
            } catch (error) {
                console.warn('Character refresh failed', error);
            }
            if (!dialog.open) manage.focus({preventScroll:true});
        };
        dialog.showModal();
    }
    manage.onclick = () => openCards();

    const list = panel.querySelector('.salon-list');
    const updateArrows = carousel(list, list.previousElementSibling, list.nextElementSibling);


    function chooseGroup(group, options) {
        const picker = selector();
        if (picker.disabled || switching) return;
        const option = options.find(o => modelKey(o) === group.last) ||
            options.find(o => group.keys.includes(modelKey(o)));
        if (!option || option.disabled) return;
        if (option.selected) {
            activeGroup = group;
            sync();
            return;
        }
        picker.selectedIndex = option.index;
        picker.dispatchEvent(new CustomEvent('change', {bubbles:true, detail:{wardrobeGroup:group}}));
    }

    function renderStrip(options) {
        const available = new Map(options.map(o => [modelKey(o),o]));
        const shown = groups.filter(group => group.keys.some(k => available.has(k)));
        const previewKey = modelKey(selector().selectedOptions[0]);
        const names = Object.keys(roster);
        // A hidden preview still owns selectable groups. Include it only in
        // this strip, without requesting the new card's portrait by old name.
        const retained = !names.includes(target) && (Object.hasOwn(roster, target) || !!pendingTransfer?.detached);
        if (retained) names.unshift(target);
        const identities = names.map(name => [name, cardUid(name)]);
        const replacement = replacementPortraits.get(roster);
        const signature = JSON.stringify([target, family(), identities, retained,
            replacement && [replacement.name, replacement.uid], shown, groups.indexOf(activeGroup), previewKey]);
        if (signature === stripSignature) return;
        stripSignature = signature;
        panel.querySelector('.salon-current').textContent = activeGroup?.name || target;
        const entries = [];
        if (replacement) entries.push(portrait(replacement.name, '', replacement.uid));
        for (const name of names) {
            if (name !== target) {
                entries.push(portrait(name, target));
                continue;
            }
            for (const group of shown) {
                const base = !retained && group.card === target && family() === 'live2d';
                const key = group.keys.includes(previewKey) && available.has(previewKey) ? previewKey :
                    available.has(group.last) ? group.last : group.keys.find(k => available.has(k));
                const label = group.card && !base ? available.get(key).text : group.name;
                const button = base ? portrait(name, target) : document.createElement('button');
                button.type = 'button';
                button.title = label;
                button.setAttribute('aria-label', label);
                button.setAttribute('aria-pressed', String(group === activeGroup));
                if (!base) {
                    const model = available.get(key).dataset.modelName;
                    const img = new Image();
                    img.alt = '';
                    if (family() === 'live2d' && artwork.has(model)) {
                        img.className = 'wardrobe-art';
                        img.src = '/static/assets/wardrobe/' + model + '.webp';
                    } else if (thumbnail(key)) img.src = thumbnail(key);
                    else {
                        const fallback = document.createElement('span');
                        fallback.className = 'portrait-fallback';
                        fallback.textContent = (available.get(key).dataset.subType || label.slice(0,2)).toUpperCase();
                        button.append(fallback);
                    }
                    if (img.src) button.append(img);
                }
                button.onclick = () => chooseGroup(group, catalog());
                entries.push(button);
            }
        }
        if (entries.length < 4) {
            const slot = document.createElement('button');
            slot.type = 'button';
            slot.className = 'salon-slot';
            slot.textContent = '＋';
            slot.setAttribute('aria-label', tr('addRole'));
            slot.onclick = addRole.onclick;
            entries.push(slot);
        }
        list.replaceChildren(...entries);
        reveal(list, list.querySelector('[aria-pressed=true]'));
        updateArrows();
    }
    function portrait(name, current, uid = cardUid(name) || null) {
        const button = document.createElement('button');
        button.type = 'button';
        button.title = name;
        button.setAttribute('aria-label', name);
        button.setAttribute('aria-pressed', String(name === current));
        const img = new Image();
        img.alt = '';
        img.loading = 'lazy';
        img.onload = () => {
            if (!img.className && img.naturalHeight > img.naturalWidth * 1.1) img.className = 'full-body';
        };
        img.onerror = () => {
            img.onerror = () => { button.textContent = Array.from(name).slice(0,2).join(''); };
            // A replacement portrait must never borrow the retained preview's art.
            if (!Object.hasOwn(roster, name) || uid !== (cardUid(name) || null)) return img.onerror();
            const model = binding(name);
            const option = Array.from(picker.options).find(o => o.dataset.modelName === model);
            const cached = portraits.get(option?.dataset.modelPath);
            if (cached) img.src = cached;
            else if (artwork.has(model)) {
                img.className = 'wardrobe-art';
                img.src = '/static/assets/wardrobe/' + model + '.webp';
            } else img.onerror();
        };
        img.src = '/api/characters/catgirl/' + encodeURIComponent(name) + '/card-face';
        button.append(img);
        button.onclick = () => {
            if (name !== target || !Object.hasOwn(roster, name) || uid !== (cardUid(target) || null)) selectCharacter(name, uid)
                .then(ok => ok === false && refreshOtherCards())
                .catch(error => console.warn('Preview failed', error));
        };
        return button;
    }

    let portraitGeneration = 0;
    let pendingCardSelection = null;
    window.wardrobeCardSelectionPending = () => pendingCardSelection?.generation === portraitGeneration;
    // A namesake can be selected through the normal discard check, but must
    // never be offered as a binding to the still-loaded preview's UID.
    const replacementPortraits = new WeakMap();
    // Refresh other portraits and binding choices without acknowledging a
    // replacement or cloud restore that the preview has not actually loaded.
    function mergeRosterKeepingPreview(next) {
        const before = roster[target];
        roster = {...next};
        const latest = target && Object.hasOwn(next, target) && next[target];
        // A detached rollback draft may no longer have a roster entry at all.
        const replaced = latest && (!before || rosterUid(before) !== rosterUid(latest));
        if (replaced) replacementPortraits.set(roster, {name:target, uid:rosterUid(latest) || null, card:latest});
        if (target && before) {
            // Keep the preview UID available to save validation and relinking.
            // A removed name must not appear in the carousel or binding picker.
            Object.defineProperty(roster, target, {
                value: before, writable: true, configurable: true, enumerable: !!latest && !replaced
            });
        } else if (target) delete roster[target];
        stripSignature = '';
        sync();
    }
    async function refreshOtherCards() {
        const generation = ++portraitGeneration;
        const owner = target;
        const data = await RequestHelper.fetchJson('/api/characters', {cache:'no-store'});
        if (generation === portraitGeneration && owner === target && !switching) {
            mergeRosterKeepingPreview(data['猫娘'] || {});
        }
    }
    // A cloud restore may keep the same model but change settings that the next
    // save would overwrite. Ignore inactive models and object key order.
    function appearanceKey(card) {
        const avatar = card._reserved?.avatar ?? card.avatar ?? {};
        const config = key => avatar[key] ?? card[key];
        const path = key => typeof config(key) === 'string' ? config(key) : config(key)?.model_path;
        const type = card.model_type || avatar.model_type || (path('vrm') || path('mmd') ? 'live3d' : 'live2d');
        const kind = type === 'live3d' || type === 'vrm'
            ? avatar.live3d_sub_type || card.live3d_sub_type || (path('vrm') ? 'vrm' : 'mmd') : type;
        const active = config(kind);
        const settings = [kind, active];
        if (kind === 'vrm') {
            settings.push(card.lighting, card.vrm_animation, card.idle_animation ?? card.idleAnimations ?? card.idleAnimation);
        } else if (kind === 'mmd') {
            settings.push(card.mmd_animation, card.mmd_idle_animations ?? card.mmd_idle_animation);
        } else if (kind === 'live2d') {
            settings.push(avatar.asset_source_id ?? card.live2d_item_id, card.live2d_idle_animation);
        }
        return JSON.stringify(settings, (_, value) => value && typeof value === 'object' && !Array.isArray(value)
            ? Object.fromEntries(Object.keys(value).sort().map(key => [key, value[key]])) : value);
    }
    const rosterUid = card => card?._reserved?.character_uid || card?.character_uid || '';
    function sameAppearance(before, current) {
        return before && current && rosterUid(before) === rosterUid(current) &&
            appearanceKey(before) === appearanceKey(current);
    }
    function bindingChanged() {
        window.dispatchEvent(new CustomEvent('wardrobe:error', {detail:tr('bindingChangedRetry')}));
        return false;
    }
    window.wardrobeCheckSaveTarget = async (name, attempt = {}) => {
        const before = roster[target];
        if (!name || name !== target || !before) return bindingChanged();
        const generation = portraitGeneration;
        // Without a name in the URL, the selection may still be waiting for
        // page_config. Only a save read started after its roster read can win.
        const selection = pendingCardSelection?.generation === generation ? pendingCardSelection : null;
        const newerRead = selection?.readingRoster;
        const next = (await RequestHelper.fetchJson('/api/characters', {cache:'no-store'}))['猫娘'];
        const latest = next?.[name];
        const stillCurrent = () => name === target && sameAppearance(before, roster[target]);
        if (!stillCurrent()) return bindingChanged();
        if (!latest || rosterUid(before) !== rosterUid(latest)) {
            // Offer re-selection immediately, without superseding a newer read.
            if (next && generation === portraitGeneration && !switching) {
                // Preserve a pending switch, but don't let its older list undo
                // this update if the user cancels the switch.
                if (selection && !newerRead) return bindingChanged();
                if (selection) selection.latest = next;
                else ++portraitGeneration;
                mergeRosterKeepingPreview(next);
            }
            return bindingChanged();
        }
        // Pin the identity we checked, even if the server replaces the card
        // while the overwrite prompt is open. Null explicitly guards legacy cards.
        attempt.checkedUid = rosterUid(before) || null;
        if (appearanceKey(before) === appearanceKey(latest)) return true;
        if (!await window.confirmWardrobeOverwrite()) return false;
        if (!stillCurrent()) return bindingChanged();
        // Keep consent local to this attempt. A failed write must not advance
        // the baseline, nor can a later roster read stand in for this snapshot.
        attempt.confirmed = {before, latest};
        return true;
    };
    async function characters(selected = '', previous = null, checkRestore = false) {
        const generation = ++portraitGeneration;
        if (selected || previous) pendingCardSelection = {generation};
        try {
            return await loadCharacterRoster(generation, selected, previous, checkRestore);
        } finally {
            if (pendingCardSelection?.generation === generation) pendingCardSelection = null;
        }
    }
    async function loadCharacterRoster(generation, selected, previous, checkRestore) {
        const owner = target;
        const search = location.search;
        const changed = () => owner !== target || search !== location.search;
        const current = new URLSearchParams(search).get('lanlan_name')
            || (await RequestHelper.fetchJson('/api/config/page_config')).lanlan_name;
        const selection = pendingCardSelection?.generation === generation ? pendingCardSelection : null;
        if (selection) selection.readingRoster = true;
        const data = await RequestHelper.fetchJson('/api/characters', {cache:'no-store'});
        if (generation !== portraitGeneration) return;
        if (changed()) return characters('', null, checkRestore);
        if (checkRestore && switching) return;
        let next = selection?.latest || data['猫娘'] || {};
        const trySwitch = async name => {
            let loaded;
            try {
                loaded = await selectCharacter(name, rosterUid(next[name]) || null);
                return loaded;
            } finally {
                if (!loaded && generation === portraitGeneration && !changed()) mergeRosterKeepingPreview(selection?.latest || next);
            }
        };
        const before = roster[current];
        const latest = next[current];
        if (!checkRestore && !switching && target === current && before && latest &&
            rosterUid(before) !== rosterUid(latest)) {
            // A save receipt for the old UID cannot admit a namesake.
            return mergeRosterKeepingPreview(next);
        }
        if (checkRestore && target === current && before && latest &&
            (!selected || selected === current) && !pendingTransfer?.detached &&
            (rosterUid(before) !== rosterUid(latest) || appearanceKey(before) !== appearanceKey(latest))) {
            // The normal character loader asks before discarding a draft. On
            // cancellation keep the old baseline for the pre-save comparison.
            return trySwitch(current);
        }
        const names = Object.keys(next);
        if (!switching && names.length && !pendingTransfer?.detached) {
            const added = previous && names.find(name => !previous.has(name));
            let desired = names.includes(selected) ? selected : added || current;
            if (!names.includes(desired)) {
                const active = (await RequestHelper.fetchJson('/api/config/page_config')).lanlan_name;
                if (generation !== portraitGeneration) return;
                if (changed()) return characters('', null, checkRestore);
                next = selection?.latest || next;
                const available = Object.keys(next);
                if (!available.length) return mergeRosterKeepingPreview(next);
                desired = available.includes(active) ? active : available[0];
            }
            if (desired !== current) return trySwitch(desired);
        }
        // During recovery a refresh may replace the candidate, but only the
        // confirmed link can attach it to the draft.
        if (target === current && pendingTransfer?.detached && !before) return mergeRosterKeepingPreview(next);
        if (checkRestore && target === current && before && !latest) return mergeRosterKeepingPreview(next);
        // A successful switch refreshes the roster itself. Until then, a
        // cancelled or failed switch must leave the loaded baseline intact.
        roster = next;
        if (target !== current || !groups.length || groupSnapshot?.key !== groupKey(current)) {
            target = current;
            loadGroups();
        }
        // A character's saved preview can finish before the card list request.
        if (deferredPreview?.selected && catalog().includes(deferredPreview)) {
            restorePreview(deferredPreview);
        }
        deferredPreview = null;
        stripSignature = '';
        skinOptions = [];
        sync();
        reveal(list, list.querySelector('[aria-pressed=true]'));
        updateArrows();
    }
    function applySavedAppearance({characterName, savedAppearance}, confirmed) {
        const card = confirmed && sameAppearance(confirmed.before, roster[target]) ? confirmed.latest : roster[target];
        if (characterName !== target || !card || !savedAppearance ||
            rosterUid(card) !== (savedAppearance.uid || '')) return;
        const {kind, fields, asset_source_id} = savedAppearance;
        if (!['vrm','mmd','live2d','pngtuber'].includes(kind) || !fields) return;
        const type = kind === 'vrm' || kind === 'mmd' ? 'live3d' : kind;
        const avatar = {...(card._reserved?.avatar ?? card.avatar), model_type:type, asset_source_id};
        if (type === 'live3d') avatar.live3d_sub_type = kind;
        const previous = typeof avatar[kind] === 'object' ? avatar[kind] : {};
        avatar[kind] = kind === 'pngtuber' ? fields : {...previous, ...fields};
        const updated = {...card, model_type:type, _reserved:{...card._reserved, avatar}};
        // Keep the flat aliases read by appearanceKey in sync with the PUT.
        if (kind === 'vrm' && fields.lighting) updated.lighting = fields.lighting;
        if ('animation' in fields && type === 'live3d') updated[kind + '_animation'] = fields.animation;
        if ('idle_animation' in fields) {
            if (kind === 'vrm') updated.idle_animation = fields.idle_animation;
            if (kind === 'mmd') updated.mmd_idle_animations = fields.idle_animation;
            if (kind === 'live2d') updated.live2d_idle_animation = fields.idle_animation;
        }
        roster[target] = updated;
    }
    async function refreshBindings({afterSave = false, submission = null, confirmed = null} = {}) {
        try {
            if (afterSave) window.clearWardrobeManualOptions?.();
            if (afterSave && submission) {
                // A normal save leaves the controls in place. Only a card
                // switch or binding restore below actually reloads the preview.
                applySavedAppearance(submission, confirmed);
                stripSignature = '';
                skinOptions = [];
                sync();
                await refreshOtherCards();
                return !!target;
            }
            await characters('', null, !afterSave);
            return !!target;
        } catch (error) {
            console.warn('Character portraits unavailable', error);
            window.dispatchEvent(new CustomEvent('wardrobe:error', { detail: tr('retry') }));
            return false;
        }
    }
    function translateWardrobe() {
        panel.querySelector('.salon-light').textContent = tr('light') + ' ↗';
        panel.querySelector('.salon-folder').title = tr('importSkin');
        panel.querySelector('.salon-delete').title = tr('deleteModel');
        manage.title = tr('cards');
        panel.querySelector('.le-back').setAttribute('aria-label', tr('back'));
        Array.from(rail.children).forEach((button,index) => {
            if (button !== face && button !== touchShortcut) button.querySelector('span').textContent = tr(labels[index]);
        });
        pngRail.querySelectorAll('span').forEach((el,i) => el.textContent = tr(['model','preview','position'][i]));
        placement.querySelector('.salon-heading span').textContent = tr('sizePosition');
        placement.querySelector('[data-reset-png]').textContent = tr('reset');
        placement.querySelector('p').textContent = tr('moveHint');
        placement.querySelectorAll('[data-placement]').forEach((row,i) => {
            const label = tr(['size','horizontal','vertical'][i]);
            row.querySelector('span').textContent = label;
            row.querySelectorAll('button').forEach(btn => btn.setAttribute('aria-label', label + ' ' + btn.textContent));
        });
        center.title = tr('center');
        center.querySelector('span').textContent = tr('center');
        panel.querySelector('.salon-heading span').textContent = tr('skins');
        panel.querySelector('.salon-heading [data-view]').textContent = tr('models');
        panel.querySelector('.salon-characters .salon-heading span').textContent = tr('characters');
        panel.querySelector('.salon-manage').textContent = tr('cards') + ' ↗';
        addRole.textContent = '＋ ' + tr('addRole');
        addSkin.textContent = '＋ ' + tr('addSkin');
        intent.querySelector('button').textContent = '‹ ' + tr('back');
        forms.setAttribute('aria-label', tr('skins'));
        pages.firstElementChild.setAttribute('aria-label', tr('previous'));
        pages.lastElementChild.setAttribute('aria-label', tr('next'));
        tools.setAttribute('aria-label', tr('appearance'));
        for (const button of tools.querySelectorAll('button')) {
            button.title = button.dataset.view === 'looks' ? tr('skins') : tr('models');
            button.setAttribute('aria-label', button.title);
        }
        for (const arrow of [list.previousElementSibling, list.nextElementSibling]) {
            arrow.title = arrow === list.previousElementSibling ? tr('previous') : tr('next');
            arrow.setAttribute('aria-label', arrow.title);
        }
        translateFace();
        translateIntent();
        syncTouchShortcut();
        stripSignature = '';
        sync();
        if (panel.dataset.editor) liveEditor.open(panel.dataset.editor);
    }
    window.addEventListener('localechange', translateWardrobe);
    if (window.i18next?.isInitialized) translateWardrobe();
    window.refreshWardrobeBindings = refreshBindings;
    if (window.previewWardrobeCharacter) refreshBindings();
    else window.addEventListener('wardrobe:controller-ready', refreshBindings, {once:true});
})();
