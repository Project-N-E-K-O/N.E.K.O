const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const { JSDOM } = createRequire(path.join(root, 'frontend/react-neko-chat/package.json'))('jsdom');
const read = file => fs.readFileSync(path.join(root, 'static', file), 'utf8');
const model = read('live2d/live2d-model.js');
const helpers = model.slice(model.indexOf('Live2DManager.prototype._normalizeModelPreferencePath ='),
    model.indexOf('Live2DManager.prototype._loadModelDirectoryParameters ='));

function fixture(t) {
    const dom = new JSDOM('<section id="live-editor"><strong></strong><small></small>' +
        '<div class="le-meta"><span></span></div><div class="le-body"></div><div class="le-note"></div>' +
        '<button class="le-zoom"></button><button class="le-reset"></button></section><button class="le-save"></button>',
        {url:'http://localhost/model_manager', runScripts:'outside-only'});
    const {window} = dom;
    t.after(() => window.close());
    const panel = window.document.body;
    const coreModel = {_parameterMinimumValues:[0,0,0], _parameterMaximumValues:[1,1,1],
        getParameterValueByIndex:()=>0};
    const active = {name:'cat', path:'/cat', model:{internalModel:{coreModel}},
        mappingUrl:'/mapping', motions:[], expressions:['happy.exp3.json'], reloadMapping:async()=>{}};
    const state = {prefs:{model_path:'/cat', position:{x:4}, scale:{x:1}, parameters_mode:'replace',
        parameters:{a:0.1}}, writes:[], mirrors:[], mapping:{expressions:{happy:['happy.exp3.json']}}};
    class Live2DManager {}
    window.getWardrobeLiveModel = () => active;
    const manager = window.live2dManager = Object.assign(new Live2DManager(), {
        emotionMapping:structuredClone(state.mapping),
        effectiveModelParameters:{a:0.1},
        _buildModelParameterCatalog:()=>['a','b','blink'].map((key,index)=>({key,id:key,index})),
        _normalizeModelParameters:(_,values)=>({...values}),
        _isEyeBlinkParamId:key=>key==='blink',
        setTemporaryPoseOverride(){}, clearTemporaryPoseOverride(){},
        _applyEffectiveModelParameters(_,dir,values){ this.effectiveModelParameters = {...values}; },
        async saveUserPreferences(model_path,position,scale,parameters,display,viewport,parameters_mode) {
            state.prefs = structuredClone({model_path,position,scale,parameters,display,viewport,parameters_mode});
            state.writes.push(state.prefs);
            return true;
        }
    });
    window.eval(read('js/local-mutation-fetch.js'));
    const RequestHelper = {async fetchJson(url,opts = {}) {
        if (opts?.method === 'POST') assert.equal(opts.send,window.localMutationFetch);
        if (url==='/api/config/preferences') return [structuredClone(state.prefs)];
        if (url==='/api/live2d/model_parameters/cat') return {success:true};
        if (url==='/api/live2d/load_model_parameters/cat') {
            return state.directory ?? {success:true,parameters:{b:0.2}};
        }
        if (url==='/api/live2d/save_model_parameters/cat') {
            state.mirrors.push(JSON.parse(opts.body).parameters);
            return {success: !state.failMirror};
        }
        assert.equal(url,'/mapping');
        if (opts.body) {
            await state.beforeWrite?.();
            state.mapping = JSON.parse(opts.body);
        }
        return {success:true,config:structuredClone(state.mapping)};
    }};
    const controller = read('js/model_manager/page-controller.js');
    const sidebar = {
        RequestHelper, modelManagerMutationFetch:window.localMutationFetch,
        emotionMappingUrl:()=>active.mappingUrl, live2dPreviewStillCurrent:()=>true
    };
    vm.runInNewContext(
        controller.slice(controller.indexOf('const mappingChanges = '),controller.indexOf('// 添加常驻表情')) +
        controller.slice(controller.indexOf('function savePersistentExpressions('),controller.indexOf('// 删除常驻表情')),
        sidebar
    );
    active.queueMappingChange = sidebar.queueMappingChange;
    vm.runInNewContext(helpers + read('js/model_manager/live-editors.js'), {
        Live2DManager, window, document:window.document, structuredClone, RequestHelper, sendMessageToMainPage(){}
    });
    const editor = window.createLiveEditors(panel, k=>k, ()=>{});
    const set = (key,value) => {
        const field = panel.querySelector('.le-value[aria-label="'+key+'"]');
        field.value = value;
        field.onchange();
    };
    return {window,panel,state,manager,editor,set,sidebar,save:panel.querySelector('.le-save')};
}

test('face edits merge with fresh layout and parameters, excluding blink overrides', async t => {
    const {state,editor,set,save} = fixture(t);
    await editor.open('face');
    set('a',0.3);
    state.prefs.position.x = 8;
    state.prefs.parameters = {a:0.4,b:0.7,blink:1};
    await save.onclick();
    assert.deepEqual(state.writes[0].parameters,{a:0.3,b:0.7});
    assert.equal(state.writes[0].position.x,8);
    assert.equal(state.writes[0].parameters_mode,'replace');
    assert.deepEqual(state.mirrors,[{a:0.3,b:0.7}]);
});

test('face reset removes only edited keys and honors an empty replacement over legacy files', async t => {
    const {panel,state,editor,save,set} = fixture(t);
    await editor.open('face');
    panel.querySelector('.le-reset').click();
    state.prefs.parameters = {a:0.2,b:0.8};
    await save.onclick();
    assert.deepEqual(state.writes[0].parameters,{b:0.8});
    state.prefs.parameters = {};
    set('a',0.9);
    await save.onclick();
    assert.deepEqual(state.writes[1].parameters,{a:0.9});
    delete state.prefs.parameters_mode;
    set('a',0.7);
    await save.onclick();
    assert.deepEqual(state.writes[2].parameters,{a:0.7,b:0.2});
});

test('legacy directory read failures preserve edits and block both writes until a successful read', async t => {
    const {window,state,editor,set,save} = fixture(t);
    delete state.prefs.parameters_mode;
    await editor.open('face');
    set('a',0.6);
    for (const result of [{success:false,parameters:{}},{success:true,parameters:null}]) {
        state.directory = result;
        await save.onclick();
        assert.equal(state.writes.length,0);
        assert.equal(state.mirrors.length,0);
        assert.equal(save.disabled,false);
        assert.equal(window.hasWardrobeEditorDrafts(),true);
    }
    state.directory = {success:true,parameters:{}};
    await save.onclick();
    assert.deepEqual(state.mirrors,[{a:0.6}]);
});

test('failed mirror can retry immediately and after reopening without replaying a preference write', async t => {
    const {panel,state,editor,set,save,window} = fixture(t);
    await editor.open('face');
    set('a',0.3);
    state.failMirror = true;
    await save.onclick();
    assert.equal(save.disabled,false);
    assert.equal(window.hasWardrobeEditorDrafts(),true);
    await save.onclick();
    editor.close();
    await editor.open('face');
    assert.equal(panel.querySelector('.le-note').textContent,'syncFailed');
    assert.equal(save.disabled,false);
    state.prefs.parameters = {b:0.6};
    state.failMirror = false;
    await save.onclick();
    assert.equal(state.writes.length,1);
    assert.deepEqual(state.mirrors,[{a:0.3},{a:0.3},{b:0.6}]);
    assert.equal(save.disabled,true);
    assert.equal(window.hasWardrobeEditorDrafts(),false);
});

test('new edits following a failed mirror do not replay previously committed fields', async t => {
    const {state,editor,set,save} = fixture(t);
    await editor.open('face');
    state.failMirror = true;
    set('a',0.6);
    await save.onclick();
    state.prefs.parameters = {a:0.8};
    state.failMirror = false;
    set('b',0.4);
    await save.onclick();
    assert.deepEqual(state.mirrors,[{a:0.6},{a:0.8,b:0.4}]);
});

test('saved motion edits override only the current model and keep runtime groups intact', async t => {
    const {window,panel,state,manager,editor,save} = fixture(t);
    const active = window.getWardrobeLiveModel();
    active.motions = ['a.motion3.json','b.motion3.json'];
    state.mapping.motions = {happy:[active.motions[0]]};
    const native = manager.fileReferences = {Motions:{happy:[{File:active.motions[0]}]}};
    await editor.open('mood');
    const boxes = panel.querySelectorAll('.le-choices input');
    boxes[0].click();
    boxes[1].click();
    await save.onclick();
    assert.deepEqual([...manager.emotionMapping.motions.happy],[active.motions[1]]);
    assert.deepEqual([...manager._editedMotionGroups.get(active.model)],['happy']);
    assert.equal(manager._editedMotionGroups.has({}),false);
    boxes[1].click();
    await save.onclick();
    assert.deepEqual([...manager.emotionMapping.motions.happy],[]);
    assert.deepEqual(native.Motions.happy,[{File:active.motions[0]}]);
});

for (const success of [true,false]) {
    test('reopening touch bindings waits for the inline area write, success='+success, async t => {
        const dom = new JSDOM('<section></section>');
        const {window} = dom;
        const {document} = window;
        t.after(()=>window.close());
        const model = {internalModel:{settings:{json:{}}}};
        window.lanlan_config = {lanlan_name:'A'};
        window.live2dManager = {modelName:'cat',getCurrentModel:()=>model,
            _touchSetLoadedAt:1,touchSet:{cat:{head:{motions:[],expressions:[]}}}};
        let finish;
        const writes = [];
        const ctx = {window,document,URLSearchParams,console:{log(){},error(){}},
            fetch:async (_,opts)=>{
                writes.push(JSON.parse(opts.body).touch_set);
                if (writes.length === 1) await new Promise(resolve=>{finish=resolve;});
                return {json:async()=>({success:writes.length > 1 || success})};
            },
            touchConfigIcon:()=>null,touchAnimText:(_,fallback)=>fallback,closeAllMultiselects(){},closeMultiSelect(){},
            showSaveIndicator(){},broadcastTouchSetUpdated(){},setTimeout(){},
            touchConfigDirty:false,autoSaveTimeout:null,isSaving:false,
            renderTouchAreaConfigList(el,_hits,_motions,_expressions,data){el.textContent=JSON.stringify(data);},
            collectAllTouchSetData:()=>JSON.parse(document.querySelector('.hitarea-config').textContent),
            saveButton:{},cancelButton:{},inline:document.querySelector('section'),saveBeforeCloseInProgress:false,
            manager:window.live2dManager,model,selectionToNormalizedRect:()=>({x:0,y:0,width:1,height:1}),
            getEffectivePiecesForDraft:()=>[{}],draftAreaId:'extra',draftCreatedAt:1,nameInput:{value:'New area'}
        };
        const src=read('touch-config.js');
        const part=(start,end)=>src.slice(src.indexOf(start),src.indexOf(end,src.indexOf(start)));
        vm.runInNewContext(part('function getCurrentModelTouchSet()', 'async function InitializationTouchSet(')
            +part('async function saveTouchSetToServer(', 'function collectAllTouchSetData(')
            +part('function showTouchSetConfigWindow(', 'function getMotionOptionsForTouchConfig(')
            +part('async function waitForActiveTouchSetSave()', 'floatingWindow.onClose = async function()'),ctx);
        await ctx.touchPage_open({inlineHost:ctx.inline});
        const saving=ctx.saveButton.onclick();
        await new Promise(resolve=>setImmediate(resolve));
        ctx.inline.dispatchEvent(new window.Event('touch-config-close'));
        ctx.inline.remove();
        const transient=document.createElement('section');
        document.body.append(transient);
        const abandoned=ctx.touchPage_open({inlineHost:transient});
        transient.remove();
        const next=document.createElement('section');
        document.body.append(next);
        const reopening=ctx.touchPage_open({inlineHost:next});
        assert.equal(next.querySelector('.hitarea-config'),null);
        finish();
        await Promise.all([saving,abandoned,reopening]);
        assert.equal(transient.querySelector('.hitarea-config'),null);
        assert.equal(Boolean(ctx.collectAllTouchSetData().extra),success);
        await ctx.saveTouchSetToServer();
        assert.equal(writes.length,2);
        assert.equal(Boolean(writes[1].extra),success);
        assert.ok(writes[1].head);
    });
}

test('mapping queues isolate models and release failed saves', async t => {
    const {sidebar:{queueMappingChange}} = fixture(t);
    const gate = Promise.withResolvers();
    const first = queueMappingChange('/cat', () => gate.promise);
    const next = queueMappingChange('/cat', () => 'recovered');
    assert.equal(await queueMappingChange('/other', () => 'independent'), 'independent');
    gate.reject(new Error('save failed'));
    await assert.rejects(first, /save failed/);
    assert.equal(await next, 'recovered');
});

for (const moodFirst of [true, false]) {
    test('mood edits survive overlapping persistent expression ' + (moodFirst ? 'add' : 'remove'), async t => {
        const {panel,state,editor,save,sidebar} = fixture(t);
        const files = ['idle.exp3.json'];
        if (!moodFirst) state.mapping.expressions['常驻'] = files;
        await editor.open('mood');
        panel.querySelector('.le-choices input').click();
        const editPersistent = () => sidebar.changePersistentExpressions(1, ({config}) => {
            config.expressions['常驻'] = moodFirst ? files : [];
            return config;
        });
        const started = Promise.withResolvers();
        const release = Promise.withResolvers();
        let writes = 0;
        state.beforeWrite = async () => {
            if (++writes === 1) {
                started.resolve();
                await release.promise;
            }
        };
        const first = moodFirst ? save.onclick() : editPersistent();
        await started.promise;
        if (moodFirst) editor.close();
        const second = moodFirst ? editPersistent() : save.onclick();
        await new Promise(resolve => setImmediate(resolve));
        const concurrentWrites = writes;
        release.resolve();
        await Promise.all([first,second]);
        assert.equal(concurrentWrites,1);
        assert.equal(writes,2);
        assert.deepEqual(state.mapping.expressions.happy,[]);
        assert.deepEqual(state.mapping.expressions['常驻'],moodFirst ? files : []);
    });
}

test('unchecking the final expression explicitly clears the saved and active group', async t => {
    const {panel,state,manager,editor,save} = fixture(t);
    await editor.open('mood');
    const box = panel.querySelector('.le-choices input');
    assert.equal(box.checked,true);
    box.click();
    await save.onclick();
    assert.deepEqual(state.mapping.expressions.happy,[]);
    assert.deepEqual([...manager.emotionMapping.expressions.happy],[]);
});

for (const type of ['mmd', 'vrm']) {
    function inlineFixture(t) {
        const {window, panel, editor} = fixture(t);
        const wardrobe = read('js/model_manager/wardrobe.js');
        const models = {selectedOptions:[]};
        const ctx = {window, document:window.document, liveEditor:editor, models,
            controls:panel.querySelector('.le-save'), is3D:()=>true, tr:key=>key};
        vm.runInNewContext('let moodFrame;' + wardrobe.slice(wardrobe.indexOf('function syncMoodFrame('),
            wardrobe.indexOf("document.getElementById('live3d-emotion-config-btn').addEventListener")),ctx);
        const html = fs.readFileSync(path.join(root,'templates',type+'_emotion_manager.html'),'utf8');
        const flush = () => new Promise(resolve=>setImmediate(resolve));
        const mappings = new Map();
        async function open(url, saving = false, readBarrier = null) {
            models.selectedOptions = [{value:url, dataset:{subType:type}, textContent:'cat'}];
            ctx.syncMoodFrame('looks');
            ctx.syncMoodFrame('mood');
            const w = panel.querySelector('#salon-3d-emotion').contentWindow;
            w.document.open();
            w.document.write(html);
            w.document.close();
            w.CSS = {escape:String};
            window.mmdManager = {currentModel:{url},expression:{getMorphNames:()=>['happy','sad']}};
            window.VRMEmotionSource = {request:info=>({state:'ready', modelUrl:info.url, expressions:['happy','sad']}),
                isCurrent:()=>true};
            w.fetch = async (endpoint,init) => {
                if (endpoint.endsWith('/mutation_token')) return {ok:true,json:async()=>({autostart_csrf_token:'test'})};
                if (endpoint.endsWith('/models')) return {ok:true,json:async()=>({
                    success:true,models:[{name:'cat',url},{name:'other',url:'/other'}]
                })};
                const route = new URL(endpoint,'http://neko.test');
                const model = type === 'mmd' ? route.searchParams.get('model') : decodeURIComponent(route.pathname.split('/').pop());
                if (init?.method === 'POST') {
                    assert.equal(init.headers['X-CSRF-Token'],'test');
                    const body = JSON.parse(init.body);
                    if (type === 'mmd') mappings.set(body.model,body.mapping);
                    else mappings.set(model,Object.keys(body).length ? body : {happy:['happy'],sad:['sad']});
                    return {ok:true,json:async()=>({success:true})};
                }
                const mapping = mappings.get(model) ?? {happy:['happy']};
                if (readBarrier) await readBarrier;
                return {ok:true,json:async()=>type === 'mmd' ? {success:true,mapping} : {success:true,config:mapping}};
            };
            // Embedded POSTs belong to the host. Forward them to the current test transport.
            window.fetch = (...args) => w.fetch(...args);
            w.eval(read('js/local-mutation-fetch.js'));
            w.eval(read('js/'+type+'_emotion_manager.js'));
            await flush();
            assert.equal(w.document.getElementById('save-btn').disabled,saving);
            const check = name => w.document.querySelector('[data-emotion="happy"] input[value="'+name+'"]');
            return {w, check, save:()=>w[type.toUpperCase()+'EmotionManager'].saveEmotionMapping()};
        }
        return {window, open, flush};
    }

    test(type + ' reloads the submitted mapping after the host clears its draft', async t => {
        const {window, open} = inlineFixture(t);
        const first = await open('/a/cat');
        first.check('happy').click();
        first.check('sad').click();
        await first.save();
        assert.equal(window.hasWardrobeEditorDrafts(),false);
        await open('/b/cat');
        const back = await open('/a/cat');
        assert.equal(back.check('happy').checked,false);
        assert.equal(back.check('sad').checked,true);
    });

    for (const stage of ['loaded','reading','edited','reload-failed']) {
        test(type.toUpperCase() + ' shared mapping after switching to a different path: '+stage, async t => {
            const {window, open, flush} = inlineFixture(t);
            const first = await open('/a/cat');
            first.check('sad').click();
            const pending = Promise.withResolvers();
            const fetch = first.w.fetch;
            first.w.fetch = async (url,init) => {
                if (init?.method === 'POST') await pending.promise;
                return fetch(url,init);
            };
            const saving = first.save();
            await flush();
            const stale = Promise.withResolvers();
            const next = await open('/b/cat',true,stage === 'reading' ? stale.promise : null);
            assert.equal(next.check('sad').checked,false);
            assert.equal(next.w.document.getElementById('reset-btn').disabled,true);
            await next.save();
            if (stage === 'edited') next.check('happy').click();
            if (stage === 'reload-failed') next.w.fetch = async()=>({ok:false,status:500});
            pending.resolve();
            await saving;
            stale.resolve();
            await flush();
            const disabled = stage === 'reload-failed';
            assert.equal(next.w.document.getElementById('save-btn').disabled,disabled);
            assert.equal(next.w.document.getElementById('reset-btn').disabled,disabled);
            assert.equal(window.hasWardrobeEditorDrafts(),stage === 'edited');
            if (!disabled) {
                assert.equal(next.check('happy').checked,stage !== 'edited');
                assert.equal(next.check('sad').checked,stage !== 'edited');
            }
        });
    }

    if (type === 'mmd') for (const success of [true,false]) {
        test('MMD save survives iframe replacement, success='+success, async t => {
            const {window, open, flush} = inlineFixture(t);
            const first = await open('/a/cat');
            first.check('sad').click();
            const pending = Promise.withResolvers();
            let posts = 0;
            const fetch = first.w.fetch;
            first.w.fetch = async (url,init) => {
                if (init?.method === 'POST') {
                    posts++;
                    await pending.promise;
                    if (!success) throw new Error('offline');
                }
                return fetch(url,init);
            };
            const saving = first.save();
            await flush();
            assert.equal(posts,1);
            await open('/b/cat',true);
            const back = await open('/a/cat',true);
            assert.equal(back.w.document.getElementById('reset-btn').disabled,true);
            assert.equal(back.check('sad').checked,true);
            const next = back.w.fetch;
            back.w.fetch = (url,init) => {
                if (init?.method === 'POST') posts++;
                return next(url,init);
            };
            const reloads = [];
            window.mmdManager.currentModel.configName = 'cat';
            window.mmdManager.expression.loadMoodMap = name => reloads.push(name);
            if (success) back.check('happy').click();
            await back.save();
            assert.equal(posts,1);
            pending.resolve();
            await saving;
            await flush();
            assert.deepEqual(reloads,success ? ['cat'] : []);
            assert.equal(window.hasWardrobeEditorDrafts(),true);
            assert.equal(back.w.document.getElementById('save-btn').disabled,false);
            assert.equal(back.w.document.getElementById('reset-btn').disabled,false);
            await back.save();
            assert.equal(posts,2);
            assert.equal(window.hasWardrobeEditorDrafts(),false);
            await open('/b/cat');
            const restored = await open('/a/cat');
            assert.equal(restored.check('happy').checked,!success);
            assert.equal(restored.check('sad').checked,true);
        });
    }

    if (type === 'mmd') test('MMD blocks overlapping saves until the original model finishes', async t => {
        const {window, open, flush} = inlineFixture(t);
        const {w, check, save} = await open('/a/cat');
        const saveBtn = w.document.getElementById('save-btn');
        const resetBtn = w.document.getElementById('reset-btn');
        const select = async name => {
            w.document.querySelector('.singleselect-item[data-value="'+name+'"]').click();
            await flush();
        };
        const pending = Promise.withResolvers();
        const fetch = w.fetch;
        let posts = 0;
        w.fetch = async (url,init) => {
            if (init?.method === 'POST' && ++posts === 1) await pending.promise;
            return fetch(url,init);
        };
        check('sad').click();
        const first = save();
        check('happy').click();
        const duplicate = save();
        await flush();
        assert.equal(posts,1);
        assert.equal(saveBtn.disabled,true);
        assert.equal(resetBtn.disabled,true);
        await select('other');
        assert.equal(saveBtn.disabled,false);
        await select('cat');
        assert.equal(saveBtn.disabled,true);
        assert.equal(resetBtn.disabled,true);
        await save();
        assert.equal(posts,1);
        pending.resolve();
        await Promise.all([first,duplicate]);
        assert.equal(saveBtn.disabled,false);
        assert.equal(resetBtn.disabled,false);
        assert.equal(window.hasWardrobeEditorDrafts(),true);
        assert.equal(check('happy').checked,false);
        await save();
        assert.equal(posts,2);
        assert.equal(window.hasWardrobeEditorDrafts(),false);
        await select('other');
        assert.equal(check('sad').checked,false);
        await select('cat');
        assert.equal(check('happy').checked,false);
        assert.equal(check('sad').checked,true);
    });

    test(type + ' inline emotions survive frame replacement and only a matching save clears the draft', async t => {
        const {window, open} = inlineFixture(t);
        const first = await open('/a/cat');
        first.check('happy').click();
        first.check('sad').closest('.multiselect-item').click();
        assert.equal(window.hasWardrobeEditorDrafts(),true);
        const other = await open('/b/cat');
        assert.equal(other.check('sad').checked,false);
        assert.equal(other.check('happy').checked,true);
        const back = await open('/a/cat');
        assert.equal(back.check('happy').checked,false);
        assert.equal(back.check('sad').checked,true);
        back.w.fetch = async()=>({ok:true,json:async()=>({success:false})});
        await back.save();
        assert.equal(window.hasWardrobeEditorDrafts(),true);
        back.w.fetch = async()=>({ok:true,json:async()=>({success:true})});
        const saving = back.save();
        back.check('sad').click();
        await saving;
        assert.equal(window.hasWardrobeEditorDrafts(),true);
        await open('/b/cat');
        const empty = await open('/a/cat');
        assert.equal(empty.check('happy').checked,false);
        assert.equal(empty.check('sad').checked,false);
        if (type === 'vrm') {
            const transport = empty.w.fetch;
            const bodies = [];
            empty.w.fetch = async (_url, init) => {
                bodies.push(JSON.parse(init.body));
                return {ok:false,status:500,text:async()=>'storage failure'};
            };
            await empty.save();
            assert.deepEqual(bodies,[{}]);
            assert.equal(window.hasWardrobeEditorDrafts(),true);
            assert.equal(empty.check('happy').checked,false);
            empty.w.fetch = transport;
        }
        await empty.save();
        assert.equal(window.hasWardrobeEditorDrafts(),false);
        if (type === 'vrm') {
            assert.equal(empty.check('happy').checked,true);
            assert.match(empty.w.document.getElementById('status-message').textContent,/已重置为默认配置/);
        }
        empty.w.document.getElementById('reset-btn').click();
        assert.equal(window.hasWardrobeEditorDrafts(),true);
    });

    if (type === 'vrm') test('VRM empty save keeps edits made while the reset was in flight',async t=>{
        const {window, open} = inlineFixture(t);
        const frame = await open('/a/cat');
        frame.check('happy').click();
        const saving = frame.save();
        frame.check('sad').click();
        await saving;
        assert.equal(frame.check('happy').checked,false);
        assert.equal(frame.check('sad').checked,true);
        assert.equal(window.hasWardrobeEditorDrafts(),true);
    });

    for (const retryFails of type === 'mmd' ? [false,true] : [false])
    test(type + ' returning during a save ignores a mapping read from before the commit, retry fails=' + retryFails,async t=>{
        const {window, open, flush} = inlineFixture(t);
        const {w, check, save} = await open('/a/cat');
        check('happy').click();
        check('sad').click();
        const post = Promise.withResolvers();
        const staleRead = Promise.withResolvers();
        const fetch = w.fetch;
        const reads = [];
        let committed = false;
        w.fetch = (url, init) => {
            if (init?.method === 'POST') return post.promise;
            if (!url.includes('emotion_mapping') || !url.endsWith('cat')) return fetch(url,init);
            reads.push(committed);
            if (!committed) return staleRead.promise;
            if (retryFails) return {ok:true,json:async()=>({success:false})};
            const saved = {happy:['sad']};
            return {ok:true,json:async()=>({success:true,config:saved,mapping:saved})};
        };
        const select = async name => {
            w.document.querySelector('.singleselect-item[data-value="'+name+'"]').click();
            await flush();
        };
        const saving = save();
        await select('other');
        assert.equal(check('happy').checked,true);
        await select('cat');
        assert.equal(window.hasWardrobeEditorDrafts(),true);
        committed = true;
        post.resolve({ok:true,json:async()=>({success:true})});
        await saving;
        assert.equal(window.hasWardrobeEditorDrafts(),false);
        const old = {happy:['happy']};
        staleRead.resolve({ok:true,json:async()=>({success:true,config:old,mapping:old})});
        await flush();
        assert.deepEqual(reads,[false,true]);
        if (retryFails) {
            assert.equal(w.document.getElementById('save-btn').disabled,true);
            assert.equal(w.document.getElementById('reset-btn').disabled,true);
            assert.equal(w.document.getElementById('emotion-config').inert,true);
            assert.equal(w.document.getElementById('status-message').classList.contains('status-error'),true);
            assert.equal(w.document.querySelectorAll('.emotion-morph-select input:checked').length,0);
            assert.equal(window.hasWardrobeEditorDrafts(),false);
            return;
        }
        assert.equal(w.document.getElementById('save-btn').disabled,false);
        assert.equal(check('happy').checked,false);
        assert.equal(check('sad').checked,true);
        assert.equal(window.hasWardrobeEditorDrafts(),false);
    });

    if (type === 'vrm') test('a timed-out host save retains the draft and permits retry', async t => {
        const {window, open, flush} = inlineFixture(t);
        const {w, check, save} = await open('/a/cat');
        check('sad').click();
        const timeout = new window.AbortController();
        window.AbortSignal.timeout = ms => {
            assert.equal(ms,120000);
            return timeout.signal;
        };
        const fetch = w.fetch;
        let signal;
        w.fetch = (url,init) => {
            if (init?.method !== 'POST') return fetch(url,init);
            signal = init.signal;
            return new Promise((_,reject) => signal.addEventListener('abort',()=>reject(signal.reason)));
        };
        const saving = save();
        await flush();
        assert.equal(signal,timeout.signal);
        timeout.abort(new window.DOMException('timeout','TimeoutError'));
        await saving;
        assert.equal(window.hasWardrobeEditorDrafts(),true);
        assert.equal(w.document.getElementById('save-btn').disabled,false);
        w.fetch = fetch;
        window.AbortSignal.timeout = () => new window.AbortController().signal;
        await save();
        assert.equal(window.hasWardrobeEditorDrafts(),false);
    });

    if (type === 'vrm') for (const success of [false, true]) {
        test('VRM save survives pagehide and clears only confirmed drafts, success='+success, async t => {
            const {window, open, flush} = inlineFixture(t);
            const first = await open('/a/cat');
            first.check('sad').click();
            const pending = Promise.withResolvers();
            let signal;
            const fetch = first.w.fetch;
            first.w.fetch = async (url,init) => {
                if (init?.method === 'POST') {
                    signal = init.signal;
                    await pending.promise;
                    if (!success) throw new Error('offline');
                }
                return fetch(url,init);
            };
            const saving = first.save();
            await flush();
            first.w.dispatchEvent(new first.w.Event('pagehide'));
            const next = await open('/b/cat',true);
            assert.equal(signal.aborted,false);
            pending.resolve();
            await saving;
            await flush();
            assert.equal(next.w.document.getElementById('save-btn').disabled,false);
            assert.equal(next.check('sad').checked,success);
            assert.equal(window.hasWardrobeEditorDrafts(),!success);
            const back = await open('/a/cat');
            assert.equal(back.check('sad').checked,true);
        });
    }

    for (const stage of ['response','body','failed','http','network']) {
        test(type.toUpperCase() + ' save after model switch only clears the confirmed draft: '+stage, async t => {
            const {window, open, flush} = inlineFixture(t);
            const {w, check, save} = await open('/a/cat');
            check('sad').click();
            const pending = Promise.withResolvers();
            const fetch = w.fetch;
            w.fetch = (url,init) => {
                if (init?.method !== 'POST') return fetch(url,init);
                return stage === 'body' ? {ok:true,json:()=>pending.promise} : pending.promise;
            };
            const saving = save();
            await flush();
            const select = async name => {
                w.document.querySelector('.singleselect-item[data-value="'+name+'"]').click();
                await flush();
            };
            await select('other');
            check('sad').click();
            const status = w.document.getElementById('status-message');
            const before = status.textContent;
            const failed = ['failed','http','network'].includes(stage);
            if (stage === 'network') pending.reject(new Error('offline'));
            else if (stage === 'http') pending.resolve({ok:false,status:500,text:async()=>''});
            else pending.resolve(stage === 'body' ? {success:true} : {ok:true,json:async()=>({success:!failed})});
            await saving;
            assert.equal(status.textContent,before);
            assert.equal(window.hasWardrobeEditorDrafts(),true);
            await select('cat');
            assert.equal(check('sad').checked,failed);
            await select('other');
            assert.equal(check('sad').checked,true);
            w.fetch = fetch;
            await save();
            assert.equal(window.hasWardrobeEditorDrafts(),failed);
        });
    }
}
