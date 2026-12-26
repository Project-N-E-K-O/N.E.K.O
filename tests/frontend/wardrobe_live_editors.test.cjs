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
        '<button class="le-zoom"></button><button class="le-reset"></button></section><button class="le-save"></button>');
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
    const RequestHelper = {async fetchJson(url,opts) {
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
        if (opts.body) state.mapping = JSON.parse(opts.body);
        return {success:true,config:structuredClone(state.mapping)};
    }};
    vm.runInNewContext(helpers + read('js/model_manager/live-editors.js'), {
        Live2DManager, window, document:window.document, structuredClone, RequestHelper, sendMessageToMainPage(){}
    });
    const editor = window.createLiveEditors(panel, k=>k, ()=>{});
    const set = (key,value) => {
        const field = panel.querySelector('.le-value[aria-label="'+key+'"]');
        field.value = value;
        field.onchange();
    };
    return {window,panel,state,manager,editor,set,save:panel.querySelector('.le-save')};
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
