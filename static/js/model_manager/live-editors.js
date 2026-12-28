// The model stays mounted while the side panel switches editors.
window.createLiveEditors = function (panel, tr, framePreview) {
    const root = panel.querySelector('#live-editor');
    const body = root.querySelector('.le-body');
    const zoom = root.querySelector('.le-zoom');
    function closeup(enabled) {
        panel.toggleAttribute('data-closeup',enabled);
        zoom.textContent = enabled ? tr('full') : tr('closeup');
        framePreview();
    }
    zoom.onclick = () => closeup(!panel.hasAttribute('data-closeup'));
    const reset = root.querySelector('.le-reset');
    const save = panel.querySelector('.le-save');
    const note = text => root.querySelector('.le-note').textContent = text;
    const drafts = new Map();
    const pendingMirrors = new Set();
    window.hasWardrobeEditorDrafts = () => drafts.size > 0 || pendingMirrors.size > 0 ||
        !!window.wardrobeHasRecoveryDraft?.() || !!window.wardrobeRollbackPending?.();
    const pending = new Map();
    let session;
    const current = s => session === s && window.getWardrobeLiveModel()?.model === s.model;
    const node = (tag, cls, text) => {
        const el = document.createElement(tag);
        el.className = cls;
        if (text != null) el.textContent = text;
        return el;
    };
    function button(label, fn, cls = '') {
        const el = node('button', cls, label);
        el.type = 'button';
        el.onclick = fn;
        return el;
    }
    function close() {
        if (panel.hasAttribute('data-closeup')) closeup(false);
        session?.cleanup?.();
        session = null;
        root.hidden = save.hidden = true;
        delete panel.dataset.editor;
        body.replaceChildren();
        reset.onclick = save.onclick = null;
    }
    async function request(url, payload) {
        const data = await RequestHelper.fetchJson(url, payload ? {
            send:window.localMutationFetch,
            method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)
        } : {});
        if (!data?.success) throw new Error(data?.error || tr('failed'));
        return data;
    }
    async function open(kind) {
        close();
        const s = session = {...window.getWardrobeLiveModel(), kind};
        const face = kind === 'face';
        panel.dataset.editor = kind;
        zoom.hidden = !face;
        zoom.textContent = tr('closeup');
        root.querySelector('small').hidden = face;
        root.hidden = save.hidden = false;
        root.querySelector('strong').textContent = face ? tr('face') : tr('mapping');
        root.querySelector('.le-meta span').textContent = s.name || '—';
        reset.textContent = face ? '↺ ' + tr('resetAll') : '↺ ' + tr('revert');
        save.textContent = face ? tr('saveFace') : tr('saveMapping');
        save.disabled = reset.disabled = true;
        body.inert = false;
        note(tr('loading'));
        if (!s.model) return note(tr('choose'));
        s.key = kind + ':' + s.path;
        try {
            await pending.get(s.key)?.catch(() => {});
            if (!current(s)) return;
            if (face) await parameters(s);
            else await emotions(s);
            if (!current(s)) return;
            reset.disabled = false;
            save.disabled = !drafts.has(s.key) && !pendingMirrors.has(s.key);
            save.onclick = async () => {
                if (!current(s) || save.disabled) return;
                save.disabled = reset.disabled = body.inert = true;
                note(tr('saving'));
                try {
                    const cachedDraft = drafts.get(s.key);
                    const task = s.persist();
                    pending.set(s.key,task);
                    const message = await task;
                    if (drafts.get(s.key) === cachedDraft) drafts.delete(s.key);
                    if (current(s)) s.draft = {};
                    if (current(s)) note(message || tr('saved'));
                } catch (err) {
                    if (current(s)) {
                        note(err.message);
                        save.disabled = false;
                    }
                } finally {
                    pending.delete(s.key);
                    if (current(s)) reset.disabled = body.inert = false;
                }
            };
        } catch (err) {
            if (current(s)) note(err.message);
        }
    }
    function changed(s) {
        window._modelManagerDraftExitConfirmed = false;
        drafts.set(s.key, s.draft);
        save.disabled = false;
        note(tr('unsaved'));
    }
    const names = ['happy','sad','angry','neutral','surprised','Idle'];
    const moodLabel = index => tr(names[index].toLowerCase());
    const faces = ['M8 14q4 6 8 0','M8 17q4-5 8 0','M9 16q3-3 6 0','M9 15h6','M10 15a2 2 0 1 0 4 0a2 2 0 1 0-4 0','M10 15q2 2 4 0'];
    function files(config, key, mood) {
        const list = config[key]?.[mood] ?? config[mood]?.[key.slice(0,-1)];
        return Array.isArray(list) ? list : list ? [list] : [];
    }
    async function emotions(s) {
        const data = await request(s.mappingUrl);
        if (!current(s)) return;
        if (!data.config) throw new Error(tr('missing'));
        let base = data.config;
        s.draft = structuredClone(drafts.get(s.key) || {});
        let index = 0;
        const mood = () => names[index];
        const selected = key => s.draft[key]?.[mood()] ?? files(base,key,mood());
        const spelling = file => s.workshop ? Live2DManager.workshopExpressionFile(file) : file;
        const title = file => file.split('/').pop().replace(/\.(motion3|exp3)\.json$/i,'');
        function preview() {
            if (!current(s)) return;
            for (const key of ['motions','expressions']) {
                const type = key.slice(0,-1);
                const select = document.getElementById(type + '-select');
                const file = s[key].find(f => selected(key).includes(spelling(f)) || selected(key).includes(f));
                const value = file || '_no_' + type + '_';
                if (![...select.options].some(o => o.value === value)) continue;
                if (type === 'motion') {
                    window.previewWardrobeMotion(value);
                    continue;
                }
                select.value = value;
                select.dispatchEvent(new Event('change',{bubbles:true}));
                if (file && type === 'expression') document.getElementById('play-expression-btn').click();
            }
        }
        function render() {
            const grid = node('div','le-moods');
            names.forEach((name,i) => {
                const btn = button(moodLabel(i), () => { index = i; render(); });
                btn.setAttribute('aria-pressed',String(index === i));
                const icon = document.createElementNS('http://www.w3.org/2000/svg','svg');
                icon.setAttribute('viewBox','0 0 24 24');
                const eyes = i===5 ? 'M6 10q2 2 4 0m4 0q2 2 4 0' : i===2 ? 'M6 8l4 2m4 0 4-2M9 11v1m6 0v-1' : 'M8 9v1m8 0V9';
                icon.innerHTML = '<circle cx="12" cy="12" r="9.5"/><path d="'+eyes+faces[i]+'"/>';
                btn.prepend(icon);
                grid.append(btn);
            });
            body.replaceChildren(node('div','',tr('mood')),grid);
            const play = button('▷ ' + tr('preview') + ' · ' + moodLabel(index),preview,'le-play');
            function syncPlay() {
                play.disabled = !['motions','expressions'].some(k => s[k].some(f => selected(k).includes(spelling(f)) || selected(k).includes(f)));
            }
            for (const key of ['motions','expressions']) {
                const label = key==='motions' ? tr('motion') : tr('expression');
                const group = node('details','le-select');
                const heading = node('summary','');
                const choices = node('div','le-choices');
                const values = new Set(selected(key));
                const options = [...new Set([...s[key].map(spelling),...values])];
                function update() {
                    heading.textContent = !options.length ? tr('none') :
                        values.size ? [...values].map(title).join('、') : tr('select');
                    syncPlay();
                }
                update();
                if (!options.length) {
                    heading.onclick = () => false;
                    heading.setAttribute('aria-disabled','true');
                }
                for (const file of options) {
                    const line = node('label','', title(file));
                    line.title = file;
                    const box = node('input','');
                    box.type = 'checkbox';
                    box.checked = values.has(file);
                    box.onchange = () => {
                        if (box.checked) values.add(file); else values.delete(file);
                        s.draft[key] ||= {};
                        s.draft[key][mood()] = [...values];
                        changed(s);
                        update();
                    };
                    line.prepend(box);
                    choices.append(line);
                }
                group.append(heading,choices);
                body.append(node('div','',label),group);
            }
            body.append(play);
        }
        reset.onclick = () => {
            s.draft = {};
            drafts.delete(s.key);
            save.disabled = true;
            note('');
            render();
        };
        s.persist = async () => {
            base = await s.queueMappingChange(s.mappingUrl, async () => {
                const {config} = await request(s.mappingUrl);
                if (!config) throw new Error(tr('missing'));
                for (const [key, changes] of Object.entries(s.draft)) {
                    config[key] ||= {};
                    for (const [name, list] of Object.entries(changes)) {
                        // An explicit [] clears the server's matching FileReferences too.
                        config[key][name] = list;
                        if (config[name]) delete config[name][key.slice(0,-1)];
                    }
                }
                await request(s.mappingUrl,config);
                return config;
            });
            // A panel switch can finish before the write. Update only the
            // committed model and leave its verified, unrelated groups intact.
            if (window.getWardrobeLiveModel()?.model === s.model) {
                const manager = window.live2dManager;
                const mapping = manager.emotionMapping ||= {};
                for (const [key, changes] of Object.entries(s.draft)) {
                    Object.assign(mapping[key] ||= {}, changes);
                }
                if (s.draft.motions) {
                    // Keep Cubism's registered file/index pairs unchanged. Only
                    // groups edited on this model should bypass their old defaults.
                    const edited = manager._editedMotionGroups ||= new WeakMap();
                    const groups = edited.get(s.model) || new Set();
                    for (const mood of Object.keys(s.draft.motions)) groups.add(mood);
                    edited.set(s.model, groups);
                }
                await s.reloadMapping();
            }
        };
        render();
        note(drafts.has(s.key) ? tr('unsaved') : '');
    }
    async function parameters(s) {
        const manager = window.live2dManager;
        const internal = s.model.internalModel;
        const core = internal.coreModel;
        const id = encodeURIComponent(s.name);
        const data = await request('/api/live2d/model_parameters/'+id).catch(() => ({}));
        if (!current(s)) return;
        const labels = new Map((data.parameters || []).map(p => [p.id,p.name]));
        const catalog = manager._buildModelParameterCatalog(core);
        const saved = manager._normalizeModelParameters(core, manager.effectiveModelParameters || {});
        const groups = [[],[],[],[]];
        const tabs = [tr('eyes'),tr('brows'),tr('mouth'),tr('more')];
        s.draft = {...drafts.get(s.key)};
        const overrides = new Map();
        for (const p of catalog) {
            const i = p.index;
            const name = labels.get(p.id) || p.id || p.key;
            const min = core._parameterMinimumValues[i], max = core._parameterMaximumValues[i];
            if (!(max > min) || /^\*+$/.test(name)) continue;
            const blink = manager._isEyeBlinkParamId(p.key) || manager._isEyeBlinkParamId('param_'+i);
            const key = p.id + ' ' + name;
            const group = /brow|眉/i.test(key) ? 1 : /mouth|嘴|口型/i.test(key) ? 2 : /eye|眼|瞳/i.test(key) ? 0 : 3;
            const item = {...p, min, max, name, blink};
            if (/^Param(Eye|Brow|Mouth)/.test(p.id)) groups[group].unshift(item);
            else groups[group].push(item);
            if (Object.hasOwn(s.draft,p.key)) overrides.set(i,s.draft[p.key] ?? p.defaultValue ?? 0);
        }
        const preview = () => {
            for (const [index,value] of overrides) core.setParameterValueByIndex(index,value);
        };
        manager.setTemporaryPoseOverride('wardrobe-face', model => {
            if (model === core) preview();
        });
        s.cleanup = () => manager.clearTemporaryPoseOverride('wardrobe-face');
        const order = ['ParamEyeLOpen','ParamEyeROpen','ParamEyeLSmile','ParamEyeRSmile','ParamEyeBallX','ParamEyeBallY'];
        const rank = p => order.includes(p.id) ? order.indexOf(p.id) : order.length;
        groups[0].sort((a,b) => rank(a)-rank(b));
        let active = groups.findIndex(group => group.length);
        if (active < 0) throw new Error(tr('none'));
        const tabBar = node('div','le-tabs');
        const list = node('div','le-list');
        function render() {
            tabBar.replaceChildren();
            tabs.forEach((name,i) => {
                const btn = button(name, () => { active = i; render(); });
                btn.disabled = !groups[i].length;
                btn.setAttribute('aria-pressed',String(active === i));
                tabBar.append(btn);
            });
            list.replaceChildren();
            list.scrollTop = 0;
            for (const p of groups[active]) {
                const row = node('div','le-row');
                const line = node('div','le-line');
                const label = node('span','',p.name + (p.blink ? ' · ' + tr('previewOnly') : ''));
                label.title = p.key;
                const number = node('input','le-value');
                const slider = node('input','le-range');
                slider.type = 'range';
                number.type = 'number';
                for (const input of [number,slider]) {
                    input.min = p.min;
                    input.max = p.max;
                    input.step = 'any';
                    input.setAttribute('aria-label',p.name);
                }
                const refresh = value => {
                    number.value = value.toFixed(2);
                    slider.value = value;
                    slider.style.setProperty('--fill',100*(value-p.min)/(p.max-p.min)+'%');
                };
                refresh(overrides.get(p.index) ?? saved[p.key] ?? core.getParameterValueByIndex(p.index));
                function apply(value) {
                    const next = Math.min(p.max,Math.max(p.min,value));
                    refresh(next);
                    overrides.set(p.index,next);
                    if (!p.blink) {
                        s.draft[p.key] = next;
                        changed(s);
                    }
                }
                slider.oninput = () => apply(slider.valueAsNumber);
                number.onchange = () => Number.isFinite(number.valueAsNumber) ? apply(number.valueAsNumber) : refresh(slider.valueAsNumber);
                line.append(label,number);
                row.append(line,slider);
                list.append(row);
            }
        }
        body.replaceChildren(tabBar,list);
        render();
        const mirrorNote = () => pendingMirrors.has(s.key) ? tr('syncFailed') : '';
        note(drafts.has(s.key) ? tr('unsaved') : mirrorNote());
        reset.onclick = () => {
            s.draft = {};
            for (const p of groups.flat()) {
                const persisted = Object.hasOwn(saved, p.key);
                if (persisted || overrides.has(p.index)) overrides.set(p.index, p.defaultValue ?? 0);
                if (persisted) s.draft[p.key] = null;
            }
            if (Object.keys(s.draft).length) changed(s);
            else {
                drafts.delete(s.key);
                save.disabled = !pendingMirrors.has(s.key);
                note(mirrorNote());
            }
            render();
        };
        async function syncMirror(values) {
            try {
                await request('/api/live2d/save_model_parameters/'+id, {parameters:values});
                pendingMirrors.delete(s.key);
            } catch {
                throw new Error(tr('syncFailed'));
            }
        }
        s.persist = async () => {
            const prefs = await RequestHelper.fetchJson('/api/config/preferences');
            if (!Array.isArray(prefs)) throw new Error(tr('saveFailed'));
            const stored = manager._findModelPreference(prefs, s.path);
            const snapshot = stored?.parameters_mode === 'replace' && stored.parameters &&
                typeof stored.parameters === 'object' && !Array.isArray(stored.parameters);
            if (pendingMirrors.has(s.key) && !Object.keys(s.draft).length) {
                // A retry must mirror the latest committed snapshot, never replay
                // the old draft or write another window's layout back.
                if (!snapshot) throw new Error(tr('syncFailed'));
                return syncMirror(stored.parameters);
            }
            let directory = {};
            if (!snapshot) {
                // Preview tolerates a failed directory read. A replacement write
                // must distinguish that failure from a confirmed missing file.
                directory = s.workshop ? saved : (await request('/api/live2d/load_model_parameters/'+id)).parameters;
                if (!directory || typeof directory !== 'object' || Array.isArray(directory)) throw new Error(tr('saveFailed'));
            }
            if (s.model.internalModel?.coreModel !== core) throw new Error(tr('saveFailed'));
            const values = manager._mergeEffectiveModelParameters(directory, stored?.parameters, core, stored?.parameters_mode);
            for (const [key,val] of Object.entries(s.draft)) {
                if (val == null) delete values[key];
                else values[key] = val;
            }
            for (const p of groups.flat()) if (p.blink) delete values[p.key];
            // Never commit a transient wardrobe drag when saving face parameters.
            const layout = stored?.position && stored.scale ? stored : s.layout;
            if (!layout) throw new Error(tr('saveFailed'));
            const ok = await manager.saveUserPreferences(s.path, layout.position,
                layout.scale, values, layout.display, layout.viewport, 'replace');
            if (!ok) throw new Error(tr('saveFailed'));
            // Preferences are authoritative. Keep only a per-model mirror retry
            // after commit so additional edits start with a clean delta.
            drafts.delete(s.key);
            s.draft = {};
            if (!s.workshop) pendingMirrors.add(s.key);
            if (s.character) {
                const key = await getModelManagerParameterSaveMarkKey(s.character);
                const mark = JSON.stringify({lanlanName:s.character, modelName:s.name,
                    modelPath:s.markPath, timestamp:Date.now()});
                if (key) for (const storage of getModelManagerParameterSaveStorages()) {
                    try { storage.setItem(key, mark); } catch (_) { /* storage unavailable */ }
                }
                if (window._modelManagerCharacterName === s.character && window.getWardrobeLiveModel()?.model === s.model) {
                    window._modelManagerParameterEditedSinceSave = true;
                    window.hasUnsavedChanges = true;
                }
            }
            if (window.getWardrobeLiveModel()?.model === s.model) {
                manager._applyEffectiveModelParameters(s.model,{},values,null,'replace');
                for (const key of Object.keys(saved)) delete saved[key];
                Object.assign(saved,values);
                for (const p of groups.flat()) if (!p.blink) overrides.delete(p.index);
                if (current(s)) render();
            }
            sendMessageToMainPage('reload_model_parameters',{lanlan_name:s.character || '',model_name:s.name,model_path:s.path});
            if (!s.workshop) await syncMirror(values);
        };
    }
    window.addEventListener('wardrobe:model-ready', () => {
        if (session) open(session.kind);
    });
    // Both 3D APIs write by model name, while drafts also distinguish model paths.
    // Keep the request in the host so replacing a frame cannot release its lock.
    const emotionSaves = {mmd: new Set(), vrm: new Set()};
    function notifyMmdSave(name) {
        const key = 'neko_mmd_emotion_mapping_changed';
        try {
            window.localStorage.setItem(key, JSON.stringify({model:name}));
            window.localStorage.removeItem(key);
        } catch {
            try {
                const channel = new window.BroadcastChannel(key);
                try { channel.postMessage({model:name}); } finally { channel.close(); }
                return;
            } catch (error) {
                console.warn('Cannot broadcast MMD mapping change', error);
            }
        }
        // Storage events do not reach the sending window.
        const manager = window.mmdManager;
        if (manager?.currentModel?.configName === name) void manager.expression?.loadMoodMap(name);
    }
    async function saveMapping(type, name, body, key, snapshot, timeoutMs) {
        const saves = emotionSaves[type];
        if (saves.has(name)) return;
        const vrm = type === 'vrm';
        const url = vrm ? '/api/model/vrm/emotion_mapping/' + encodeURIComponent(name)
            : '/api/model/mmd/emotion_mapping';
        const signal = vrm ? window.AbortSignal.timeout(timeoutMs) : undefined;
        saves.add(name);
        let committed = false;
        try {
            const response = await window.localMutationFetch(url, {
                method:'POST', headers:{'Content-Type':'application/json'}, body, signal
            });
            if (!response.ok) throw new Error('HTTP ' + response.status);
            const data = await response.json();
            signal?.throwIfAborted();
            if (data?.success) {
                committed = true;
                if (drafts.get(key) === snapshot) drafts.delete(key);
                if (!vrm) {
                    try { notifyMmdSave(name); }
                    catch (error) { console.warn('Cannot refresh MMD mapping', error); }
                }
            }
            return data;
        } finally {
            saves.delete(name);
            panel.querySelector('#salon-3d-emotion')?.dispatchEvent(
                new window.CustomEvent(type + '-save-finished', {detail:{name, committed}})
            );
        }
    }
    // Keep only data in the wardrobe, never the replaced iframe or its DOM.
    function emotionDraft(type, model) {
        const name = model.name;
        const key = JSON.stringify([type, model.url || model.path, name]);
        return {
            get saving() { return emotionSaves[type].has(name); },
            saveMmd: type === 'mmd' ? (body, snapshot) => saveMapping(type, name, body, key, snapshot) : undefined,
            saveVrm: type === 'vrm' ? (body, snapshot, timeoutMs) =>
                saveMapping(type, name, body, key, snapshot, timeoutMs) : undefined,
            read: () => drafts.get(key),
            write(mapping) {
                window._modelManagerDraftExitConfirmed = false;
                drafts.set(key, structuredClone(mapping));
            },
            saved(snapshot) {
                if (drafts.get(key) === snapshot) drafts.delete(key);
            }
        };
    }
    return {open, close, emotionDraft};
};
