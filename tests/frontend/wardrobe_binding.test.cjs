const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

const bridge = fs.readFileSync(path.join(__dirname, '../../static/js/model_manager/page-bridge.js'), 'utf8');
const snapshotsEqual = vm.runInNewContext(bridge.slice(bridge.indexOf('function snapshotsEqual('),
    bridge.indexOf('function modelSelectionChanged(')) + 'snapshotsEqual');
const source = fs.readFileSync(path.join(__dirname, '../../static/js/model_manager/page-controller.js'), 'utf8');
function section(start, end) {
    const from = source.indexOf(start);
    const to = source.indexOf(end, from);
    assert.ok(from >= 0 && to > from);
    return source.slice(from, to);
}

test('Live2D preview fits the visible window without moving the desktop model', t => {
    const {window} = new (require('jsdom').JSDOM)(
        '<div><canvas id="live2d-canvas" style="width:1920px;height:1080px"></canvas></div>' +
        '<aside class="mode-live2d"><button class="holo-center"></button></aside>');
    t.after(()=>window.close());
    const {document} = window;
    const panel = document.querySelector('aside');
    panel.getBoundingClientRect = () => ({right: window.innerWidth <= 700 ? 282 : 266});
    const canvas = document.querySelector('canvas');
    const model = {x:1744,y:700,width:500,height:600,anchor:{x:.65,y:.75},scale:{x:.1,y:.1}};
    const original = structuredClone(model);
    const stage = {
        position:{set(x,y=x){this.x=x;this.y=y;}},
        scale:{set(x){this.x=x;}}
    };
    const renderer = {screen:{width:1920,height:1080},nekoDesktopPreview:true};
    window.live2dManager = {pixi_app:{stage,renderer,view:canvas},getCurrentModel:()=>model};
    const wide = {get matches(){return window.innerWidth>=850 && window.innerHeight>=520;}};
    const src = fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
    vm.runInNewContext(src.slice(src.indexOf('// Frame the preview'),src.indexOf('function translateFace(')),{
        window,document,panel,matchMedia:()=>wide,is3D:()=>false,isPNG:()=>false,
        ResizeObserver:class {observe(){}},clearTimeout(){},setTimeout(fn){fn();}
    });
    function checkFrame() {
        const zoom = stage.scale.x;
        const left = stage.position.x + (model.x-model.anchor.x*model.width)*zoom;
        const top = stage.position.y + (model.y-model.anchor.y*model.height)*zoom;
        const width = window.innerWidth;
        assert.ok(top>=0 && top+model.height*zoom<=window.innerHeight,'full height at '+width);
        const sidebarEdge = wide.matches ? 0 : panel.getBoundingClientRect().right;
        assert.ok(left>=sidebarEdge && left+model.width*zoom<=(wide.matches?width*.64:width),
            'clear of the sidebar at '+width);
        assert.deepEqual(model,original);
        assert.equal(canvas.style.width,'1920px');
        assert.equal(canvas.style.height,'1080px');
    }
    for (const [width,height] of [[1200,760],[1000,700],[800,700],[600,700],[1200,760]]) {
        window.innerWidth=width;
        window.innerHeight=height;
        window.dispatchEvent(new window.Event(width===1200?'wardrobe:model-ready':'resize'));
        checkFrame();
        stage.position.set(0);
        panel.querySelector('.holo-center').click();
        checkFrame();
    }
    renderer.nekoDesktopPreview=false;
    window.innerWidth=720;
    window.dispatchEvent(new window.Event('resize'));
    assert.deepEqual([stage.scale.x,stage.position.x,stage.position.y],[1,0,0]);
});

test('cancel leaves the URL and pending reload intact, confirmation notifies A before loading B', async () => {
    const events = [];
    const window = { _modelManagerCharacterName: 'A', _modelManagerHasSaved: true, hasUnsavedChanges: true };
    const ctx = {
        window, URL, savingInProgress: false, characterLoading: false, characterRevision: 0, linkedTarget: null, linkedUid: null, linkedSaveReceipt: null,
        t: key => key, showConfirm: async () => false,
        location: { href: 'https://example.test/model_manager?lanlan_name=A' },
        history: { replaceState: (_, title, url) => events.push(url.search) },
        document: { getElementById: () => null },
        sendMessageToMainPage: (event, data) => events.push([event, data.lanlan_name]),
        rememberModelManagerCharacterNameFallback: () => {},
        captureSettingsSnapshot: () => ({}),
        loadCurrentCharacterModel: async () => { events.push(window._modelManagerCharacterName); return true; },
    };
    vm.runInNewContext(section('window.confirmWardrobeDiscard =', 'async function loadCurrentCharacterModel'), ctx);
    window._modelManagerModelChangedSinceSave = true;
    assert.equal(await window.previewWardrobeCharacter('B'), false);
    assert.equal(window._modelManagerModelChangedSinceSave,true);
    assert.deepEqual(events, []);
    assert.equal(window._modelManagerCharacterName, 'A');
    ctx.showConfirm = async () => true;
    await window.previewWardrobeCharacter('B');
    assert.equal(window._modelManagerModelChangedSinceSave,false);
    assert.deepEqual(events, [['reload_model', 'A'], '?lanlan_name=B', 'B']);
});

test('retained VRM does not displace active MMD', () => {
    const lookup = (_, key) => key;
    const ctx = { window: new EventTarget(), vrmModelSelect: { options: [] },
        ModelPathHelper: { findMmdOption: lookup, findVrmOption: lookup } };
    vm.runInNewContext(section('window.wardrobeSavedOptions =', 'window.wardrobeSaving ='), ctx);
    const avatar = { vrm: 'old.vrm', mmd: { model_path: 'active.pmx' }, live3d_sub_type: 'mmd' };
    const options = ctx.window.wardrobeSavedOptions({ _reserved: { avatar } }, 'live3d');
    assert.deepEqual(Array.from(options), ['active.pmx', 'old.vrm']);
});

for (const subType of ['vrm', 'mmd']) {
    test('linked ' + subType + ' reload requires the actual committed model', async () => {
        const file = subType === 'vrm' ? 'skin.vrm' : 'skin.pmx';
        const path = '/user_' + subType + '/target/' + file;
        const other = '/user_' + subType + '/other/' + file;
        const expected = { characterName: 'B', modelType:'live3d', subType, path, value: path };
        const option = value => ({ value, getAttribute: key => key === 'data-sub-type' ? subType : value });
        const select = { options: [option(other)], selectedIndex: 0,
            get value() { return this.options[this.selectedIndex]?.value || ''; } };
        const avatar = { live3d_sub_type: subType, [subType]: { model_path: path } };
        let runtime = other;
        const vrmManager = { currentModel: { url: path } };
        const events = [];
        const ctx = {
            window: {}, linkedTarget:'B', linkedUid:'uid-b', userModelSelectionGeneration:0,
            currentModelType:'live3d', currentLive3dSubType:subType, vrmModelSelect:select, vrmManager,
            getCharacterName:async () => 'B', rememberDormantLive2DModelFromCharacterConfig(){},
            RequestHelper:{fetchJson:async () => ({'猫娘':{B:{model_type:'live3d',
                _reserved:{character_uid:'uid-b', avatar}}}})},
            switchModelDisplay:async () => true, updateVRMModelSelectButtonText(){},
            selectDefaultLive3DModel(){ events.push('fallback'); return true; },
            dispatchModelManagerChange:async el => {
                events.push(el.value);
                ctx.currentModelInfo = {type:subType, path:runtime};
                return true;
            },
            InitializationTouchSet(){ events.push('ready'); },
        };
        vm.runInNewContext(section('async function loadCurrentCharacterModel(', '// 所有事件监听器已注册'),ctx);
        assert.equal(await ctx.loadCurrentCharacterModel(expected),false);
        assert.equal(select.value,'');
        select.options.push(option(path));
        avatar[subType].model_path = other;
        assert.equal(await ctx.loadCurrentCharacterModel(expected),false);
        assert.deepEqual(events,[]);
        avatar[subType].model_path = path;
        assert.equal(await ctx.loadCurrentCharacterModel(expected),false);
        runtime = path;
        if (subType === 'vrm') {
            // Requested metadata is still correct when VRMCore silently tries a builtin.
            vrmManager.currentModel.url = '/static/vrm/' + file;
            assert.equal(await ctx.loadCurrentCharacterModel(expected),false);
            assert.deepEqual(events.splice(-1),[path]);
            vrmManager.currentModel.url = path;
        }
        assert.equal(await ctx.loadCurrentCharacterModel(expected),true);
        assert.deepEqual(events,[path,path,'ready']);
    });
}

test('linked Live2D waits for the saved idle motion and rejects incomplete or stale playback', async()=>{
    const motion='wait.motion3.json';
    const config={_reserved:{avatar:{live2d:{idle_animation:motion}}}};
    const select={value:'_no_motion_',dataset:{}};
    let finish, current=true, started=0;
    const motionManager={motionGroups:{PreviewAll:[{}]},stopAllMotions(){},async loadMotion(){}};
    const model={internalModel:{motionManager},motion(){started++;return new Promise(resolve=>{finish=resolve;});}};
    const ctx={document:{getElementById:()=>select},window:{live2dManager:{getCurrentModel:()=>model}},
        currentModelFiles:{motion_files:[motion]},live2dModel:model,isCurrentSelection:()=>current,
        showStatus(){},setControlsDisabled(){},updateMotionPlayButtonIcon(){},t:key=>key,modelName:'model',
        console:{log(){},warn(){},error(){}},getCharacterName:async()=>'B',
        RequestHelper:{fetchJson:async()=>{throw Error('unavailable');}}};
    vm.runInNewContext(section('async function restoreLive2DIdleAnimation(', '// VRM 鼠标跟踪'),ctx);
    assert.equal(await ctx.restoreLive2DIdleAnimation(),false);
    const tail=section('// 启用其他控件', '        } catch (error) {');
    const reload=idleConfig=>{
        ctx.options={idleConfig,waitForIdle:true};
        return vm.runInNewContext('(async()=>{'+tail+'})()',ctx);
    };
    for (const saved of ['',null]) {
        assert.equal(await reload({live2d_idle_animation:saved}),true);
        assert.equal(started,0);
    }
    ctx.currentModelFiles.motion_files=[];
    assert.equal(await reload({}),true);
    assert.equal(await reload(config),true,'a model without motions can still finish linking');
    ctx.currentModelFiles.motion_files=[motion];
    motionManager.loadMotion=async()=>{throw Error('motion unavailable');};
    assert.equal(await reload(config),false);
    assert.equal(await reload({}),true,'a sole inferred default is not a saved action');
    motionManager.loadMotion=async()=>{};
    for (const outcome of ['failed','switched','ok']) {
        current=true;
        let done=false;
        const pending=reload(config).then(result=>{done=true;return result;});
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(done,false);
        assert.equal(select.value,motion);
        current=outcome!=='switched';
        finish(outcome!=='failed');
        assert.equal(await pending,outcome==='ok');
    }
});

test('incompatible idle ends link mode without clearing the old action on an unrelated save',async()=>{
    const select={value:'_no_motion_',dataset:{},addEventListener(_,fn){this.change=fn;}};
    const model={internalModel:{motionManager:{stopAllMotions(){}}}};
    const window={live2dManager:{getCurrentModel:()=>model}};
    const receipt={uid:'uid-b',name:'B',type:'live2d',transferComplete:true};
    const ctx={window,live2dModel:model,motionSelect:select,playMotionBtn:{},currentModelFiles:{motion_files:['new.motion3.json']},
        document:{getElementById:id=>id==='motion-select'?select:null},console:{log(){},warn(){},error(){}},
        updateMotionPlayButtonIcon(){},updateMotionSelectButtonText(){},isCurrentSelection:()=>true,
        showStatus(){},t:key=>key,modelName:'model',options:{waitForIdle:true,idleConfig:{_reserved:{character_uid:'uid-b'},live2d_idle_animation:'old.motion3.json'}},
        setControlsDisabled(value){select.disabled=value;},linkedTarget:'B',linkedUid:'uid-b',linkedSaveReceipt:receipt,
        retry:receipt,restoreOnly:true,bindingOnly:true,modelFullySaved:true,modelSavedAtLeastPartially:true,
        saveContextStillCurrent:true,isCurrentPreview:()=>true,modelSaveResult:{details:{}},saveContext:{},
        shouldOfferCardFace:false,showModelManagerToast(){}};
    vm.runInNewContext(section('async function restoreLive2DIdleAnimation(', '// VRM 鼠标跟踪')
        + bridge.slice(bridge.indexOf('function _getSelectedIdleAnimationsGlobal('),bridge.indexOf('function modelSelectionChanged('))
        + section("motionSelect.addEventListener('change', async", '// 当表情选择器值改变时'),ctx);
    ctx.loadCurrentCharacterModel=()=>vm.runInNewContext('(async()=>{'+section('// 启用其他控件','        } catch (error) {')+'})()',ctx);
    await vm.runInNewContext('(async()=>{'+section('function rememberLinkedResult()', 'if (modelFullySaved && saveContextStillCurrent)')+'})()',ctx);
    assert.equal(ctx.linkedTarget,null);
    assert.equal(ctx.linkedSaveReceipt,null);
    assert.equal(select.disabled,false);
    assert.equal(select.value,'_no_motion_');
    const payload=()=>{
        ctx.modelData={};
        vm.runInNewContext(section("console.log('[Live2D Save] motionSelect element:", "console.log('[Live2D Save] Final modelData:"),ctx);
        return ctx.modelData;
    };
    assert.deepEqual(payload(),{expected_character_uid:'uid-b'});
    assert.deepEqual(payload(),{expected_character_uid:'uid-b'});
    await select.change({target:select});
    assert.deepEqual(payload(),{expected_character_uid:'uid-b',live2d_idle_animation:''});
    assert.equal(window.hasUnsavedChanges,true);
    assert.equal(ctx.snapshotsEqual(window._savedModelSnapshot,ctx.captureSettingsSnapshot()),false);
    await ctx.loadCurrentCharacterModel();
    select.value='new.motion3.json';
    await select.change({target:select});
    assert.deepEqual(payload(),{expected_character_uid:'uid-b',live2d_idle_animation:'new.motion3.json'});
    ctx.options.idleConfig={live2d_idle_animation:'old.motion3.json'};
    await ctx.loadCurrentCharacterModel();
    assert.deepEqual(payload(),{expected_character_uid:null});
    ctx.options.idleConfig={live2d_idle_animation:''};
    await ctx.loadCurrentCharacterModel();
    assert.deepEqual(payload(),{live2d_idle_animation:''});

    // Switch from A's unavailable idle to B and make a choice while B is loading.
    ctx.options.idleConfig={_reserved:{character_uid:'uid-a'},live2d_idle_animation:'old.motion3.json'};
    await ctx.loadCurrentCharacterModel();
    assert.deepEqual(payload(),{expected_character_uid:'uid-a'});
    ctx.currentModelFiles.motion_files=[];
    ctx.characterRevision=1;
    select.options=[];
    select.appendChild=option=>select.options.push(option);
    ctx.document.createElement=()=>({dataset:{}});
    ctx.motionManager=null;
    vm.runInNewContext(section('function updateSelectWithOptions(', '// 情绪映射加载'),ctx);
    const rebuild=section('// 添加模型交互监听器，跟踪位置和缩放变化','// 更新动作选择器按钮和下拉菜单');
    vm.runInNewContext(rebuild,ctx);
    await ctx.loadCurrentCharacterModel();
    assert.equal(select.options[0].value,'_no_motion_');
    assert.equal(select.options[0].dataset.placeholder,undefined);
    assert.equal(select.value,'_no_motion_');
    assert.deepEqual(payload(),{expected_character_uid:'uid-a'});
    await select.change({target:select});
    assert.deepEqual(payload(),{expected_character_uid:'uid-a',live2d_idle_animation:''});
    ctx.currentModelFiles.motion_files=['new.motion3.json'];
    await ctx.loadCurrentCharacterModel();
    ctx.options={};
    let resolveB;
    ctx.getCharacterName=async()=>'B';
    ctx.RequestHelper={fetchJson:()=>new Promise(resolve=>{resolveB=resolve;})};
    vm.runInNewContext(rebuild,ctx);
    assert.deepEqual(payload(),{expected_character_uid:'uid-a'},'same card keeps the UID guard while switching skins');
    ctx.characterRevision++;
    vm.runInNewContext(rebuild,ctx);
    await ctx.loadCurrentCharacterModel();
    await new Promise(resolve=>setImmediate(resolve));
    assert.deepEqual(payload(),{},'pending settings must not send A’s UID or clear B’s idle');
    select.value='new.motion3.json';
    await select.change({target:select});
    resolveB({'猫娘':{B:{_reserved:{character_uid:'uid-b'},live2d_idle_animation:''}}});
    await new Promise(resolve=>setImmediate(resolve));
    assert.deepEqual(payload(),{live2d_idle_animation:'new.motion3.json'});
    select.value='_no_motion_';
    await select.change({target:select});
    assert.deepEqual(payload(),{live2d_idle_animation:''});

    let attempts=0;
    ctx.RequestHelper.fetchJson=async()=>{attempts++;throw Error('offline');};
    assert.equal(await ctx.restoreLive2DIdleAnimation(),false);
    assert.equal(attempts,2);
});

test('portrait selection forwards the rendered UID even after the roster changes', async () => {
    const code = fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
    const calls = [];
    let refreshed=0;
    const ctx = {target:'A', roster:{B:{_reserved:{character_uid:'original'}},C:{}}, refreshOtherCards(){refreshed++;},
        window:{previewWardrobeCharacter:async (...args)=>{calls.push(args);return false;}},
        panel:{},switching:false,touchHost:null,Image:class {},
        document:{createElement:()=>({setAttribute(){},append(){}})}};
    vm.runInNewContext(code.slice(code.indexOf('const cardUid ='),code.indexOf('const groupKey ='))
        + code.slice(code.indexOf('async function selectCharacter('),code.indexOf('function currentChoice('))
        + code.slice(code.indexOf('function portrait('),code.indexOf('let portraitGeneration')),ctx);
    for (const name of ['B','C']) {
        const button = ctx.portrait(name,'A');
        ctx.roster[name] = {character_uid:'replacement'};
        button.onclick();
        await new Promise(resolve=>setImmediate(resolve));
    }
    assert.deepEqual(calls,[['B',false,'original'],['C',false,null]]);
    assert.equal(refreshed,2);
});

test('linked Live2D requires the submitted entry even when a fallback loads successfully', async () => {
    const path = '/user_mods/c/c.model3.json';
    const other = '/static/live2d/c/c.model3.json';
    const expected = {characterName:'B', modelType:'live2d', path};
    const result = {success:true, catgirl_name:'B', character_uid:'uid-b', model_type:'live2d', model_name:'c', model_info:null};
    const config = {model_type:'live2d',_reserved:{character_uid:'uid-b'}};
    const window = { live2dManager: {} };
    const events = [];
    let actual = other;
    const ctx = {
        window, URLSearchParams, linkedTarget:'B', linkedUid:'uid-b', userModelSelectionGeneration:0,
        currentModelType:'live2d', modelSelect:{}, getCharacterName:async () => 'B',
        RequestHelper:{fetchJson:async (url,options) => {
            if (result.model_info?.path === path) assert.equal(options?.cache,'no-store');
            return url === '/api/characters' ? {'猫娘':{B:config}} : result;
        }},
        showStatus(){}, t:k=>k, rememberDormantLive2DModelFromCharacterConfig(){},
        switchModelDisplay:async () => true, getLive2DModelSelection:()=>({}),
        ensureLive2DOptionForModel:()=>null, live2DStoredPath:p=>p, rememberLive2DSelection(){},
        loadModel:async (name,info,id,options) => {
            assert.equal(options.idleConfig,config);
            assert.equal(options.waitForIdle,!info.is_fallback);
            events.push('load');
            window.live2dManager._lastLoadedModelPath = actual;
            return true;
        },
        InitializationTouchSet(){ events.push('ready'); },
    };
    vm.runInNewContext(section('function matchesLive2DBinding(', '// 所有事件监听器已注册'),ctx);
    assert.equal(await ctx.loadCurrentCharacterModel(expected),false);
    // The roster still has B, but the second response can already belong
    // to a different character using the same name and exact Live2D entry.
    result.model_info = {path};
    actual = path;
    for (result.character_uid of ['new-b', undefined]) {
        assert.equal(await ctx.loadCurrentCharacterModel(expected,'uid-b'),false);
        assert.equal(await ctx.loadCurrentCharacterModel(),false);
    }
    // Restore-only retries must keep the link guard until this exact UID loads.
    result.character_uid = 'new-b';
    const notices = [];
    const receipt = {uid:'uid-b', name:'B', type:'live2d', transferComplete:true, groupSaved:true};
    Object.assign(ctx, {
        retry:receipt, linkedSaveReceipt:receipt, bindingOnly:true, restoreOnly:true,
        modelSavedAtLeastPartially:true, modelFullySaved:true, saveContextStillCurrent:true,
        saveContext:{characterName:'B',modelType:'live2d'}, isCurrentPreview:()=>true,
        modelSaveResult:{details:{expectedBinding:expected}}, shouldOfferCardFace:false,
        showModelManagerToast:key=>notices.push(key)
    });
    const restore = section('function rememberLinkedResult()', 'if (modelFullySaved && saveContextStillCurrent)');
    await vm.runInNewContext('(async()=>{'+restore+'})()',ctx);
    assert.deepEqual(notices,['wardrobe.groupSavedPreviewFailed']);
    assert.equal(ctx.linkedSaveReceipt,receipt);
    assert.equal(ctx.linkedUid,'uid-b');
    assert.equal(ctx.linkedTarget,'B');

    result.character_uid = 'uid-b';
    result.model_type = 'live3d';
    assert.equal(await ctx.loadCurrentCharacterModel(expected,'uid-b'),false);
    assert.deepEqual(events,[]);
    result.model_type = 'live2d';
    actual = other;
    result.model_info = {path, is_fallback:true};
    assert.equal(await ctx.loadCurrentCharacterModel(expected),false);
    result.model_info = {path:other};
    assert.equal(await ctx.loadCurrentCharacterModel(expected),false);
    assert.deepEqual(events,[]);
    result.model_info = {path};
    assert.equal(await ctx.loadCurrentCharacterModel(expected),false);
    actual = path;
    assert.equal(await ctx.loadCurrentCharacterModel(expected),true);
    result.model_info = {path:other, is_fallback:true};
    actual = other;
    assert.equal(await ctx.loadCurrentCharacterModel(),true);
    assert.deepEqual(events,['load','load','ready','load','ready']);
    // A portrait captured before B was recreated has a real null precondition.
    assert.equal(await ctx.loadCurrentCharacterModel(null,null),false);
    assert.deepEqual(events,['load','load','ready','load','ready']);
    // Legacy cards require an explicit null in the resolver response and
    // a roster entry which also has no UID. Never lose a known UID.
    delete config._reserved.character_uid;
    actual = path;
    result.model_info = {path};
    assert.equal(await ctx.loadCurrentCharacterModel(expected,'uid-b'),false);
    ctx.linkedUid = null;
    assert.equal(await ctx.loadCurrentCharacterModel(expected,null),false);
    result.character_uid = null;
    assert.equal(await ctx.loadCurrentCharacterModel(expected,null),true);
});

test('PNGTuber reload and the next save use the card’s effective placement, not the catalog’s', async()=>{
    const core=fs.readFileSync(path.join(__dirname,'../../static/pngtuber-core.js'),'utf8');
    const normalize=vm.runInNewContext(core.slice(core.indexOf('const DEFAULT_PLACEHOLDER'),core.indexOf('class PNGTuberManager'))+'normalizeConfig');
    const catalog={idle_image:'/user_pngtuber/cat/idle.png',talking_image:'/user_pngtuber/cat/talk.png',
        scale:2,mobile_scale:1,offset_y:80,mobile_offset_x:11,mobile_offset_y:12,position_anchor:'center',mirror:true};
    const option={dataset:{modelType:'pngtuber'},getAttribute:key=>key==='data-pngtuber'?JSON.stringify(catalog):''};
    let preview;
    const ctx={rememberSelectedPNGTuberModel(){},previewPNGTuberConfig:async config=>{preview=config;return true;}};
    vm.runInNewContext(section('async function loadSelectedPNGTuberOption(', 'function reportWardrobePreview(')
        +section('function mergePNGTuberConfigForSave(', 'function stageModelManagerPNGTuberPlacement('),ctx);
    for (const characterConfig of [{scale:0.6,offset_x:17},{scale:0.6,mobile_scale:0.8,mirror:true},undefined]) {
        await ctx.loadSelectedPNGTuberOption(option,{characterConfig});
        const runtime=normalize(preview);
        const saved=ctx.mergePNGTuberConfigForSave(catalog,preview,runtime);
        const expected=normalize(characterConfig || catalog);
        for (const key of ['scale','mobile_scale','offset_x','offset_y','mobile_offset_x','mobile_offset_y','position_anchor','mirror']) {
            assert.equal(saved[key],expected[key],key);
        }
        assert.equal(saved.talking_image,catalog.talking_image);
    }
});

test('linked PNGTuber verifies the submitted assets before reload and after runtime acceptance', async () => {
    const png = {idle_image:'/static/y/idle.png',talking_image:'/static/y/talk.png',scale:3,
        drag_image:'/static/y/drag.png',happy_image:'https://example.test/happy.png'};
    const metadata = '/static/y/metadata.json';
    const expected = {characterName:'B',modelType:'pngtuber',path:png.idle_image,pngtuber:png,metadata};
    const stored = {...png,layered_metadata:metadata,scale:2,mirror:true};
    const avatar = {pngtuber:stored};
    const other = {...png,talking_image:'/static/y/other.png'};
    const option = config => ({dataset:{modelType:'pngtuber'},value:config.talking_image,
        getAttribute:()=>JSON.stringify(config)});
    const select = {options:[option(other),option(png)],selectedIndex:0,
        get value(){return this.options[this.selectedIndex]?.value || '';},
        set value(val){this.selectedIndex=this.options.findIndex(o=>o.value===val);}};
    const events = [];
    const window = {pngtuberManager:{}};
    let runtime = other;
    const ctx = {window,modelSelect:select,currentModelType:'pngtuber',linkedTarget:'B',linkedUid:'uid-b',
        linkedSaveReceipt:null, setTimeout, clearTimeout, reportWardrobePreview(){},
        userModelSelectionGeneration:0,getCharacterName:async ()=>'B',
        RequestHelper:{fetchJson:async ()=>({'猫娘':{B:{model_type:'pngtuber',
            _reserved:{character_uid:'uid-b',avatar}}}})},
        rememberDormantLive2DModelFromCharacterConfig(){}, showStatus(){},t:k=>k,
        switchModelDisplay:async (_,__,opts)=>{events.push('switch');return opts.deferPNGTuberPreview;},
        updateLive2DModelSelectButtonText(){},
        loadSelectedPNGTuberOption:async (selected,{characterConfig})=>{
            events.push(selected);
            ctx.currentModelInfo={type:'pngtuber',pngtuber:characterConfig};
            window.pngtuberManager.config=runtime;
            return true;
        },
    };
    vm.runInNewContext(section('function pngtuberBindingKey(', '// 所有事件监听器已注册'),ctx);
    for(const changed of [null,other,{...stored,idle_image:'else.png'},
        {...stored,talking_image:'else.png'},{...stored,layered_metadata:'else.json'}]){
        avatar.pngtuber=changed;
        assert.equal(await ctx.loadCurrentCharacterModel(expected),false);
    }
    assert.deepEqual(events,[]);
    avatar.pngtuber=stored;
    assert.equal(await ctx.loadCurrentCharacterModel(expected),false);
    runtime={...stored,click_image:stored.talking_image};
    // The runtime can return true and retain the requested metadata after falling back to a flat image.
    const manager=window.pngtuberManager;
    manager.isLayeredActive=()=>false;
    const warnings=[];
    Object.assign(ctx,{restoreOnly:false,selectionGeneration:1,modelSavedAtLeastPartially:true,saveContextStillCurrent:true,bindingOnly:true,modelFullySaved:true,
        retry:null, currentReceipt:()=>ctx.linkedSaveReceipt,
        saveContext:{characterName:'B',modelType:'pngtuber'}, isCurrentPreview:()=>true, shouldOfferCardFace:false,
        modelSaveResult:{details:{expectedBinding:expected}}, captureSettingsSnapshot:()=>({}),
        showModelManagerToast:message=>warnings.push(message)});
    const save=section('function rememberLinkedResult()', 'if (modelFullySaved && saveContextStillCurrent)');
    await vm.runInNewContext('(async()=>{'+save+'})()',ctx);
    assert.equal(ctx.linkedUid,'uid-b');
    assert.equal(ctx.linkedTarget,'B');
    assert.equal(window._savedModelSnapshot,undefined);
    assert.deepEqual(warnings,['live2d.loadCurrentModelFailed']);
    manager.isLayeredActive=()=>true;
    assert.equal(await ctx.loadCurrentCharacterModel(expected),true);
    assert.deepEqual(events,['switch',select.options[1],'switch',select.options[1],'switch',select.options[1]]);
    assert.equal(ctx.currentModelInfo.pngtuber.scale,2);
    assert.equal(ctx.currentModelInfo.pngtuber.mirror,true);

    expected.metadata=stored.layered_metadata=runtime.layered_metadata='';
    manager.isLayeredActive=()=>false;
    manager.image=Object.assign(new EventTarget(), {
        src:png.idle_image, complete:true, naturalWidth:60,
        getAttribute(key){return this[key];}
    });
    const probes=[];
    let broken=png.idle_image, onDecode=()=>{};
    ctx.Image=class {
        naturalWidth=50;
        set src(url) {
            this.url=url;
            probes.push([url,this.crossOrigin]);
            queueMicrotask(()=>url===broken && url!==png.idle_image ? this.onerror() : this.onload());
        }
        async decode() {
            if (this.url===broken) throw new Error('invalid image');
            onDecode();
        }
    };
    for (broken of [png.idle_image,png.talking_image,png.drag_image,png.happy_image]) {
        assert.equal(await ctx.loadCurrentCharacterModel(expected),false);
    }
    broken=null;
    probes.length=0;
    onDecode=()=>{manager.image.src=png.talking_image;};
    assert.equal(await ctx.loadCurrentCharacterModel(expected),true);
    assert.equal(manager.image.src,png.talking_image);
    assert.deepEqual(probes,[[png.idle_image,undefined],[png.talking_image,undefined],
        [png.drag_image,undefined],[png.happy_image,'anonymous']]);
    // Successful probes cannot repair a reused, broken preview by themselves.
    let retries=0, recover=false;
    onDecode=()=>{};
    manager.image=new EventTarget();
    const live=manager.image;
    live.complete=true;
    live.naturalWidth=0;
    live.getAttribute=()=>png.idle_image;
    Object.defineProperty(live,'src',{set(url){
        assert.equal(url,png.idle_image);
        retries++;
        live.complete=false;
        queueMicrotask(()=>{
            live.complete=true;
            live.naturalWidth=recover ? 60 : 0;
            live.dispatchEvent(new Event(recover ? 'load' : 'error'));
        });
    }});
    await vm.runInNewContext('(async()=>{'+save+'})()',ctx);
    assert.equal(retries,1);
    assert.equal(ctx.linkedUid,'uid-b');
    assert.equal(window._savedModelSnapshot,undefined);
    assert.deepEqual(warnings,Array(2).fill('live2d.loadCurrentModelFailed'));
    recover=true;
    assert.equal(await ctx.loadCurrentCharacterModel(expected),true);
    assert.equal(retries,2);
    assert.equal(live.naturalWidth,60);

    live.complete=false;
    live.naturalWidth=0;
    const pending=ctx.loadCurrentCharacterModel(expected);
    await new Promise(resolve=>setImmediate(resolve));
    live.getAttribute=()=>png.talking_image;
    live.dispatchEvent(new Event('error')); // stale idle event while speech is loading
    live.naturalWidth=60;
    live.complete=true;
    live.dispatchEvent(new Event('load'));
    assert.equal(await pending,true);
    assert.equal(retries,2);

    live.naturalWidth=0;
    live.getAttribute=()=>png.idle_image;
    onDecode=()=>{ctx.userModelSelectionGeneration++;};
    assert.equal(await ctx.loadCurrentCharacterModel(expected),false);
    assert.equal(retries,2);
    select.options.pop();
    assert.equal(await ctx.loadCurrentCharacterModel(expected),false);
    assert.equal(select.selectedIndex,-1);
});

test('cross-card binding writes identity only, preserving destination PNG placement', async () => {
    const code = section('// An unavailable catalog is not', 'let lightingResult = null;');
    for (const identity of [{ mmd: 'a.pmx' }, { vrm: 'b.vrm' }, { live2d: 'c' }, { pngtuber: { idle_image:'new.png' } }]) {
        const writes = [];
        const ctx = {
            window:{live2dManager:{_lastLoadedModelPath:'/user_mods/c/c.model3.json'}},
            document: {getElementById: () => null}, positionPath: '',
            savingModelType: identity.pngtuber ? 'pngtuber' : identity.live2d ? 'live2d' : 'live3d',
            captureSettingsSnapshot: () => ({ live3d: identity.mmd || identity.vrm }),
            linkedTarget: 'B', linkedUid: 'uid-b', characterName: 'B',
            effectiveLive3dSubType: identity.mmd ? 'mmd' : identity.vrm ? 'vrm' : '',
            modelData: { ...identity, mmd_animation: 'A', mmd_idle_animation: ['A'],
                idle_animation: ['A'], vrm_animation: 'A', live2d_idle_animation: 'A' },
            modelSelect: { selectedIndex: 0, options: [{getAttribute: () => '{"idle_image":"new.png","scale":3}'}] },
            RequestHelper: { fetchJson: async (url, options) => {
                if (!options) return { '猫娘': { B: { pngtuber: {scale: 2, offset_x: 17} } } };
                writes.push([url, JSON.parse(options.body)]);
                return { success: true, pngtuber_layered_metadata:'metadata.json' };
            } },
            createModelSaveResult: (status, message, details) => {
                assert.equal(details.characterName, 'B');
                assert.equal(details.expectedBinding?.path, identity.live2d ? '/user_mods/c/c.model3.json' : identity.mmd || identity.vrm || identity.pngtuber?.idle_image);
                if (identity.pngtuber) {
                    assert.equal(details.expectedBinding.pngtuber.idle_image,'new.png');
                    assert.equal(details.expectedBinding.metadata,'metadata.json');
                }
                assert.equal(details.expectedBinding?.value, identity.mmd || identity.vrm);
                return status;
            },
        };
        assert.equal(await vm.runInNewContext('(async () => {' + code + '})()', ctx), 'ok');
        assert.equal(ctx.linkedTarget, 'B', 'retain model-only save until destination controls load');
        assert.equal(ctx.linkedUid, 'uid-b');
        assert.deepEqual(writes, [['/api/characters/catgirl/l2d/B', { expected_character_uid:'uid-b',
            ...(identity.pngtuber ? {pngtuber: {idle_image:'new.png', scale:3}, preserve_pngtuber_placement:true} : identity) }]]);
        ctx.linkedUid = null;
        ctx.modelData = { ...identity };
        assert.equal(await vm.runInNewContext('(async () => {' + code + '})()', ctx), 'ok');
        assert.equal(writes[1][1].expected_character_uid, null, 'guard even an unassigned UID');
    }
});

for (const uid of ['uid-a',null]) {
    for (const source of ['loaded','linked','roster','unchanged','unnamed','offline']) {
        test('failed switch pins the original card during rollback: '+source+', uid='+uid,async()=>{
            const linked=source==='linked';
            const restore=source==='unchanged'||source==='unnamed';
            const location={href:'https://example.test/model_manager'+(source==='unnamed'?'':'?lanlan_name=A')};
            const originalUrl=location.href;
            const model={model_type:'pngtuber',pngtuber:{idle_image:'cat.png'}};
            const owner=source==='roster'?undefined:{name:'A',uid:linked?'source-uid':uid};
            const window={_modelManagerCharacterName:'A',_modelManagerLoadedOwner:owner,
                wardrobeCardUid:()=>source==='roster'?uid:'successor'};
            const statuses=[],previews=[];
            const offline=Error('offline');
            const ctx={window,URL,location,history:{replaceState(_,title,url){location.href=String(url);}},
                linkedTarget:linked?'A':null,linkedUid:linked?uid:null,linkedSaveReceipt:null,
                savingInProgress:false,characterLoading:false,characterRevision:0,userModelSelectionGeneration:0,
                document:{getElementById:()=>null},savePositionBtn:{disabled:false},
                rememberModelManagerCharacterNameFallback(){},rememberDormantLive2DModelFromCharacterConfig(){},
                getCharacterName:async()=>new URL(location.href).searchParams.get('lanlan_name')||'C',
                RequestHelper:{fetchJson:async()=>{
                    if (source==='offline' && window._modelManagerCharacterName==='A') throw offline;
                    // B vanished after the portrait click.
                    return {猫娘:{
                        A:restore?{...model,character_uid:uid}:{model_type:'live3d',vrm:'successor.vrm',character_uid:'successor'},
                        C:{...model,character_uid:uid}
                    }};
                }},
                currentModelType:'pngtuber',findPNGTuberOptionByConfig:()=>null,
                switchModelDisplay:async(type,subtype,options)=>{
                    previews.push(type);
                    if (type==='live3d') options.restoreOwner.changed=true;
                    return true;
                },previewPNGTuberConfig:async()=>true,
                showStatus:key=>statuses.push(key),t:key=>key,console:{log(){},warn(){},error:(_,e)=>{if(e!==offline)throw e;}}
            };
            vm.runInNewContext(section('window.previewWardrobeCharacter =','// 所有事件监听器已注册'),ctx);
            assert.equal(await window.previewWardrobeCharacter('B',false,'uid-b'),false);
            assert.equal(location.href,originalUrl);
            assert.equal(window._modelManagerCharacterName,'A');
            assert.equal(ctx.characterLoading,false);
            assert.equal(ctx.savePositionBtn.disabled,!restore);
            if (restore) {
                assert.deepEqual(previews,['pngtuber']);
                assert.equal(window._modelManagerLoadedOwner.name,'A');
                assert.equal(window._modelManagerLoadedOwner.uid,uid);
                assert.equal(statuses.at(-1),'live2d.loadCurrentModelFailed');
            } else {
                assert.deepEqual(previews,[]);
                assert.equal(window._modelManagerLoadedOwner,owner);
                assert.equal(statuses.at(-1),source==='offline'?'live2d.loadCurrentModelFailed':'wardrobe.bindingChangedRetry');
            }
        });
    }
}

test('same-card links save edited lighting, idle and position with the current UID', async () => {
    const window = { _modelManagerCharacterName: 'A', _modelManagerLoadedOwner:{name:'A',uid:'uid-a'} };
    const location = {href:'https://example.test/model_manager?mode=mmd#preview'};
    const history = {replaceState(_state,_title,url){location.href=url.href;}};
    const ctx = { window, URL, location, history, savingInProgress: false, characterLoading: true, linkedTarget: null,
        linkedUid: null, linkedSaveReceipt: {name:"A"}, markModelChangedForCardFacePrompt() {} };
    vm.runInNewContext(section('window.previewWardrobeCharacter =', 'async function loadCurrentCharacterModel'), ctx);
    assert.equal(await window.previewWardrobeCharacter('B'), false);
    ctx.characterLoading = false;
    assert.equal(await window.previewWardrobeCharacter('A', true, 'uid-a'), true);
    assert.equal(location.href,'https://example.test/model_manager?mode=mmd&lanlan_name=A#preview');
    assert.equal(ctx.linkedUid, 'uid-a');
    assert.equal(ctx.linkedSaveReceipt, null);
    assert.equal(ctx.linkedTarget, 'A');
    assert.equal(window._modelManagerCharacterName, 'A');
    const writes=[];
    Object.assign(ctx,{
        isSupportedVrmIdlePath:vrmReloadFixture().ctx.isSupportedVrmIdlePath,
        vrmLightingOwner:window._modelManagerLoadedOwner, modelData:{vrm:'a.vrm',idle_animation:['/user_vrm/animation/new.vrma']}, modelName:'a.vrm',characterName:'A',
        positionPath:'',checkedUid:undefined, savingModelType:'live3d',effectiveLive3dSubType:'vrm',
        document:{getElementById:id=>({'ambient-light-slider':{value:'0.45'},'main-light-slider':{value:'1.3'}})[id]},
        RequestHelper:{fetchJson:async(url,opts)=>{writes.push([url,JSON.parse(opts.body)]);return {success:true};}},
        captureSettingsSnapshot:()=>({live3d:'a.vrm'}),captureVrmLightingSnapshot:()=>({}),
        isCurrentPreview:()=>true,t:k=>k,showStatus(){},createModelSaveResult:status=>status,
        characterLookup:Promise.resolve('A')
    });
    const save=section('// An unavailable catalog is not', 'if (error?.writeUnconfirmed)').split('} catch (error) {')[0];
    assert.equal(await vm.runInNewContext('(async()=>{'+save+'})()',ctx),'ok');
    assert.equal(writes.length,2);
    assert.deepEqual(writes[0][1],{vrm:'a.vrm',idle_animation:['/user_vrm/animation/new.vrma'],expected_character_uid:'uid-a'});
    assert.equal(writes[1][0],'/api/characters/catgirl/A/lighting');
    assert.equal(writes[1][1].expected_character_uid,'uid-a');
    assert.equal(writes[1][1].lighting.ambient,0.45);
    assert.equal(writes[1][1].lighting.main,1.3);
    const controls=ctx.document.getElementById;
    ctx.document.getElementById=id=>id==='vrm-idle-animation-multiselect'?{dataset:{catalogFailed:'true'}}:controls(id);
    assert.equal(await vm.runInNewContext('(async()=>{'+save+'})()',ctx),'ok');
    assert.equal('idle_animation' in writes[2][1],false);
    const position=section('const skipPosition =','if (!skipPosition)');
    assert.equal(await vm.runInNewContext('(async()=>{'+position+'return skipPosition;})()',ctx),false);
    window._modelManagerLoadedOwner={name:'other',uid:'uid-b'};
    await window.previewWardrobeCharacter('A',true,'uid-a');
    assert.equal(await vm.runInNewContext('(async()=>{'+position+'return skipPosition;})()',ctx),true);
});


test('editor drafts survive the settings snapshot check and trigger the leave prompt',async()=>{
    const editor=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/live-editors.js'),'utf8');
    let prompts=0;
    const ctx={window:{hasUnsavedChanges:true,_savedModelSnapshot:{}},snapshotsEqual:()=>true,
        captureSettingsSnapshot:()=>({}),isModelManagerSettingsWaiting:()=>false,
        showConfirm:async()=>{prompts++;return false;},t:k=>k};
    vm.runInNewContext(editor.slice(editor.indexOf('const drafts ='),editor.indexOf('const pending ='))
        + section('async function confirmLeaveModelManager()', 'async function prepareModelManagerExit()'),ctx);
    for (const kind of ['face','mood']) {
        vm.runInNewContext('drafts.set("'+kind+'",{})',ctx);
        assert.equal(await ctx.confirmLeaveModelManager(),false);
        assert.equal(ctx.window.hasUnsavedChanges,false);
        vm.runInNewContext('drafts.clear()',ctx);
        assert.equal(await ctx.confirmLeaveModelManager(),true);
    }
    assert.equal(prompts,2);

    const lifecycle=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/window-lifecycle.js'),'utf8');
    const events = new EventTarget();
    const reloads = [];
    Object.assign(ctx.window, {
        addEventListener:events.addEventListener.bind(events),
        removeEventListener:events.removeEventListener.bind(events),
        opener:{}, _modelManagerReloadCharacterName:'A'
    });
    ctx.sendMessageToMainPage=(action,data)=>reloads.push([action,data.lanlan_name]);
    let fallbackCloses=0;
    ctx.notifyCardMakerFallbackOwnerClosing=()=>{fallbackCloses++;};
    ctx.isFullscreen=()=>false;
    ctx.clearPendingParameterEditorSaveState=async()=>{};
    vm.runInNewContext(lifecycle,ctx);
    const unload=()=>events.dispatchEvent(new Event('beforeunload',{cancelable:true}));
    const hide=()=>events.dispatchEvent(new Event('pagehide'));
    vm.runInNewContext('drafts.set("face",{})',ctx);
    // Repeated cancelled native closes must neither refresh nor stack notifications.
    assert.equal(unload(),false);
    assert.equal(unload(),false);
    assert.deepEqual(reloads,[]);
    assert.equal(fallbackCloses,0);
    ctx.window._modelManagerReloadCharacterName='B';
    assert.equal(unload(),false);
    hide();
    assert.equal(fallbackCloses,1);
    assert.deepEqual(reloads.splice(0),[['reload_model','B']]);

    // A cancelled native close followed by in-page confirmation only sends once.
    assert.equal(unload(),false);
    ctx.showConfirm=async()=>true;
    assert.equal(await ctx.confirmLeaveModelManager(),true);
    assert.equal(unload(),true);
    assert.equal(fallbackCloses,1);
    hide();
    assert.equal(fallbackCloses,2);
    assert.deepEqual(reloads.splice(0),[['reload_model','B']]);
    ctx.window._modelManagerReloadCharacterName='';
    assert.equal(unload(),false);
    hide();
    assert.deepEqual(reloads,[]);
});

test('workshop checks existing editor drafts before applying and again before reload',async()=>{
    let host, drafts=true, reloads=0;
    const ctx={window:{NekoModelWorkshop:{mount(_,options){host=options;}},
        hasWardrobeEditorDrafts:()=>drafts,location:{reload(){reloads++;}}},
        document:{getElementById:()=>({})},getCharacterName:async()=>'A',
        captureSettingsSnapshot:()=>({}),userModelSelectionGeneration:0,savingInProgress:false,
        isModelManagerSettingsWaiting:()=>false,snapshotsEqual:()=>true,
        notifyModelManagerCardSaved(){},sendMessageToMainPage(){}};
    vm.runInNewContext(section('if (window.NekoModelWorkshop) {','await restorePendingParameterEditorSaveState('),ctx);
    const context=await host.capture();
    assert.equal(await host.current(context,'A'),false);
    const saved={phase:'saved',character_name:'A'};
    host.applied(saved,true);
    assert.equal(reloads,0);
    drafts=false;
    assert.equal(await host.current(context,'A'),true);
    host.applied(saved,true);
    assert.equal(reloads,1);
});

test('wide tutorial exposes controls before filtering and restores the previous wardrobe',()=>{
    const wardrobe=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
    const tutorial=fs.readFileSync(path.join(__dirname,'../../static/tutorial/core/page-tutorial-manager.js'),'utf8');
    const panel={dataset:{salon:'looks'},hasAttribute:()=>false};
    const disclosure={open:false};
    const ctx={window:{getComputedStyle:()=>({})},wide:{matches:true},panel,isPNG:()=>false,
        persistentSectionVisited:false,view:mode=>panel.dataset.salon=mode,
        document:{getElementById:()=>disclosure,querySelector:()=>({getBoundingClientRect:()=>({
            width:panel.dataset.salon==='settings'?200:0,height:30})})}};
    vm.runInNewContext(wardrobe.slice(wardrobe.indexOf('window.prepareWardrobeTutorial ='),wardrobe.indexOf('const tools =')),ctx);
    const manager=vm.runInNewContext('class PageTutorialManager {static getModelManagerDisplayMode(){return family()}'
        +tutorial.slice(tutorial.indexOf('        captureModelManagerTutorialUiState() {'),tutorial.indexOf('        startTutorial() {'))
        +'};new PageTutorialManager()',ctx);
    manager.currentPage='model_manager';
    manager.getStepsForPage=()=>[{element:'#sidebar-controls'}];
    for (const type of ['live2d','vrm','mmd']) {
        ctx.family=()=>type;
        manager.captureModelManagerTutorialUiState();
        manager.prepareModelManagerTutorialUi();
        assert.equal(manager.getValidSteps().length,1);
        manager.restoreModelManagerTutorialUiState();
        assert.equal(panel.dataset.salon,'looks');
        assert.equal(disclosure.open,false);
    }
});

test('embedded card model edits return to the same form without opening a popup',async()=>{
    const cards=fs.readFileSync(path.join(__dirname,'../../static/js/character_card_manager/character-data-and-transfer.js'),'utf8');
    const wardrobe=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
    const frame=Object.assign(new EventTarget(),{id:'wardrobe-card-frame',focus(){}});
    const dialog={open:true,close(){this.open=false;},showModal(){this.open=true;}};
    const calls=[];
    const ctx={frame,dialog,window:{frameElement:frame,parent:{}},Event,selected:'',target:'A',switching:false,
        cardUid:name=>name==='A'?'a':null,
        ensureSafeExistingCharacterPathName:async()=>true,getProfileNameFromCharacterForm:(_form,name)=>name,
        selectCharacter:async(name,uid)=>{calls.push([name,uid]);return true;},view(){}};
    const parent=ctx.window.parent;
    parent.document={getElementById:id=>id===frame.id?frame:null};
    const notify=vm.runInNewContext(bridge.slice(bridge.indexOf('function notifyModelManagerCardSaved('),
        bridge.indexOf('function markModelChangedForCardFacePrompt('))+'notifyModelManagerCardSaved',{window:parent,CustomEvent});
    vm.runInNewContext(wardrobe.slice(wardrobe.indexOf('let suspendedCards ='),wardrobe.indexOf('function openCards('))
        +wardrobe.slice(wardrobe.indexOf('let leaving = false;'),wardrobe.indexOf('function returnToAppearance()'))
        +cards.slice(cards.indexOf('async function openModelManagerForCharacterForm('),cards.indexOf('function getProfileNameFromCharacterForm(')),ctx);
    let refreshes=0;
    ctx.requestCloudsaveCardRefresh=()=>refreshes++;
    await ctx.openModelManagerForCharacterForm({},'A');
    assert.equal(ctx.window.resumeWardrobeCards(),true);
    assert.equal(refreshes,1);
    calls.length=0;
    const receipt={name:'B',uid:'b'};
    const form={_isNew:true,_autoCreated:receipt,_temporaryCatgirls:new Set([receipt])};
    await ctx.openModelManagerForCharacterForm(form,'B');
    assert.equal(dialog.open,false);
    assert.equal(ctx.selected,'B');
    parent._modelManagerCharacterName='B';
    parent._modelManagerLoadedOwner={name:'B',uid:'other'};
    notify('B');
    assert.equal(form._temporaryCatgirls.size,1);
    parent._modelManagerLoadedOwner.uid='b';
    notify('B');
    assert.equal(form._temporaryCatgirls.size,0);
    parent._modelManagerHasSaved=false;
    assert.equal(ctx.window.resumeWardrobeCards(),true);
    assert.equal(dialog.open,true);
    assert.equal(receipt.embedded,false);
    assert.equal(refreshes,2);
    assert.deepEqual(calls,[['B','b']]);
    // A later save outside the suspended form must not settle its unsaved receipt.
    const other={name:'B',uid:'other'};
    form._temporaryCatgirls.add(other);
    form._autoCreated=other;
    await ctx.openModelManagerForCharacterForm(form,'B');
    assert.equal(ctx.window.resumeWardrobeCards(),true);
    parent._modelManagerLoadedOwner.uid='other';
    notify('B');
    assert.equal(form._temporaryCatgirls.size,1);
    ctx.selectCharacter=async(name,uid)=>{calls.push([name,uid]);return false;};
    await ctx.openModelManagerForCharacterForm({_wardrobeUid:'c'},'C');
    assert.deepEqual(calls.at(-1),['C','c']);
    await ctx.openModelManagerForCharacterForm({_wardrobeUid:null},'A');
    assert.deepEqual(calls.at(-1),['A',null]);
    assert.equal(dialog.open,true);
    assert.equal(ctx.selected,'B');
});

test('change dispatch can await the actual model load instead of native cancellation status', async () => {
    const bridge = fs.readFileSync(path.join(__dirname, '../../static/js/model_manager/page-bridge.js'), 'utf8');
    const ctx = { window: {}, Event };
    vm.runInNewContext(bridge.slice(bridge.indexOf('function dispatchModelManagerChange('),
        bridge.indexOf('async function suppressModelManagerChange(')), ctx);
    let finish;
    const target = new EventTarget();
    target.addEventListener('change', event => {
        event.modelLoad = new Promise(resolve => { finish = resolve; });
    });
    const result = ctx.dispatchModelManagerChange(target, {waitForLoad: true, suppress: true});
    assert.ok(result instanceof Promise);
    finish(false);
    assert.equal(await result, false);
});

test('reset lighting updates both renderers, controls and dirty state', () => {
    const {createModelManagerLightingMmdControls} = require('../../static/js/model_manager/lighting-mmd-controls.js');
    const fields = {};
    for (const key of ['vrm-reset-lighting','mmd-reset-lighting','ambient-light-slider','ambient-light-value',
        'vrm-outline-width-slider','vrm-outline-width-value','mmd-tonemapping-select','mmd-exposure-slider',
        'mmd-exposure-value','mmd-ambient-intensity-slider','mmd-outline-toggle']) {
        fields[key] = Object.assign(new EventTarget(), {style:{}});
    }
    const vrm = {ambientLight:{}, mainLight:{}, fillLight:{}, rimLight:{}};
    const win = {VRM_DEFAULT_LIGHTING:{ambient:0.45}, mmdManager:{applySettings(s){ this.settings = s; }}};
    const controls = createModelManagerLightingMmdControls({window:win, document:{getElementById:id=>fields[id]},
        getVrmManager:()=>vrm, getCurrentModelType:()=>'live3d', getCurrentLive3dSubType:()=>'vrm',
        localStorage:{getItem:()=>null,setItem(){}}, setTimeout:()=>assert.fail('unexpected retry')});
    controls.bindVrmLightingControls();
    controls.setupMmdControlBindings();
    fields['vrm-reset-lighting'].dispatchEvent(new Event('click'));
    assert.equal(vrm.ambientLight.intensity,0.45);
    assert.equal(fields['vrm-outline-width-value'].textContent,'1.00');
    assert.equal(win.hasUnsavedChanges,true);
    win.hasUnsavedChanges = false;
    fields['mmd-reset-lighting'].dispatchEvent(new Event('click'));
    assert.deepEqual(win.mmdManager.settings.rendering,{toneMapping:7,exposure:1,outline:true});
    assert.equal(fields['mmd-exposure-value'].textContent,'1.00');
    assert.equal(win.hasUnsavedChanges,true);
});

test('ready morphs survive a late initial timeout for the same MMD selection', async () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/mmd_emotion_manager.js'), 'utf8');
    let timeout;
    const ctx = { currentSelectionId: 1, readyMorphRevision: 0, availableMorphs: [],
        getMorphsFromParentWindow: () => new Promise(resolve => { timeout = resolve; }) };
    const start = src.indexOf('async function loadModelMorphs(');
    vm.runInNewContext(src.slice(start, src.indexOf('\n    }', start) + 6), ctx);
    const initial = ctx.loadModelMorphs('model', 1);
    ctx.readyMorphRevision++;
    ctx.availableMorphs = ['custom'];
    timeout(null);
    assert.equal(await initial, true);
    assert.deepEqual(ctx.availableMorphs, ['custom']);
});

test('unavailable local groups do not discard an ordinary selection or authorize a transfer',async()=>{
    const src=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
    for (const raw of ['[]','{invalid']) {
        const selected={value:'new',dataset:{subType:'vrm'}};
        const ctx={console:{warn(){}},target:'B',roster:{B:{}},location:{search:'?lanlan_name=B'},URLSearchParams,
            family:()=>'live3d',groupKey:()=> 'neko.wardrobe.live3d.v1:B',forms:{replaceChildren(){}},
            switching:false,pendingTransfer:null,groupSnapshot:null,groups:[],activeGroup:null,
            selector:()=>({selectedOptions:[selected]}),catalog:()=>[selected],tr:key=>key,CustomEvent,
            localStorage:{getItem:()=>raw,length:0,setItem(){throw new DOMException('full','QuotaExceededError');}},
            window:{dispatchEvent(){}}};
        vm.runInNewContext(src.slice(src.indexOf('function modelKey('),src.indexOf('function catalog('))
            +src.slice(src.indexOf('function parseGroups('),src.indexOf('function thumbnail('))
            +src.slice(src.indexOf('function currentChoice('),src.indexOf('window.commitWardrobeTransfer ='))
            +src.slice(src.indexOf('window.wardrobeCanSave ='),src.indexOf('function openCards(')),ctx);
        ctx.loadGroups();
        ctx.activeGroup={name:'new',keys:['vrm:new']};
        ctx.groups.push(ctx.activeGroup);
        assert.equal(ctx.persistGroups(),false);
        assert.equal(ctx.currentChoice().key,'vrm:new');
        assert.equal(await ctx.window.wardrobeCanSave('live3d'),true);
    }
});

test('ordinary saves of new models do not require a model-only link', async () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/model_manager/wardrobe.js'), 'utf8');
    const ctx = { window: {}, target: 'B', switching: false, pendingTransfer:null, family: () => 'live3d',
        selector: () => ({disabled: false}), location: {search:'?lanlan_name=B'}, URLSearchParams,
        currentChoice: () => ({group:{}}), roster:{B:{}} };
    vm.runInNewContext(src.slice(src.indexOf('window.wardrobeCanSave ='),src.indexOf('function openCards(')),ctx);
    assert.equal(await ctx.window.wardrobeCanSave('live3d'), true);
    ctx.currentChoice=()=>null;
    assert.equal(await ctx.window.wardrobeCanSave('live3d'), null);
    const option={value:'model'};
    ctx.selector=()=>({selectedOptions:[option]});
    ctx.catalog=()=>[option];
    assert.equal(await ctx.window.wardrobeCanSave('live3d'),true);
    ctx.pendingTransfer={};
    assert.equal(await ctx.window.wardrobeCanSave('live3d'),null);
    ctx.pendingTransfer=null;
    assert.equal(await ctx.window.wardrobeCanSave('live3d','B'), true);
    assert.equal(await ctx.window.wardrobeCanSave('live3d','A'), false);
    delete ctx.roster.B;
    assert.equal(await ctx.window.wardrobeCanSave('live3d','B'), false);
    assert.equal(await ctx.window.wardrobeCanSave('live3d','B',true), true);
    assert.equal(await ctx.window.wardrobeCanSave('live3d','A',true), false);
    assert.equal(await ctx.window.wardrobeCanSave('live2d','B',true), null);
    ctx.switching = true;
    assert.equal(await ctx.window.wardrobeCanSave('live3d','B'), null);
    assert.equal(await ctx.window.wardrobeCanSave('live3d'), null);
});

test('cancelled MMD selection cannot clear a newer preview or disable its save button', async () => {
    const start = source.indexOf('const switchGeneration = modelDisplaySwitchGeneration;', source.indexOf('async function handleSelectedVrmModel('));
    const code = source.slice(start, source.indexOf('                } else {', start));
    for (const type of ['live2d', 'pngtuber', 'live3d']) {
        let finish;
        const ctx = {modelDisplaySwitchGeneration: 1, mmdModelLoadGeneration: 1,
            mmdModelSelect: {}, e: {}, isSuppressedModelManagerChangeEvent: () => true,
            dispatchModelManagerChange: () => new Promise(resolve => {finish = resolve;}),
            currentModelType: 'live3d', currentLive3dSubType: 'mmd', isCurrentSelection: () => true,
            savePositionBtn: {disabled: false}};
        const result = vm.runInNewContext('(async () => {' + code + '})()', ctx);
        ctx.currentModelType = type;
        ctx.modelDisplaySwitchGeneration++;
        ctx.currentModelInfo = {name: 'new'};
        finish(false);
        assert.equal(await result, false);
        assert.equal(ctx.currentModelInfo.name, 'new');
        assert.equal(ctx.savePositionBtn.disabled, false);
    }
});

test('ordinary MMD selection blocks saving the previous model until the new preview commits', async () => {
    const next = '/user_mmd/next.pmx';
    const option = {value:next, getAttribute:key=>key==='data-sub-type' ? 'mmd' : null};
    let select, finish, save;
    const ctx = {
        window:{addEventListener(){}}, currentModelType:'live3d', currentLive3dSubType:'mmd',
        currentModelInfo:{type:'mmd',path:'/user_mmd/old.pmx'}, vrmManager:null, vrmContainer:null,
        vrmModelSelect:{options:[option], selectedIndex:0, value:next, addEventListener(_,fn){select=fn;}},
        mmdModelSelect:{options:[option]}, savePositionBtn:{addEventListener(_,fn){save=fn;}},
        savingInProgress:false, characterLoading:false, modelDisplaySwitchGeneration:1,
        mmdModelLoadGeneration:1, userModelSelectionGeneration:1, localStorage:{setItem(){}},
        checkVoiceModeStatus:async()=>({isCurrent:true,isVoiceMode:false}),
        isSuppressedModelManagerChangeEvent:()=>false, stopIdleRotation(){},
        dispatchModelManagerChange:()=>new Promise(resolve=>{finish=resolve;}),
        updateVRMModelSelectButtonText(){}, markModelChangedForCardFacePrompt(){}
    };
    vm.runInNewContext(section('let vrmSelectionLoad = null;', '// 确保切换到Live3D模式（VRM子类型）') + '}'
        + section('function modelSaveBlocked()', 'function recordModelManagerSave(')
        + section("savePositionBtn.addEventListener('click', async () => {",'// 情感配置伴生'), ctx);
    const loading = select({target:ctx.vrmModelSelect});
    assert.equal(ctx.modelSaveBlocked(),true);
    await save();
    assert.equal(typeof finish,'function');
    assert.equal(ctx.currentModelInfo.path,'/user_mmd/old.pmx');
    assert.equal(ctx.modelSaveBlocked(),true);
    await save();
    finish(true);
    assert.equal(await loading,true);
    assert.equal(ctx.currentModelInfo.path,next);
    assert.equal(ctx.modelSaveBlocked(),false);
});

test('a superseded VRM job does not block the active selection', () => {
    const ctx = {window:{}, savingInProgress:false, characterLoading:false, currentModelType:'live3d',
        vrmSelectionLoad:{}, vrmSelectionLoads:new Set([{}, {}])};
    vm.runInNewContext(section('window.wardrobeSaving =', 'window.previewWardrobeCharacter ='), ctx);
    assert.equal(ctx.window.wardrobeSaving(), true);
    ctx.vrmSelectionLoad = null;
    assert.equal(ctx.window.wardrobeSaving(), false);
});

test('card maker and default face uploads preserve missing, known and unrestricted identity conditions',()=>{
    const face=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/card-face.js'),'utf8');
    const maker=fs.readFileSync(path.join(__dirname,'../../static/js/card_maker.js'),'utf8');
    const ctx={window:{open:url=>new URL(url,'https://local').searchParams}, URLSearchParams};
    vm.runInNewContext(bridge.slice(bridge.indexOf('const MODEL_MANAGER_CARD_MAKER_WINDOW_NAME'),
        bridge.indexOf('function notifyCardFaceUpdatedFromModelManager(')),ctx);
    const start=face.indexOf('if (state.expectedCharacterUid)');
    const upload=face.slice(start,face.indexOf('const controller =',start));
    const field=maker.indexOf("const expectedUid = _urlParams.get('expected_character_uid')");
    const viaMaker=maker.slice(field,maker.indexOf('const response =',field));
    for (const [uid,expected] of [[undefined,{}],[null,{expect_missing_character_uid:'1'}],
        ['uid-b',{expected_character_uid:'uid-b'}]]) {
        const state={expectedCharacterUid:uid};
        const params=ctx.openCardMakerFromModelManager('B',state);
        for (const [code,name] of [[upload,'B'],[viaMaker,'B'],[viaMaker,'C']]) {
            const formData=new URLSearchParams();
            vm.runInNewContext(code,{formData,state,_urlParams:params,currentCharaName:name,fallbackPageName:'B'});
            assert.deepEqual(Object.fromEntries(formData),name==='B'?expected:{});
        }
    }
});

test('a VRM upload taking over during the card-face prompt cancels the capture', async () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/model_manager/card-face.js'), 'utf8');
    let current = true, prompted = false, captured = false;
    const ctx = {
        window: {}, cleanupCardMakerCloseFallbackWatcher() {}, modelManagerText: key => key,
        resolveModelManagerCharacterName: async () => 'A',
        showDecisionPrompt: async () => { prompted = true; current = false; return 'default'; },
        generateDefaultCardFaceFromModelManager: async () => { captured = true; },
        notifyMainPageModelReload() {}
    };
    const start = src.indexOf('async function offerCardFaceAfterModelSave(');
    vm.runInNewContext(src.slice(start, src.indexOf('\n}', start) + 2), ctx);
    await ctx.offerCardFaceAfterModelSave({ saveContext: {}, isCurrentPreview: () => current });
    assert.equal(prompted, true);
    assert.equal(captured, false);
    assert.equal(ctx.window._modelManagerCardFacePromptActive, false);
});

for (const mode of ['standalone','embedded','dismissed']) {
    test(mode+' cloud preflight waits for slow detail without submitting twice',async()=>{
        const src=fs.readFileSync(path.join(__dirname,'../../static/js/cloudsave_manager.js'),'utf8');
        const back={disabled:false};
        let release,reads=0,confirmed=0,submitted=0;
        const frame={id:'card-cloudsave-frame',toggleAttribute(){},closest:()=>mode!=='dismissed'};
        const item={character_name:'A',available_actions:['upload','download']};
        const ctx={
            document:{getElementById:()=>back},window:{frameElement:mode==='standalone'?null:frame},
            isProviderAvailable:()=>true,isSteamAutoCloudBackend:()=>false,
            fetch:async(url,options)=>{
                reads++;
                assert.equal(url,'/api/cloudsave/character/A');
                assert.equal(options?.signal,undefined);
                return new Promise(resolve=>{release=()=>resolve({ok:true,json:async()=>({item})});});
            },
            showAlert:async key=>assert.equal(key,'cloudsave.dialog.operationInProgress'),
            translate:key=>key,buildConfirmMessage:()=>'',showConfirm:async()=>{confirmed++;return true;},
            submitCloudSave:async()=>{submitted++;assert.equal(back.disabled,mode==='embedded');},
            _handleDownloadSuccess:async()=>{}
        };
        vm.runInNewContext(src.slice(src.indexOf('const state ='),src.indexOf('const CLOUDSAVE_CHARACTER_SYNC_EVENT_KEY'))
            +src.slice(src.indexOf('async function requestJson('),src.indexOf('function buildConfirmMessage('))
            +src.slice(src.indexOf('async function performCharacterAction('),src.indexOf('function renderItem(')),ctx);
        for (const action of ['upload','download']) {
            const pending=ctx.performCharacterAction(item,action);
            assert.equal(back.disabled,false);
            await ctx.performCharacterAction(item,action);
            release();
            await pending;
            assert.equal(back.disabled,false);
        }
        assert.equal(reads,2);
        assert.equal(confirmed,mode==='dismissed'?0:2);
        assert.equal(submitted,confirmed);
    });
}

test('a timeout reading a cloud summary cannot commit an empty result', async () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/cloudsave_manager.js'), 'utf8');
    const ctx = {fetch:async () => ({ok:true, json:async () => { throw new Error('timeout'); }})};
    vm.runInNewContext(src.slice(src.indexOf('async function requestJson('), src.indexOf('async function fetchCharacterDetail(')), ctx);
    await assert.rejects(ctx.requestJson('/summary'), /timeout/);
});

test('embedded morphs require the selected model path, not just a matching basename', () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/mmd_emotion_manager.js'), 'utf8');
    const ctx = {inlineFrame:{}, getHost:()=>({mmdManager:{currentModel:{url:'/b/model.pmx'}}}),
        currentModelInfo:{path:'/a/model.pmx'}, URL, window:{location:{href:'https://example.test/'}}};
    vm.runInNewContext(src.slice(src.indexOf('function hostMatchesSelection('), src.indexOf('function getMorphsFromParentWindow(')), ctx);
    assert.equal(ctx.hostMatchesSelection(), false);
    ctx.currentModelInfo.url = 'https://example.test/b/model.pmx';
    assert.equal(ctx.hostMatchesSelection(), true);
});

test('rename selects the new card without moving a prior occupant’s name-only wardrobe',()=>{
    const src=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
    const frame=new EventTarget();
    const ctx={frame,target:'A',selected:'',localStorage:{getItem:()=>JSON.stringify([{name:'A',card:'A',keys:['old']}])},
        writeGroups(){assert.fail('a rename must not transfer an unverified legacy partition');}};
    vm.runInNewContext(src.slice(src.indexOf("frame.addEventListener('wardrobe-selection'"),src.indexOf('header.append(label, back)')),ctx);
    frame.dispatchEvent(new CustomEvent('wardrobe-selection',{detail:{name:'B',renamedFrom:'A'}}));
    assert.equal(ctx.selected,'B');
});

test('wardrobe storage follows UID across renames and rejects a stale write', () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/model_manager/wardrobe.js'), 'utf8');
    const values = new Map([['neko.wardrobe.live2d.v1:A', JSON.stringify([{card:'A',name:'A',keys:['skin']}])]]);
    const ctx = {window:{},roster:{A:{character_uid:'u1'}}, family:()=> 'live2d',
        localStorage:{getItem:key=>values.get(key) ?? null,setItem:(k,v)=>values.set(k,v),removeItem:k=>values.delete(k)}};
    vm.runInNewContext(src.slice(src.indexOf('const cardUid ='),src.indexOf('function thumbnail(')),ctx);
    const preview = ctx.readGroups('A', true);
    assert.equal(preview.entries[0].name, 'A');
    assert.equal(values.has('neko.wardrobe.live2d.v1:A'), true);
    assert.equal(values.has('neko.wardrobe.live2d.v2:u1'), false);
    const old = ctx.readGroups('A');
    assert.throws(()=>ctx.writeGroups(preview,preview.entries), /another window/);
    ctx.roster = {B:{character_uid:'u1'},A:{character_uid:'u2'}};
    assert.equal(ctx.readGroups('B').entries[0].card,'B');
    assert.equal(ctx.readGroups('A').entries.length,0);
    values.set(old.key,'[]');
    assert.throws(()=>ctx.writeGroups(old,old.entries), /another window/);
    assert.equal(values.get(old.key),'[]');
});

test('unconfirmed cloud writes refresh cards without a blind retry or a false failure', async () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/cloudsave_manager.js'), 'utf8');
    const events = [];
    const ctx = {
        fetch: async (url, options) => {
            events.push(options.signal);
            return {ok: true, json: async () => { throw new Error('broken response'); }};
        },
        hostFrame:{}, AbortSignal: {timeout: ms => ms}, translate: key => key,
        notifyCharacterManagerSync: data => events.push(data.character_name, data.verifyRestore),
        CustomEvent: class { constructor(type) { this.type = type; } },
        window: {dispatchEvent: event => events.push(event.type)},
        loadSummary: async () => events.push('refresh'), showAlert: async msg => events.push(msg)
    };
    vm.runInNewContext(src.slice(src.indexOf('async function requestJson('), src.indexOf('async function fetchCharacterDetail('))
        + src.slice(src.indexOf('function refreshDownloadedCharacter('), src.indexOf('async function performCharacterAction(')), ctx);
    for (const force of [false, true]) {
        const error = await ctx.submitCloudSave('/download', {force}).catch(e => e);
        assert.equal(error.unconfirmed, true);
        await ctx._handleDownloadError(error, 'download', {character_name:'B'});
        assert.deepEqual(events.splice(0), [60000, 'B', true, 'neko-cloudsave-character-reloaded', 'refresh',
            'cloudsave.dialog.resultUnconfirmed']);
    }
    ctx.hostFrame=null;
    ctx.fetch=async (_,options)=>{
        events.push(options.signal);
        return {ok:true,json:async()=>({success:true})};
    };
    await ctx.submitCloudSave('/download',{});
    await ctx.submitCloudSave('/upload',{});
    ctx.hostFrame={};
    await ctx.submitCloudSave('/upload',{force:true});
    assert.deepEqual(events.splice(0),[undefined,undefined,undefined]);
    ctx.fetch = async () => ({ok:false, status:502, json:async () => { throw new SyntaxError('not JSON'); }});
    await assert.rejects(ctx.submitCloudSave('/download', {}), e => e.unconfirmed === true);
    ctx.fetch = async () => ({ok:false, json:async () => ({code:'ACTIVE_SESSION_BLOCKED'})});
    await assert.rejects(ctx.submitCloudSave('/download', {}), e => e.payload.code === 'ACTIVE_SESSION_BLOCKED');
});

test('cloud restore cannot be submitted again during host verification or server apply', async()=>{
    const src=fs.readFileSync(path.join(__dirname,'../../static/js/cloudsave_manager.js'),'utf8');
    const item={character_name:'A',available_actions:['download']};
    const events=[];
    let pending=true, applying=false;
    const ctx={hostFrame:{closest:()=>true,isRestorePending:(name,uid)=>{
            assert.equal(name,'A');
            assert.equal(uid,'fresh');
            return pending;
        }},state:{},pendingDetails:new Set(),
        inflightActions:new Set(),updateEmbeddedClose(){},isProviderAvailable:()=>true,translate:key=>key,
        showAlert:key=>events.push(key),showConfirm:()=>{events.push('confirm');return true;},
        buildConfirmMessage(){},isSteamAutoCloudBackend:()=>false,submitCloudSave:()=>events.push('write'),
        _handleDownloadSuccess(){},requestJson:async(url,opts)=>{
            assert.equal(opts.cache,'no-store');
            return {item,local_summary:{character_uid:'fresh'},download_in_progress:applying};
        }};
    vm.runInNewContext(src.slice(src.indexOf('async function fetchCharacterDetail('),src.indexOf('function buildConfirmMessage('))
        +src.slice(src.indexOf('async function performCharacterAction('),src.indexOf('function renderItem(')),ctx);
    await ctx.performCharacterAction(item,'download');
    pending=false;
    applying=true;
    await ctx.performCharacterAction(item,'download');
    applying=false;
    await ctx.performCharacterAction(item,'download');
    assert.deepEqual(events,['cloudsave.dialog.operationInProgress','cloudsave.dialog.operationInProgress','confirm','write']);
    assert.equal(ctx.inflightActions.size+ctx.pendingDetails.size,0);
});

test('only the host frame receives restore tickets, even for simultaneous same-name downloads', () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/cloudsave_manager.js'), 'utf8');
    const stored = [], broadcast = [], tickets = [];
    let id = 0;
    const ctx = {window:{}, Date:{now:()=>12}, crypto:{randomUUID:()=>String(++id)},
        Event:class { constructor(type){this.type=type;} },
        hostFrame:{isConnected:true,contentDocument:{},addEventListener(type,listener){
            assert.equal(type,'cloudsave-verify-restore');
            this.receive=listener;
        },dispatchEvent(event){
            event.target=this;
            this.receive(event);
            this.receive(event);
        }},
        CLOUDSAVE_CHARACTER_SYNC_EVENT_KEY:'sync', CLOUDSAVE_CHARACTER_SYNC_MESSAGE_TYPE:'cloudsave_character_changed',
        localStorage:{setItem:(_, value)=>stored.push(JSON.parse(value))},
        getCloudsaveSyncChannel:()=>({postMessage:data=>broadcast.push({...data})})};
    vm.runInNewContext(src.slice(src.indexOf('const restoreTickets ='),
        src.indexOf('function summarizeWarningTitle(')), ctx);
    const host=fs.readFileSync(path.join(__dirname,'../../static/js/character_card_manager/core-and-upload.js'),'utf8');
    const frame=ctx.hostFrame;
    frame.contentWindow=ctx.window;
    ctx.window.location={pathname:'/cloudsave_manager'};
    vm.runInNewContext(host.slice(host.indexOf("frame.addEventListener('cloudsave-verify-restore'"),
        host.indexOf("dialog.addEventListener('cancel'",host.indexOf("frame.addEventListener('cloudsave-verify-restore'"))),
        {frame,dialog:{open:true},checkEmbeddedRestore:ticket=>tickets.push(ticket.restoreId)});
    frame.dispatchEvent({type:'cloudsave-verify-restore',detail:{character_name:'fake',restoreId:'forged'}});
    assert.deepEqual(tickets,[]);
    const detail = {action:'download',character_name:'A',verifyRestore:true};
    ctx.notifyCharacterManagerSync(detail);
    ctx.notifyCharacterManagerSync(detail);
    ctx.notifyCharacterManagerSync({...detail,verifyRestore:false});
    assert.deepEqual(tickets, ['1','2']);
    assert.equal(stored.length,3);
    assert.ok(stored.every(data => !('restoreId' in data) && !('verifyRestore' in data)));
    assert.deepEqual(broadcast, stored);
});

test('embedded character cards cannot shut down the app on unload',()=>{
    const src=fs.readFileSync(path.join(__dirname,'../../static/js/character_card_manager/sync-and-legacy-memory.js'),'utf8');
    for (const embedded of [true,false]) {
        const calls=[],window=new EventTarget();
        window.top=embedded?{}:window;
        vm.runInNewContext(src.slice(src.indexOf('// sendBeacon 生命周期'),src.indexOf('// 清理遗留记忆（Legacy')),
            {window,navigator:{sendBeacon:url=>calls.push(url)}});
        for (const name of ['beforeunload','unload']) window.dispatchEvent(new Event(name));
        assert.deepEqual(calls,embedded?[]:['/api/beacon/shutdown','/api/beacon/shutdown']);
    }
});

test('cloud dialog intercepts Escape only during a pending action',()=>{
    const src=fs.readFileSync(path.join(__dirname,'../../static/js/character_card_manager/core-and-upload.js'),'utf8');
    const {window}=new (require('jsdom').JSDOM)('<button id="open-cloudsave-manager-btn">Cloud</button>');
    try {
        const {document}=window;
        window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
        vm.runInNewContext(src.slice(src.indexOf('function openCloudsaveManager()'),src.indexOf('window.openCloudsaveManager ='))
            +'openCloudsaveManager();',{document,buildCloudsaveManagerUrl:()=> 'about:blank',isCloudsaveRestorePending(){}});
        const dialog=document.querySelector('dialog');
        const frame=document.querySelector('iframe');
        const press=key=>dialog.dispatchEvent(new window.KeyboardEvent('keydown',{key,cancelable:true,bubbles:true}));
        frame.toggleAttribute('data-busy',true);
        for (let i=0;i<5;i++) assert.equal(press('Escape'),false);
        assert.equal(press('Tab'),true);
        frame.toggleAttribute('data-busy',false);
        assert.equal(press('Escape'),true);
    } finally { window.close(); }
});

for (const cloud of [false,true]) {
    test('native wardrobe close keeps the same editor frame, cloud='+cloud,async t=>{
        const {window}=new (require('jsdom').JSDOM)('<button id="manage"></button>',{url:'http://localhost/model_manager'});
        t.after(()=>window.close());
        const {document}=window;
        const wardrobe=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
        const manage=document.getElementById('manage');
        let refreshes=0,dismissals=0;
        window.NekoUI={createEars:()=>document.createElement('span'),playLeave:(_,done)=>done()};
        window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
        window.HTMLDialogElement.prototype.close=function(){this.open=false;this.onclose();};
        vm.runInNewContext(wardrobe.slice(wardrobe.indexOf('let suspendedCards ='),wardrobe.indexOf('const list = panel.querySelector',wardrobe.indexOf('function openCards('))),
            {window,document,manage,CustomEvent:window.CustomEvent,tr:key=>key,switching:false,activeGroup:null,roster:{},
                characters:async()=>{refreshes++;}});
        manage.click();
        const dialog=document.querySelector('#wardrobe-cards');
        const frame=dialog.querySelector('iframe');
        const editor=frame.contentDocument.createElement('div');
        if (cloud) {
            editor.id='card-cloudsave-frame';
            editor.toggleAttribute('data-busy',true);
            editor.addEventListener('cloudsave-dismiss',()=>dismissals++);
        } else editor.className='catgirl-panel-overlay';
        frame.contentDocument.documentElement?.remove();
        frame.contentDocument.append(editor);
        for (let i=0;i<4;i++) {
            dialog.dispatchEvent(new window.Event('cancel',{cancelable:false}));
            dialog.close();
            assert.equal(dialog.open,true);
            assert.equal(document.querySelector('#wardrobe-card-frame'),frame);
            assert.ok(editor.isConnected);
        }
        assert.equal(refreshes,0);
        assert.equal(dismissals,cloud?4:0);
        editor.remove();
        dialog.querySelector('button').click();
        assert.equal(dialog.isConnected,false);
        assert.equal(refreshes,1);
    });
}

test('closing wardrobe cards keeps restore checks alive and refreshes after late completion', async t => {
    const {createRequire} = require('node:module');
    const {JSDOM} = createRequire(path.resolve(__dirname,'../../frontend/react-neko-chat/package.json'))('jsdom');
    const dom = new JSDOM('<button id="manage"></button>', {url:'http://localhost/model_manager'});
    t.after(()=>dom.window.close());
    const {window} = dom, {document} = window;
    const source = file => fs.readFileSync(path.join(__dirname,'../../static/js',file),'utf8');
    const wardrobe = source('model_manager/wardrobe.js');
    const sync = source('character_card_manager/sync-and-legacy-memory.js');
    const timers=[], reads=[], refreshes=[];
    window.NekoUI={createEars:()=>document.createElement('span'),playLeave:(_,done)=>done()};
    window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
    window.HTMLDialogElement.prototype.close=function(){this.open=false;this.onclose();};
    const manage=document.getElementById('manage');
    const refresh = async () => refreshes.push(reads.length);
    const ctx={window,document,manage,tr:key=>key,switching:false,activeGroup:null,roster:{},
        characters:refresh,refreshBindings:refresh,console};
    vm.runInNewContext(wardrobe.slice(wardrobe.indexOf('let suspendedCards ='),wardrobe.indexOf('const list = panel.querySelector',wardrobe.indexOf('function openCards('))),ctx);
    manage.click();
    const dialog=document.querySelector('#wardrobe-cards');
    const frame=dialog.querySelector('iframe');
    const child={window:frame.contentWindow,console,AbortSignal,setTimeout:fn=>timers.push(fn),
        hasUnsavedNewCatgirlDraft:()=>false,loadCharacterCards:async()=>{},
        fetch:async url=>{
            assert.ok(frame.isConnected);
            reads.push(url);
            return {ok:true,json:async()=>({download_in_progress:reads.length===1,
                local_summary:{character_uid:'uid'},item:{cloud_fingerprint:'new',
                    relation_state:reads.length===2 ? 'diverged' : 'matched'}})};
        }};
    vm.runInNewContext(sync.slice(0,sync.indexOf('(function initCloudsaveSync()')),child);
    const tick=async()=>{ timers.shift()(); await new Promise(resolve=>setImmediate(resolve)); };
    const ticket={character_name:'A',expectedUid:'uid',expectedFingerprint:'new'};
    child.checkEmbeddedRestore({...ticket,restoreId:'one'});
    dialog.querySelector('button').click();
    assert.equal(dialog.open,false);
    assert.equal(frame.isConnected,true);
    assert.deepEqual(refreshes,[0]);
    await tick();
    await tick();
    assert.deepEqual(refreshes,[0,2]);
    assert.equal(frame.isConnected,true);
    manage.click();
    assert.equal(document.querySelector('#wardrobe-card-frame'),frame);
    assert.equal(dialog.open,true);
    assert.equal(child.isCloudsaveRestorePending('A','uid'),true);
    child.checkEmbeddedRestore({...ticket,character_name:'B',restoreId:'two'});
    await tick();
    assert.equal(dialog.open,true);
    assert.equal(frame.isConnected,true);
    dialog.querySelector('button').click();
    assert.equal(frame.isConnected,true);
    await tick();
    assert.deepEqual(refreshes,[0,2,3,4]);
    assert.equal(frame.isConnected,false);
    assert.equal(document.querySelector('#wardrobe-cards'),null);
    assert.equal(timers.length,0);
    manage.click();
    document.querySelector('#wardrobe-cards button').click();
    assert.equal(document.querySelector('#wardrobe-cards'),null);
});

test('card list rechecks a slow restore after the cloud iframe closes and deduplicates sync events', async () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/character_card_manager/sync-and-legacy-memory.js'), 'utf8');
    const timers = [], reads = [], cards = [];
    const ctx = {console, AbortSignal, setTimeout: fn => timers.push(fn),
        hasUnsavedNewCatgirlDraft: () => false,
        fetch: async (url, options) => {
            assert.equal(options.method, undefined);
            reads.push(url);
            return {ok:true, json:async () => ({local_summary:{character_uid:'uid-a'},item:{
                cloud_fingerprint:'new',local_fingerprint: reads.length === 1 ? 'old' : 'new',
                relation_state: reads.length < 3 ? 'diverged' : 'matched'
            }})};
        },
        // A stalled card fetch must not block the next check or leak its ticket.
        loadCharacterCards:() => { cards.push(reads.length); return new Promise(() => {}); }
    };
    vm.runInNewContext(src.slice(0,src.indexOf('(function initCloudsaveSync()')), ctx);
    const signal = {type:'cloudsave_character_changed', action:'download', character_name:'A B', verifyRestore:true, previousFingerprint:'old',expectedUid:'uid-a',expectedFingerprint:'new'};
    for (let i=0;i<5;i++) ctx.handleCloudsaveCharacterSync({...signal,restoreId:String(i)});
    assert.equal(timers.length,0);
    assert.equal(cards.length,5);
    cards.length=0;
    ctx.handleCloudsaveCharacterSync(signal);
    ctx.checkEmbeddedRestore({...signal, restoreId:'first'});
    ctx.checkEmbeddedRestore({...signal, restoreId:'first'});
    assert.equal(timers.length, 1);
    assert.equal(ctx.isCloudsaveRestorePending('A B'),true);
    assert.equal(ctx.isCloudsaveRestorePending('A B','uid-a'),true);
    assert.equal(ctx.isCloudsaveRestorePending('other'),false);
    for (let i=0; i<3; i++) {
        timers.shift()();
        await new Promise(resolve => setImmediate(resolve));
    }
    assert.deepEqual(reads, Array(3).fill('/api/cloudsave/character/A%20B'));
    assert.deepEqual(cards, [0,2,3]);
    assert.equal(vm.runInNewContext('pendingRestoreChecks.size',ctx), 0);
    assert.equal(ctx.isCloudsaveRestorePending('A B'),false);
    assert.equal(timers.length, 0);
    // Two downloads in different windows can share a name and timestamp.
    const newer = {...signal, timestamp:12, restoreId:'newer'};
    ctx.checkEmbeddedRestore(newer);
    ctx.checkEmbeddedRestore({...newer});
    ctx.checkEmbeddedRestore({...newer, restoreId:'another'});
    ctx.handleCloudsaveCharacterSync({...signal, verifyRestore:false, timestamp:13});
    assert.equal(timers.length, 2);
    for (const run of timers.splice(0)) {
        run();
        await new Promise(resolve => setImmediate(resolve));
    }
    assert.equal(reads.length, 5);
    assert.deepEqual(cards.slice(3), [3,4,5]);
    assert.equal(vm.runInNewContext('pendingRestoreChecks.size',ctx), 0);
});

test('a matched same-name replacement or a different snapshot cannot end the original check', async () => {
    const src=fs.readFileSync(path.join(__dirname, '../../static/js/character_card_manager/sync-and-legacy-memory.js'),'utf8');
    const timers=[];
    let uid='successor', fingerprint='old';
    const ctx={console,AbortSignal,setTimeout:fn=>timers.push(fn),hasUnsavedNewCatgirlDraft:()=>false,
        fetch:async()=>({ok:true,json:async()=>({local_summary:{character_uid:uid},
            item:{cloud_fingerprint:fingerprint,relation_state:'matched'}})}),loadCharacterCards:async()=>{}};
    vm.runInNewContext(src.slice(0,src.indexOf('(function initCloudsaveSync()')),ctx);
    ctx.checkEmbeddedRestore({character_name:'A',restoreId:'test',expectedUid:'original',expectedFingerprint:'old'});
    const tick=async()=>{timers.shift()();await new Promise(resolve=>setImmediate(resolve));};
    assert.equal(ctx.isCloudsaveRestorePending('A', 'original'), true);
    assert.equal(ctx.isCloudsaveRestorePending('A'), true);
    assert.equal(ctx.isCloudsaveRestorePending('A', 'successor'), false);
    ctx.checkEmbeddedRestore({character_name:'A',restoreId:'next',expectedUid:'successor',expectedFingerprint:'old'});
    assert.equal(ctx.isCloudsaveRestorePending('A', 'successor'), true);
    await tick();
    await tick();
    assert.equal(ctx.isCloudsaveRestorePending('A', 'successor'), false);
    assert.equal(ctx.isCloudsaveRestorePending('A', 'original'), true);
    assert.equal(timers.length,1);
    uid='original';
    fingerprint='different';
    await tick();
    assert.equal(timers.length,1);
    fingerprint='old';
    await tick();
    assert.equal(timers.length,0);
});

test('fingerprint change on the last restore check schedules only one final refresh', async () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/character_card_manager/sync-and-legacy-memory.js'), 'utf8');
    const timers = [], cards = [];
    let reads = 0;
    const ctx = {console, AbortSignal, setTimeout:fn=>timers.push(fn), hasUnsavedNewCatgirlDraft:()=>false,
        fetch:async () => ({ok:true, json:async () => ({item:{relation_state:'diverged',
            local_fingerprint: ++reads === 8 ? 'new' : 'old'}})}),
        loadCharacterCards:async () => cards.push(reads)
    };
    vm.runInNewContext(src.slice(0,src.indexOf('(function initCloudsaveSync()')),ctx);
    ctx.handleCloudsaveCharacterSync({type:'cloudsave_character_changed'});
    ctx.checkEmbeddedRestore({character_name:'A', restoreId:'test', previousFingerprint:'old'});
    assert.equal(ctx.isCloudsaveRestorePending('A','known'), true);
    for (let i=0; i<8; i++) {
        timers.shift()();
        await new Promise(resolve=>setImmediate(resolve));
    }
    assert.deepEqual(cards, [0,8]);
    assert.equal(ctx.isCloudsaveRestorePending('A','known'),false);
    assert.equal(timers.length,0);
});

for (const slow of ['roles','list','current_catgirl','card-faces','card-metas']) {
    test('outdated card refresh cannot publish late ' + slow + ' data', async () => {
        const src = fs.readFileSync(path.join(__dirname, '../../static/js/character_card_manager/character-data-and-transfer.js'), 'utf8');
        const noop = () => {};
        const renders = [];
        let release, version = 'old';
        const read = async (stage, result) => {
            if (stage === slow && version === 'old') await new Promise(resolve => { release = resolve; });
            return result;
        };
        const ctx = vm.createContext({
            console, window:{addEventListener:noop, setTimeout:noop},
            document:{readyState:'loading', addEventListener:noop, getElementById:()=>null},
            scanModels:noop, loadMasterProfile:noop, renderHiddenCatgirls:noop,
            loadCharacterData:() => read('roles', {猫娘:{A:{description:version}}}),
            fetch:async url => {
                const stage = url.split('/').pop();
                const result = {
                    list:{success:true, character_cards:[{name:'import', description:version}]},
                    current_catgirl:{current_catgirl:version},
                    'card-faces':{success:true, names:[version]},
                    'card-metas':{success:true, metas:{A:version}}
                }[stage];
                return {ok:true, json:()=>read(stage, result)};
            },
            renderCharaCardsView:()=>renders.push(ctx.window.characterCards.length)
        });
        vm.runInContext(src,ctx);
        const stale = ctx.loadCharacterCards();
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(typeof release, 'function');
        version = 'new';
        await ctx.loadCharacterCards();
        release();
        await stale;
        assert.deepEqual(Array.from(ctx.window.characterCards, c=>c.description), ['new','new']);
        assert.equal(vm.runInContext('globalCharacterCards === window.characterCards',ctx), true);
        assert.equal(ctx.window._workshopCurrentCatgirl, 'new');
        assert.deepEqual([...ctx.window._cardFaceNames], ['new']);
        assert.equal(ctx.window._cardMetas.A, 'new');
        assert.deepEqual(renders, [2]);
    });
}

test('a temporary match cannot hide a rollback and closing a draft flushes the deferred refresh once', async () => {
    const dir = path.join(__dirname, '../../static/js/character_card_manager');
    const src = fs.readFileSync(path.join(dir, 'sync-and-legacy-memory.js'), 'utf8');
    const panel = fs.readFileSync(path.join(dir, 'card-list-and-panel.js'), 'utf8');
    const timers = [], cards = [];
    let draft = false, applying = true;
    const overlay = {dataset:{}, querySelector:()=>null, classList:{remove(){}}, remove(){ draft = false; }};
    const ctx = {console, AbortSignal, setTimeout:fn=>timers.push(fn), _catgirlPanelOpen:true,
        window:{}, document:{querySelector:()=>overlay}, hasUnsavedNewCatgirlDraft:()=>draft,
        fetch:async () => ({ok:true, json:async () => ({download_in_progress:applying, item:{
            relation_state:applying ? 'matched' : 'diverged', local_fingerprint:applying ? 'new' : 'old'
        }})}),
        loadCharacterCards:async () => cards.push(applying ? 'new' : 'old')
    };
    vm.runInNewContext(src.slice(0,src.indexOf('(function initCloudsaveSync()')) +
        panel.slice(panel.indexOf('async function closeCatgirlPanel()'),panel.indexOf('window.closeCatgirlPanel =')),ctx);
    ctx.handleCloudsaveCharacterSync({type:'cloudsave_character_changed'});
    ctx.checkEmbeddedRestore({character_name:'A', restoreId:'test', previousFingerprint:'old'});
    for (let i=0; i<8 && timers.length; i++) {
        timers.shift()();
        await new Promise(resolve=>setImmediate(resolve));
        if (i === 0) {
            assert.equal(timers.length, 1);
            applying = false;
        } else if (i === 1) {
            // The rollback restored the original fingerprint. Refresh anyway.
            assert.deepEqual(cards, ['new', 'old']);
            draft = true;
        }
    }
    assert.equal(vm.runInNewContext('pendingRestoreChecks.size',ctx), 0);
    assert.deepEqual(cards, ['new', 'old']);
    ctx.setTimeout = fn=>fn();
    await ctx.closeCatgirlPanel();
    assert.deepEqual(cards, ['new', 'old', 'old']);
});

test('MMD preview and its timer never write to a different host model', () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/mmd_emotion_manager.js'), 'utf8');
    const writes = [];
    const host = {mmdManager:{currentModel:{url:'/b'}, expression:{
        _clearEmotionMorphs: () => writes.push('clear'), setMorphWeight: (_, w) => { writes.push(w); return true; }
    }}};
    let click, timer;
    const ctx = {URL, window:{location:{href:'https://example.test/'}}, inlineFrame:{},
        currentModelInfo:{path:'/a'}, getHost:()=>host, showStatus:()=>writes.push('warning'),
        _activePreviewMorph:null, _previewTimer:null, availableMorphs:['smile'],
        getCurrentMorphLabelMap:()=>({}), formatExpressionLabel:x=>x,
        document:{querySelectorAll:()=>[],createElement:()=>({dataset:{},classList:{add(){},remove(){}},
            setAttribute(){},addEventListener:(_,handler)=>{ click=handler; }})},
        previewButtons:{appendChild(){}}, setTimeout:fn=>{ timer=fn; return 1; }, clearTimeout(){}};
    vm.runInNewContext(src.slice(src.indexOf('function resetActivePreviewMorph('),src.indexOf('function computeDropdownPlacement('))
        + src.slice(src.indexOf('function hostMatchesSelection('),src.indexOf('function getMorphsFromParentWindow('))
        + src.slice(src.indexOf('function populatePreviewButtons('),src.indexOf('function toggleDropdown(')),ctx);
    ctx.populatePreviewButtons();
    click();
    assert.deepEqual(writes, ['warning']);
    host.mmdManager.currentModel = {url:'/a'};
    click();
    host.mmdManager.currentModel = {url:'/b'};
    timer();
    assert.deepEqual(writes, ['warning','clear',1]);
});

for (const replaced of [false,true]) {
    test('stale binding success dismisses only its own saving notice, replaced=' + replaced, async () => {
        const {createModelManagerStatusNotifications} = require('../../static/js/model_manager/status-notifications.js');
        const text = {};
        const classes = new Set();
        const toast = {style:{}, classList:{add:c=>classes.add(c),remove:c=>classes.delete(c)}, querySelector:()=>text};
        const document = {getElementById:id=>id==='model-manager-toast' ? toast : null};
        const window = {document, hasUnsavedChanges:true, setTimeout(){}};
        const controls = createModelManagerStatusNotifications({window,document});
        let finishPut;
        const ctx = vm.createContext({...controls, window, document, console:{log(){},error(){}}, t:key=>key,
            currentModelType:'live2d', savingModelType:'live2d', currentLive3dSubType:'', currentModelFiles:{},
            previewInfo:{name:'old'}, currentModelInfo:{name:'old'}, linkedTarget:'B', linkedUid:'uid-b',
            saveTarget:{characterName:'B',isCurrentPreview:()=>true}, saveContext:{}, bindingOnly:true, retry:null,
            hasCharacterTarget:true, positionSuccess:false, recordModelManagerSave(){}, notifyModelManagerCardSaved(){},
            captureSettingsSnapshot:()=>({}), isModelManagerSaveContextCurrent:()=>false,
            RequestHelper:{fetchJson:()=>new Promise(resolve=>{finishPut=resolve;})}});
        vm.runInContext(section('function createModelSaveResult(', 'function optionalPNGTuberSelectionReadyToSave(')
            + section('async function saveModelToCharacter(', 'async function switchModelDisplay('),ctx);
        const code = section('const savingMessage =', "} else if (savingModelType === 'pngtuber')");
        const pending = vm.runInContext('(async function(){' + code + '}})()',ctx);
        assert.equal(typeof finishPut,'function');
        ctx.currentModelInfo = {name:'new'};
        if (replaced) {
            controls.showStatus('new preview');
            controls.showModelManagerToast('new preview',0,'loading');
        }
        const seq = window._nekoModelManagerStatusSeq;
        finishPut({success:true});
        await pending;
        assert.equal(classes.has('is-visible'), replaced);
        if (replaced) assert.equal(text.textContent,'new preview');
        assert.equal(window._nekoModelManagerStatusSeq, replaced ? seq : seq+1);
        assert.equal(window.hasUnsavedChanges,true);
    });
}

async function stageCollectionLink(extra = [], serverOnly = false, type = 'live2d', uid = 'uid-b', useUidKeys = false, sourceUid = 'uid-a', beforeLink = null) {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/model_manager/wardrobe.js'), 'utf8');
    const group = {name:'skin',keys:['skin','alternate']};
    const prior = serverOnly ? (extra.length ? JSON.stringify(extra) : null) : JSON.stringify([{name:'B', card:'B', keys:['original']}, {name:'custom', keys:['skin']}, ...extra]);
    const data = new Map([['A',JSON.stringify([group])],['B',prior]]);
    const ctx = {console:{warn(){}}, target:'A', switching:false, panel:{}, family:()=>type, groups:[group], roster:{A:{character_uid:sourceUid},B:{}},
        modelKey:option=>option.key, addMode:'', selected:'skin', currentChoice:()=>({key:ctx.selected, group:ctx.activeGroup}),
        groupKey:name=>name, cardUid:name=>name==='A'?'uid-a':uid,
        RequestHelper:{fetchJson:async()=>({'猫娘':{B:{character_uid:uid}}})},
        groupSnapshot:{key:'A', raw:data.get('A')}, localStorage:{getItem:k=>data.get(k) ?? null,setItem:(k,v)=>data.set(k,v),removeItem:k=>data.delete(k)},
        window:{previewWardrobeCharacter:async()=>()=>true}, groupWriteFailed:e=>{throw e;},
        readGroups:key=>({key, raw:data.get(key), entries:JSON.parse(data.get(key) || '[]')}),
        forms:{replaceChildren(){}}, wide:{matches:true}, savedOptions:options=>options.slice(0,1),
        initGroups(){
            if (serverOnly && !ctx.ownedGroup().keys.includes('original')) ctx.ownedGroup().keys.push('original');
        }, catalog(){}, ownedGroup:()=>ctx.groups.find(g=>g.card===ctx.target), view(){}, sync(){}};
    vm.runInNewContext('let pendingTransfer = null;' +
        src.slice(src.indexOf('function parseGroups('),src.indexOf('function readGroups('))
        + src.slice(src.indexOf('function loadGroups('),src.indexOf('function groupWriteFailed('))
        + src.slice(src.indexOf('let deferredDestination = null;'),src.indexOf('function thumbnail('))
        + src.slice(src.indexOf('function commitChoice('),src.indexOf('function binding(name)'))
        + src.slice(src.indexOf('function mergeKeys('),src.indexOf('function translateIntent('))
        + src.slice(src.indexOf('window.commitWardrobeTransfer ='),src.indexOf('function showBinding(')), ctx);
    if (useUidKeys) {
        ctx.roster={A:{character_uid:sourceUid},B:{character_uid:uid}};
        vm.runInNewContext(src.slice(src.indexOf('const cardUid ='),src.indexOf('let groupSnapshot = null;'))
            + 'Object.assign(this,{cardUid,groupKey});'
            + src.slice(src.indexOf('function readGroups('),src.indexOf('function loadGroups(')),ctx);
        for (const name of ['A','B']) {
            data.set(ctx.groupKey(name),data.get(name));
            data.delete(name);
        }
        ctx.groupSnapshot=ctx.readGroups('A');
    }
    const destination = (beforeLink && await beforeLink(ctx,src,group)) || 'B';
    await ctx.linkCard(destination, {key:'skin',owner:'A',type,group});
    assert.deepEqual(JSON.parse(data.get(ctx.groupKey('A'))), [group]);
    assert.equal(data.get(ctx.groupKey('B')),prior);
    assert.equal(ctx.ownedGroup().card,destination);
    return { ctx, data, prior, group };
}

for (const mode of ['unchanged','replaced','concurrent-edit','offline']) {
    test('legacy destination rechecked after cleanup: '+mode, async()=>{
        const {ctx,data,prior}=await stageCollectionLink([],false,'live2d',null,true);
        const a=ctx.groupKey('A'),b=ctx.groupKey('B'),before=data.get(a),result={};
        assert.equal(ctx.window.commitWardrobeTransfer('B',null,result),true);
        const published=data.get(b);
        assert.equal(result.finishSource(),true);
        assert.equal(data.get(a),'[]');
        ctx.RequestHelper.fetchJson=async()=>{
            if (mode==='offline') throw Error('offline');
            if (mode==='concurrent-edit') data.set(b,'[]');
            return {'猫娘':{A:{character_uid:'uid-a'},B:mode==='unchanged'?{}:{character_uid:'new-b'}}};
        };
        assert.equal(await result.verifyCleanup(),mode==='unchanged');
        assert.equal(data.get(a),mode==='unchanged'?'[]':before);
        assert.equal(data.get(b),mode==='concurrent-edit'?'[]':mode==='replaced'?prior:published);
    });
}

for (const destination of ['B','D']) {
    test('retracted legacy link keeps independent groups until explicit retarget to '+destination, async()=>{
        const {ctx,data,prior,group}=await stageCollectionLink([],false,'live2d',null,true);
        const a=ctx.groupKey('A'),b=ctx.groupKey('B'),result={};
        ctx.commitChoice({key:'third',text:'C'},{owner:'B',family:'live2d',mode:'manage'});
        ctx.activeGroup=ctx.ownedGroup();
        assert.equal(ctx.window.commitWardrobeTransfer('B',null,result),true);
        assert.equal(result.finishSource(),true);
        ctx.RequestHelper.fetchJson=async()=>({'猫娘':{B:{character_uid:'new-b'}}});
        assert.equal(await result.verifyCleanup(),false);
        assert.equal(result.reselectTarget,true);
        assert.deepEqual(JSON.parse(data.get(a)),[group]);
        assert.equal(data.get(b),prior);
        ctx.roster.D={character_uid:'uid-d'};
        const newB=ctx.groupKey('B'),d=ctx.groupKey('D');
        assert.notEqual(newB,b);
        ctx.loadGroups();
        ctx.activeGroup=ctx.ownedGroup();
        assert.deepEqual(Array.from(ctx.groups,g=>g.name),['B','C']);
        assert.equal(ctx.window.commitWardrobeTransfer('B',null,{}),false);
        const src=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
        let prompts=0;
        const skin={value:'skin',dataset:{modelType:'live2d'}};
        const picker={disabled:false,selectedOptions:[skin]};
        Object.assign(ctx,{location:{search:'?lanlan_name=B'},URLSearchParams,showBinding:()=>prompts++,
            selector:()=>picker});
        vm.runInNewContext(src.slice(src.indexOf('function modelKey('),src.indexOf('function catalog('))
            + src.slice(src.indexOf('function currentChoice('),src.indexOf('window.commitWardrobeTransfer ='))
            + src.slice(src.indexOf('window.wardrobeCanSave ='),src.indexOf('function openCards(')),ctx);
        assert.equal(await ctx.window.wardrobeCanSave('live2d','B',true),false);
        assert.equal(prompts,1);
        // Changing avatar family cannot revive the old name-only link.
        const family=ctx.family;
        for (const [mode,key,dataset] of [['live3d','vrm:other',{subType:'vrm'}],['pngtuber','png:other',{modelType:'pngtuber'}]]) {
            ctx.family=()=>mode;
            data.set(ctx.groupKey('B'),JSON.stringify([{name:'B',card:'B',keys:[key]}]));
            ctx.loadGroups();
            ctx.activeGroup=ctx.ownedGroup();
            picker.selectedOptions=[{value:'other',dataset}];
            assert.equal(ctx.currentChoice().key,key);
            assert.equal(await ctx.window.wardrobeCanSave(mode),false);
            picker.disabled=true;
            assert.equal(await ctx.window.wardrobeCanSave(mode),null);
            picker.disabled=false;
            picker.selectedOptions=[];
            assert.equal(await ctx.window.wardrobeCanSave(mode),null);
        }
        assert.equal(prompts,3);
        ctx.family=family;
        ctx.loadGroups();
        ctx.activeGroup=ctx.ownedGroup();
        picker.selectedOptions=[skin];
        assert.equal(ctx.persistGroups(),true);
        assert.equal(data.has(newB),false);
        const choice={owner:'B',type:'live2d',key:'skin',group:ctx.activeGroup};
        await ctx.linkCard(destination,choice);
        assert.equal(data.has(newB),false);
        assert.equal(data.has(d),false);
        const ready={};
        assert.equal(ctx.window.commitWardrobeTransfer(destination,ctx.cardUid(destination),ready),true);
        assert.equal(ready.finishSource,undefined,'the original collection stays restored');
        const saved=JSON.parse(data.get(ctx.groupKey(destination)));
        assert.deepEqual(saved.find(g=>g.name==='C').keys,['third']);
        assert.deepEqual(JSON.parse(data.get(a)),[group]);
        if (destination==='D') assert.equal(data.has(newB),false);
    });
}

test('linking a separate recovered group keeps later main skin edits through retry',async()=>{
    const {ctx,data,group}=await stageCollectionLink([],false,'live2d',null,true);
    const a=ctx.groupKey('A'),result={};
    ctx.commitChoice({key:'third',text:'C'},{owner:'B',family:'live2d',mode:'manage'});
    ctx.activeGroup=ctx.ownedGroup();
    assert.equal(ctx.window.commitWardrobeTransfer('B',null,result),true);
    assert.equal(result.finishSource(),true);
    ctx.RequestHelper.fetchJson=async()=>({'猫娘':{B:{character_uid:'new-b'}}});
    assert.equal(await result.verifyCleanup(),false);
    ctx.roster.D={character_uid:'uid-d'};
    const d=ctx.groupKey('D');
    for (const key of ['extra','last-extra']) {
        ctx.commitChoice({key,text:key},{owner:'B',family:'live2d',mode:'skin',group:ctx.ownedGroup()});
    }
    ctx.selected='third';
    ctx.activeGroup=ctx.groups.find(g=>g.name==='C');
    await ctx.linkCard('D',{owner:'B',type:'live2d',key:ctx.selected,group:ctx.activeGroup});
    assert.equal(data.has(d),false);
    data.set(d,JSON.stringify([{name:'other',keys:['sibling']}]));
    assert.equal(ctx.window.commitWardrobeTransfer('D','uid-d',{}),false);
    assert.equal(ctx.window.commitWardrobeTransfer('D','uid-d',{}),true);
    const saved=JSON.parse(data.get(d));
    assert.deepEqual(saved.find(g=>g.card==='D').keys,['third']);
    assert.deepEqual(saved.find(g=>g.name==='other').keys,['sibling']);
    assert.deepEqual(saved.find(g=>g.name==='B'),{name:'B',keys:['extra','last-extra'],last:'last-extra'});
    assert.deepEqual(JSON.parse(data.get(a)),[group]);
    assert.equal(data.has(ctx.groupKey('B')),false);
});

for (const offline of [false, true]) {
    test('missing legacy source and deleted UID target allow explicit recovery, offline='+offline,async()=>{
        const {ctx,data,group}=await stageCollectionLink([],false,'live2d','uid-b',true,null);
        const a=ctx.groupKey('A'), b=ctx.groupKey('B'), result={};
        assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',result),true);
        const published=data.get(b);
        assert.equal(result.finishSource(),true);
        const cards={A2:{},D:{character_uid:'uid-d'}};
        ctx.RequestHelper.fetchJson=async()=>({'猫娘':offline ? null : cards});
        assert.equal(await result.verifyCleanup(),false);
        if (offline) {
            assert.equal(result.reselectTarget,undefined);
            ctx.RequestHelper.fetchJson=async()=>({'猫娘':cards});
            ctx.linkedSaveReceipt={cleanup:result};
            vm.runInNewContext(section('async function restoreWardrobeSource(', 'function modelSaveBlocked('),ctx);
            assert.equal(await ctx.restoreWardrobeSource(result),true);
            assert.equal(ctx.linkedSaveReceipt,null);
        }
        assert.equal(result.reselectTarget,true);
        assert.equal(result.restoreSource,undefined);
        assert.equal(data.get(a),'[]');
        assert.equal(data.get(b),published);
        assert.deepEqual(Array.from(ctx.activeGroup.keys),group.keys);
        assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',{}),false);
        assert.equal(data.has(ctx.groupKey('A2')),false);
        await ctx.linkCard('D',{owner:'B',type:'live2d',key:'skin',group:ctx.activeGroup});
        assert.equal(data.has(ctx.groupKey('D')),false);
        assert.equal(ctx.window.commitWardrobeTransfer('D','uid-d',{}),true);
        assert.deepEqual(JSON.parse(data.get(ctx.groupKey('D')))[0].keys,group.keys);
        assert.equal(data.get(b),published);
        assert.equal(data.get(a),'[]');
    });
}

for (const mode of ['empty roster','link after offline','preview replaced draft']) {
    test('keep the complete legacy recovery draft: '+mode,async()=>{
        const {ctx,data,group}=await stageCollectionLink([],false,'live2d','uid-b',true,null);
        const a=ctx.groupKey('A'), b=ctx.groupKey('B'), result={};
        const d={character_uid:'uid-d'};
        ctx.roster.D=d;
        assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',result),true);
        const published=data.get(b);
        assert.equal(result.finishSource(),true);
        ctx.RequestHelper.fetchJson=async()=>({'猫娘':mode==='empty roster'?{}:null});
        assert.equal(await result.verifyCleanup(),false);
        const editor=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/live-editors.js'),'utf8');
        vm.runInNewContext(editor.slice(editor.indexOf('const drafts ='),editor.indexOf('const pending =')),ctx);
        const choice=()=>({owner:'B',type:'live2d',key:'skin',group:ctx.activeGroup});
        if (mode!=='empty roster') {
            assert.equal(result.reselectTarget,undefined);
            ctx.RequestHelper.fetchJson=async()=>({'猫娘':{A2:{},D:d}});
            Object.assign(ctx,{linkedSaveReceipt:{cleanup:result},linkedTarget:'B',linkedUid:'uid-b',
                savingInProgress:false,characterLoading:false,characterRevision:0,currentModelType:'live2d',URL,
                location:{href:'https://example.test/model_manager?lanlan_name=B'},
                history:{replaceState:(_,title,url)=>{ctx.location.href=url.href;}},
                t:k=>k,showModelManagerToast(){},showStatus(){},markModelChangedForCardFacePrompt(){},
                document:{getElementById:()=>null},rememberModelManagerCharacterNameFallback(){}});
            ctx.window._modelManagerCharacterName='B';
            vm.runInNewContext(section('async function restoreWardrobeSource(', 'function modelSaveBlocked(')
                +section('window.wardrobeRollbackPending =','async function loadCurrentCharacterModel'),ctx);
            assert.equal(ctx.window.hasWardrobeEditorDrafts(),true);
            if (mode==='preview replaced draft') {
                ctx.window.previewWardrobeCharacter=async()=>ctx.restoreWardrobeSource(result);
            }
            await ctx.linkCard('D',choice());
            assert.equal(ctx.target,'B');
            assert.equal(ctx.window._modelManagerCharacterName,'B');
            assert.equal(new URL(ctx.location.href).searchParams.get('lanlan_name'),'B');
        }
        assert.equal(result.reselectTarget,true);
        assert.equal(result.restoreSource,undefined);
        assert.equal(ctx.window.hasWardrobeEditorDrafts(),true);
        assert.deepEqual(Array.from(ctx.activeGroup.keys),group.keys);
        assert.equal(data.get(a),'[]');
        assert.equal(data.get(b),published);
        ctx.roster.D=d;
        if (mode==='preview replaced draft') ctx.window.previewWardrobeCharacter=async()=>()=>true;
        await ctx.linkCard('D',choice());
        assert.equal(ctx.window.hasWardrobeEditorDrafts(),true);
        assert.equal(ctx.window.commitWardrobeTransfer('D','uid-d',{}),true);
        assert.deepEqual(JSON.parse(data.get(ctx.groupKey('D')))[0].keys,group.keys);
        assert.equal(ctx.window.hasWardrobeEditorDrafts(),false);
    });
}

test('legacy recovery checks the current source owner again before each write', async()=>{
    const {ctx,data}=await stageCollectionLink([],false,'live2d','uid-b',true,null);
    const a=ctx.groupKey('A'),before=data.get(a),result={};
    assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',result),true);
    assert.equal(result.finishSource(),true);
    let cards={A:{_reserved:{character_uid:'new-a'}}};
    ctx.RequestHelper.fetchJson=async()=>({'猫娘':cards});
    assert.equal(await result.verifyCleanup(),false);
    assert.equal(data.get(a),'[]');
    for (cards of [{A2:{},B:{character_uid:'uid-b'}},null,{A:{character_uid:'replacement'}}]) {
        assert.equal(await result.restoreSource(),false);
        assert.equal(data.get(a),'[]');
    }
    cards={A:{}};
    assert.equal(await result.restoreSource(),true);
    assert.equal(data.get(a),before);
});

test('placement snapshots follow the active PNG model, including mobile placement',()=>{
    const config={};
    const window={pngtuberManager:{config},_modelManagerCurrentAvatarType:'pngtuber'};
    const ctx={window,document:{getElementById:()=>null}};
    vm.runInNewContext(bridge.slice(bridge.indexOf('function _getSelectedIdleAnimationsGlobal('),
        bridge.indexOf('function modelSelectionChanged(')),ctx);
    const original=ctx.captureSettingsSnapshot();
    for (const key of ['scale','offset_x','offset_y','mobile_scale','mobile_offset_x','mobile_offset_y','mirror','position_anchor']) {
        config[key]=key==='mirror'?true:key==='position_anchor'?'center':2;
        assert.equal(snapshotsEqual(original,ctx.captureSettingsSnapshot()),false,key);
        delete config[key];
        assert.equal(snapshotsEqual(original,ctx.captureSettingsSnapshot()),true);
    }
    window._modelManagerCurrentAvatarType='live2d';
    const live=ctx.captureSettingsSnapshot();
    config.scale=2;
    assert.equal(snapshotsEqual(live,ctx.captureSettingsSnapshot()),true);
});

// Simulate the controller's successful preview and final verification in
// tests concerned with synchronous storage races during the two writes.
function commitAndFinish(ctx,result={}) {
    const committed=ctx.window.commitWardrobeTransfer('B','uid-b',result);
    return committed && (result.finishSource ? result.finishSource() : true);
}

function simulateQuota(ctx,data,blockedKey,{failures=1,error='QuotaExceededError',onRemove}={}) {
    const store=ctx.localStorage;
    const write=store.setItem;
    Object.defineProperty(store,'length',{get:()=>data.size});
    store.key=i=>Array.from(data.keys())[i] ?? null;
    store.removeItem=key=>{
        data.delete(key);
        onRemove?.(key);
    };
    store.setItem=(key,value)=>{
        if (key===blockedKey && failures-- > 0) throw Object.assign(new Error('blocked'),{name:error});
        write(key,value);
    };
}

for (const type of ['live2d','live3d','pngtuber']) {
    test(type+' group transfer reclaims only needed preview cache on quota failure',async()=>{
        const {ctx,data}=await stageCollectionLink([],false,type,'uid-b',true);
        const dest=ctx.groupKey('B');
        for (let index=0;index<3;index++) data.set('neko.skin.preview:'+index,'data:image/webp;base64,AA==');
        data.set('other.neko.skin.preview:1','keep');
        data.set('neko.wardrobe.live2d.v2:other','keep');
        simulateQuota(ctx,data,dest,{failures:2});
        assert.equal(commitAndFinish(ctx),true);
        assert.equal([...data.keys()].filter(key=>key.startsWith('neko.skin.preview:')).length,1);
        assert.equal(data.get('other.neko.skin.preview:1'),'keep');
        assert.equal(data.get('neko.wardrobe.live2d.v2:other'),'keep');
        assert.equal(data.get(ctx.groupKey('A')),'[]');
        assert.deepEqual(JSON.parse(data.get(dest))[0].keys,['original','skin','alternate']);
    });
}

for (const scenario of ['changed','exhausted','denied']) {
    test('quota recovery preserves source on '+scenario,async()=>{
        const {ctx,data,prior,group}=await stageCollectionLink();
        data.set('neko.skin.preview:x','data:image/webp;base64,AA==');
        simulateQuota(ctx,data,'B',{
            failures:scenario==='exhausted'?Infinity:1,
            error:scenario==='denied'?'SecurityError':'QuotaExceededError',
            onRemove:()=>{if (scenario==='changed') data.set('B','[]');}
        });
        const result={};
        assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',result),false);
        assert.equal(result.conflict,scenario==='changed');
        assert.equal(data.get('B'),scenario==='changed'?'[]':prior);
        assert.deepEqual(JSON.parse(data.get('A')),[group]);
        assert.equal(data.has('neko.skin.preview:x'),scenario==='denied');
    });
}

test('source cleanup rechecks the destination after preview eviction',async()=>{
    const {ctx,data,group}=await stageCollectionLink();
    const result={};
    assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',result),true);
    data.set('neko.skin.preview:x','data:image/webp;base64,AA==');
    simulateQuota(ctx,data,'A',{onRemove:()=>data.set('B','[]')});
    assert.equal(result.finishSource(),false);
    assert.equal(data.get('B'),'[]');
    assert.deepEqual(JSON.parse(data.get('A')),[group]);
});

for (const type of ['live2d','live3d','pngtuber']) {
    test(type+' first UID migration detects a name-key save after publication and loads it on retry',async()=>{
        const {ctx,data}=await stageCollectionLink([],false,type,'uid-b',true);
        const key=ctx.groupKey('A'), legacy='neko.wardrobe.'+type+'.v1:A';
        const original=data.get(key);
        data.set(legacy,original);
        data.delete(key);
        const edited=[{name:'updated',card:'A',keys:['new-skin']}];
        const write=ctx.localStorage.setItem;
        ctx.localStorage.setItem=(k,v)=>{
            write(k,v);
            if (k===key) {
                ctx.localStorage.setItem=write;
                ctx.writeGroups({key:legacy,raw:original},edited);
            }
        };
        const latest=ctx.readGroups('A');
        assert.equal(latest.raw,JSON.stringify(edited));
        assert.equal(latest.entries[0].keys[0],'new-skin');
        assert.equal(data.get(key),JSON.stringify(edited));
        assert.equal(data.has(legacy),false);
    });
}

test('repeated legacy edits bound migration retries and leave the latest version readable',async()=>{
    const {ctx,data}=await stageCollectionLink([],false,'live2d','uid-b',true);
    const key=ctx.groupKey('A'),legacy='neko.wardrobe.live2d.v1:A';
    data.set(legacy,data.get(key));
    data.delete(key);
    const write=ctx.localStorage.setItem;
    let edits=0;
    ctx.localStorage.setItem=(k,v)=>{
        write(k,v);
        if (k===key) data.set(legacy,JSON.stringify([{name:'edit'+(++edits),keys:['skin']}]));
    };
    assert.throws(()=>ctx.readGroups('A'),/another window/);
    assert.equal(edits,2);
    assert.equal(data.has(key),false);
    ctx.localStorage.setItem=write;
    assert.equal(ctx.readGroups('A').entries[0].name,'edit2');
});

test('a migration conflict never retracts another UID writer or removes its legacy input',async()=>{
    const {ctx,data}=await stageCollectionLink([],false,'live2d','uid-b',true);
    const key=ctx.groupKey('A'),legacy='neko.wardrobe.live2d.v1:A';
    data.set(legacy,data.get(key));
    data.delete(key);
    const migrated=ctx.readGroups('A',true);
    const newer=JSON.stringify([{name:'uid edit',keys:['new']}]);
    ctx.localStorage.setItem=()=>{
        data.set(legacy,'[]');
        data.set(key,newer);
    };
    assert.throws(()=>ctx.writeGroups(migrated,migrated.entries),/another window/);
    assert.equal(data.get(key),newer);
    assert.equal(data.get(legacy),'[]');
});

test('a racing legacy destination save blocks source cleanup and retry preserves both edits',async()=>{
    const {ctx,data,prior}=await stageCollectionLink([],false,'live2d','uid-b',true);
    const source=ctx.groupKey('A'),before=data.get(source);
    const key=ctx.groupKey('B'),legacy='neko.wardrobe.live2d.v1:B';
    data.delete(key);
    data.set(legacy,prior);
    Object.assign(ctx.groupSnapshot,{raw:null,migration:{key:legacy,raw:prior}});
    const edited=JSON.stringify([...JSON.parse(prior),{name:'added',keys:['new-skin']}]);
    const write=ctx.localStorage.setItem;
    ctx.localStorage.setItem=(k,v)=>{
        write(k,v);
        if (k===key) {
            ctx.localStorage.setItem=write;
            data.set(legacy,edited);
        }
    };
    const result={};
    assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',result),false);
    assert.equal(result.conflict,true);
    assert.equal(result.finishSource,undefined);
    assert.equal(data.get(source),before);
    assert.equal(data.has(key),false);
    assert.equal(data.get(legacy),edited);
    assert.equal(commitAndFinish(ctx),true);
    assert.equal(data.has(legacy),false);
    assert.equal(data.get(source),'[]');
    assert.deepEqual(JSON.parse(data.get(key)).flatMap(g=>g.keys).sort(),['alternate','new-skin','original','skin']);
});

for (const changed of [true,false]) {
    test('quota retry checks the legacy revision before UID migration, changed='+changed,async()=>{
        const {ctx,data}=await stageCollectionLink([],false,'live2d','uid-b',true);
        const key=ctx.groupKey('A');
        const legacy='neko.wardrobe.live2d.v1:A';
        const original=data.get(key);
        data.delete(key);
        data.set(legacy,original);
        data.set('neko.skin.preview:x','data:image/webp;base64,AA==');
        simulateQuota(ctx,data,key,{onRemove:()=>{if (changed) data.set(legacy,'[]');}});
        if (changed) {
            assert.throws(()=>ctx.readGroups('A'),/another window/);
            assert.equal(data.get(legacy),'[]');
            assert.equal(data.has(key),false);
        } else {
            assert.equal(ctx.readGroups('A').raw,original);
            assert.equal(data.get(key),original);
            assert.equal(data.has(legacy),false);
        }
    });

    test('quota retry checks the cleaned source before rollback, changed='+changed,async()=>{
        const {ctx,data}=await stageCollectionLink();
        const original=data.get('A');
        const newer=JSON.stringify([{name:'external',keys:['other']}]);
        const result={};
        assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',result),true);
        data.set('neko.skin.preview:x','data:image/webp;base64,AA==');
        const store=ctx.localStorage;
        const write=store.setItem;
        store.setItem=(key,value)=>{
            write(key,value);
            if (key==='A' && value==='[]') {
                data.set('B','[]');
                simulateQuota(ctx,data,'A',{onRemove:()=>{if (changed) data.set('A',newer);}});
            }
        };
        assert.equal(result.finishSource(),false);
        assert.equal(data.get('B'),'[]');
        assert.equal(data.get('A'),changed?newer:original);
    });
}

for (const mode of ['cleaned','missing','newer','already-restored']) {
    test('failed rollback retains the exact pre-cleanup source for retry: '+mode,async()=>{
        const {ctx,data,group}=await stageCollectionLink([],false,'live2d','uid-b',true);
        const result={};
        assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',result),true);
        const a=ctx.groupKey('A'),b=ctx.groupKey('B');
        const sibling={name:'sibling',keys:['another']};
        const before=JSON.stringify([group,sibling]);
        const newer=JSON.stringify([{name:'external',keys:['new-key']}]);
        data.set(a,before);
        const store=ctx.localStorage,write=store.setItem;
        store.setItem=(key,value)=>{
            write(key,value);
            if (key===a && value===JSON.stringify([sibling])) {
                data.set(b,'[]');
                simulateQuota(ctx,data,a,{failures:Infinity});
            }
        };
        assert.equal(result.finishSource(),false);
        assert.equal(result.retryTransfer,undefined);
        assert.equal(typeof result.restoreSource,'function');
        assert.equal(result.restoreSource(),false);
        assert.equal(data.get(a),JSON.stringify([sibling]));
        store.setItem=write;
        if (mode==='missing') data.delete(a);
        if (mode==='newer') data.set(a,newer);
        if (mode==='already-restored') data.set(a,before);
        // The target is still gone. Retry must restore first and leave B alone.
        assert.equal(result.finishSource(),false);
        assert.equal(data.get(a),mode==='newer'?newer:before);
        assert.equal(!!result.restoreSource,mode==='newer');
        assert.equal(data.get(b),'[]');
    });
}

for (const type of ['live2d','live3d','pngtuber']) {
    for (const timing of ['before cleanup','during verification','old name reused']) {
        test(type+' transfer follows a renamed UID saved in another window '+timing, async () => {
            const {ctx,data}=await stageCollectionLink([],false,type,'uid-b',true);
            const source=ctx.groupKey('A'), destination=ctx.groupKey('B');
            const result={};
            assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',result),true);
            const cards={A:{character_uid:'uid-a'},B2:{_reserved:{character_uid:'uid-b'}}};
            let updated;
            function saveRenamed() {
                const roster=ctx.roster;
                ctx.roster=cards;
                const snapshot=ctx.readGroups('B2');
                assert.equal(snapshot.key,destination);
                assert.equal(snapshot.entries[0].card,'B2');
                snapshot.entries.push({name:'sibling',keys:['extra']});
                ctx.writeGroups(snapshot,snapshot.entries);
                updated=data.get(destination);
                ctx.roster=roster;
            }
            if (timing==='before cleanup') saveRenamed();
            assert.equal(result.finishSource(),true);
            ctx.RequestHelper.fetchJson=async()=>{
                if (timing!=='before cleanup') saveRenamed();
                if (timing==='old name reused') cards.B={};
                return {'猫娘':cards};
            };
            assert.equal(await result.verifyCleanup(),true);
            assert.equal(data.get(source),'[]');
            assert.equal(data.get(destination),updated);
            assert.equal(result.restoreSource,undefined);
        });
    }
}

for (const mode of ['deleted','replaced','renamed','unavailable','lost-skins','quota']) {
    test('controller rechecks target after local cleanup: '+mode,async()=>{
        const {ctx,data}=await stageCollectionLink([],false,'live2d','uid-b',true);
        const a=ctx.groupKey('A'),b=ctx.groupKey('B'),before=data.get(a);
        const notices=[];
        let observed;
        ctx.RequestHelper.fetchJson=async(url,options)=>{
            observed=[url,options.cache,data.get(a)];
            if (mode==='unavailable') throw Error('offline');
            const cards={A:{character_uid:'uid-a'}};
            if (mode==='renamed') cards.B2={character_uid:'uid-b'};
            if (mode==='replaced') cards.B={character_uid:'new-b'};
            if (mode==='lost-skins') {
                cards.B={character_uid:'uid-b'};
                data.set(b,'[]');
            }
            if (mode==='quota') simulateQuota(ctx,data,a,{failures:2});
            return {'猫娘':cards};
        };
        Object.assign(ctx,{
            retry:null,restoreOnly:false,selectionGeneration:1,modelSavedAtLeastPartially:true,
            saveContextStillCurrent:true,bindingOnly:true,modelFullySaved:true,linkedTarget:'B',
            linkedUid:'uid-b',linkedSaveReceipt:null,saveContext:{characterName:'B',modelType:'live2d'},
            currentReceipt:()=>ctx.linkedSaveReceipt,isCurrentPreview:()=>true,
            modelSaveResult:{details:{}},shouldOfferCardFace:false,verifyTransferDestination:async()=>true,
            showStatus(){},showModelManagerToast:key=>notices.push(key),t:key=>key,snapshotsEqual, captureSettingsSnapshot:()=>({}),
            loadCurrentCharacterModel:async()=>true
        });
        const code=section('function rememberLinkedResult()', 'if (modelFullySaved && saveContextStillCurrent)');
        await vm.runInNewContext('(async()=>{'+code+'})()',ctx);
        assert.deepEqual(observed,['/api/characters','no-store','[]']);
        assert.equal(notices.at(-1),mode==='renamed'?'wardrobe.saved':
            mode==='quota'?'wardrobe.sourceRollbackPending':'wardrobe.sourceCleanupPending');
        assert.equal(data.get(a),mode==='renamed'||mode==='quota'?'[]':before);
        if (mode==='quota') {
            const start=section('async function restoreWardrobeSource(', 'function modelSaveBlocked(')
                + section('// Finish an interrupted rollback', 'const retry = currentReceipt();');
            const retry=()=>vm.runInNewContext('(async()=>{'+start+'return true;})()',ctx);
            assert.equal(await retry(),undefined);
            assert.equal(notices.at(-1),'wardrobe.sourceRollbackPending');
            assert.equal(await retry(),true);
            assert.equal(data.get(a),before);
            assert.equal(ctx.linkedSaveReceipt.cleanup.restoreSource,undefined);
        }
    });
}

for (const scenario of ['deleted','replaced','renamed','source-edited','source-conflict','source-replaced','offline','uid-missing','quota']) {
    test('post-publication owner recheck: '+scenario, async () => {
        const {ctx,data,group} = await stageCollectionLink();
        const result = {};
        assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',result),true);
        assert.deepEqual(JSON.parse(data.get('A')),[group]);
        const published=data.get('B');
        if (scenario==='source-edited') data.set('A',JSON.stringify([group,{name:'external',keys:['x']}]));
        if (scenario==='source-conflict') data.set('A',JSON.stringify([{name:'other',keys:['alternate']}]));
        const before=data.get('A');
        ctx.localStorage.setItem=()=>assert.fail('failed previews must never need a compensating write');
        const read=ctx.localStorage.getItem;
        if (scenario==='quota') ctx.localStorage.getItem=()=>{throw Error('storage unavailable');};
        ctx.RequestHelper.fetchJson=async (url,options)=>{
            assert.equal(url,'/api/characters');
            assert.equal(options.cache,'no-store');
            if(scenario==='offline') throw Error('offline');
            const cards={A:{character_uid:'uid-a'}};
            if(scenario==='source-replaced') cards.A.character_uid='new-a';
            if(scenario==='renamed') cards.C={_reserved:{character_uid:'uid-b'}};
            if(scenario==='replaced') cards.B={character_uid:'new-b'};
            if(scenario==='uid-missing') cards.B={};
            return {'猫娘':cards};
        };
        const expected = {deleted:'retained',replaced:'retained',renamed:'present','source-edited':'retained',
            'source-conflict':'conflict','source-replaced':'conflict',quota:'conflict'};
        assert.equal(await result.checkSource(),expected[scenario]);
        if (scenario==='quota') {
            ctx.localStorage.getItem=read;
            assert.equal(await result.checkSource(),'retained');
        }
        assert.equal(data.get('A'),before);
        assert.equal(data.get('B'),published);
    });
}

for (const type of ['live2d','live3d','pngtuber']) {
    test(type+' interruption keeps the source UID partition through rename and concurrent edits', async () => {
        const {ctx,data,group}=await stageCollectionLink([],false,type,'uid-b',true);
        const result={};
        assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',result),true);
        const source='neko.wardrobe.'+type+'.v2:uid-a';
        const external={name:'external',keys:['x']};
        const latest=JSON.parse(data.get(source));
        latest.push(external);
        data.set(source,JSON.stringify(latest));
        ctx.roster={A2:{_reserved:{character_uid:'uid-a'}},A:{character_uid:'new-a'}};
        ctx.RequestHelper.fetchJson=async()=>({'猫娘':ctx.roster});
        // A fresh read without any in-memory receipt must already see both groups.
        assert.equal(ctx.readGroups('A2').key,source);
        assert.deepEqual(JSON.parse(JSON.stringify(ctx.readGroups('A2').entries)),[group,external]);
        assert.equal(await result.checkSource(),'retained');
        assert.equal(data.has(ctx.groupKey('A')),false);
        assert.equal(data.get(source),JSON.stringify([group,external]));
    });
}

for (const mode of ['unrelated','changed','overlap','duplicate','destination-lost']) {
    test('final cleanup checks the original UID group after a concurrent edit: '+mode, async () => {
        const {ctx,data,group}=await stageCollectionLink([],false,'live2d','uid-b',true);
        const result={};
        assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',result),true);
        const source=ctx.groupKey('A');
        const destination=ctx.groupKey('B');
        const sibling={name:mode==='duplicate'?'skin':'new',keys:[mode==='overlap'?'alternate':'x']};
        if (mode==='changed') group.keys.push('new-key');
        const latest=JSON.stringify([group,sibling]);
        data.set(source,latest);
        if (mode==='destination-lost') {
            const write=ctx.localStorage.setItem;
            ctx.localStorage.setItem=(key,value)=>{
                write(key,value);
                if (key===source) write(destination,'[]');
            };
        }
        assert.equal(result.finishSource(),mode==='unrelated');
        assert.equal(data.get(source),mode==='unrelated'?JSON.stringify([sibling]):latest);
    });
}

test('saving a different skin in a linked collection commits the whole collection', async () => {
    const { ctx, data, prior } = await stageCollectionLink();
    ctx.selected = 'alternate';
    ctx.persistGroups();
    assert.equal(data.get('B'),prior);
    commitAndFinish(ctx);
    const [saved] = JSON.parse(data.get('B'));
    assert.deepEqual(saved.keys, ['original','skin','alternate']);
    assert.equal(saved.last, 'alternate');
    assert.equal(data.get('A'), '[]');
});

test('an explicitly added skin is saved with the pending collection after confirmation', async () => {
    const { ctx, data, prior, group } = await stageCollectionLink();
    ctx.selected = 'added';
    ctx.commitChoice({key:ctx.selected}, {owner:'B', family:'live2d', mode:'skin', group:ctx.ownedGroup()});
    assert.equal(data.get('B'),prior);
    assert.deepEqual(JSON.parse(data.get('A')), [group]);
    commitAndFinish(ctx);
    const [saved] = JSON.parse(data.get('B'));
    assert.deepEqual(saved.keys, ['original','skin','alternate','added']);
    assert.equal(saved.last, 'added');
    assert.equal(data.get('A'), '[]');
});

for (const [from, to] of [['live2d','live3d'],['live3d','pngtuber'],['pngtuber','live2d']]) {
    test('staged collection survives ' + from + ' to ' + to + ' and back', async () => {
        const {ctx, data, prior} = await stageCollectionLink([],false,from);
        const draft = ctx.groupSnapshot;
        ctx.catalog = ()=>[{key:'original'},{key:'skin'},{key:'added'}];
        ctx.commitChoice({key:'added'}, {owner:'B',family:from,mode:'skin',group:ctx.ownedGroup()});
        ctx.commitChoice({key:'extra',text:'extra'}, {owner:'B',family:from,mode:'manage'});
        ctx.family = ()=>to;
        ctx.loadGroups();
        assert.notEqual(ctx.groupSnapshot,draft);
        assert.equal(ctx.window.wardrobeStagedOption(to),null);
        ctx.previewType = to;
        ctx.window.confirmWardrobeDiscard = async()=>false;
        const check = section('if (window.wardrobeHasForeignDraft?.(', 'let positionSuccess = false;');
        assert.equal(await vm.runInNewContext('(async()=>{'+check+'return true;})()',ctx),undefined);
        ctx.family = ()=>from;
        assert.equal(ctx.window.wardrobeHasForeignDraft(from),false);
        ctx.loadGroups();
        assert.equal(ctx.groupSnapshot,draft);
        assert.equal(ctx.window.wardrobePreferredOption(from).key,'added');
        ctx.activeGroup = ctx.ownedGroup();
        ctx.selected = 'added';
        ctx.persistGroups();
        assert.equal(data.get('B'),prior);
        assert.equal(commitAndFinish(ctx),true);
        assert.equal(data.get('A'),'[]');
        const saved = JSON.parse(data.get('B'));
        assert.deepEqual(saved[0].keys,['original','skin','alternate','added']);
        assert.ok(saved.some(g=>g.name==='extra'));
    });
}

test('confirmed save in another family leaves the source intact and releases link mode after reload', async () => {
    const {ctx,data,prior,group} = await stageCollectionLink();
    ctx.family = ()=>'pngtuber';
    ctx.groupKey = name=>'png:'+name;
    ctx.readGroups = name=>({key:ctx.groupKey(name),raw:null,entries:[]});
    ctx.loadGroups();
    assert.equal(ctx.window.commitWardrobeTransfer('B','wrong-uid'),false);
    Object.assign(ctx,{restoreOnly:false,selectionGeneration:1,modelSavedAtLeastPartially:true,saveContextStillCurrent:true,bindingOnly:true,modelFullySaved:true,
        linkedTarget:'B',linkedUid:'uid-b',linkedSaveReceipt:null,saveContext:{characterName:'B'},isCurrentPreview:()=>true,
        retry:null, currentReceipt:()=>ctx.linkedSaveReceipt, verifyTransferDestination:async()=>true,
        modelSaveResult:{details:{}},shouldOfferCardFace:false,loadCurrentCharacterModel:async()=>true,
        showStatus(){},showModelManagerToast(){},t:key=>key,snapshotsEqual, captureSettingsSnapshot:()=>({})});
    const code = section('function rememberLinkedResult()', 'if (modelFullySaved && saveContextStillCurrent)');
    await vm.runInNewContext('(async()=>{'+code+'})()',ctx);
    assert.equal(ctx.linkedTarget,null);
    assert.equal(ctx.linkedUid,null);
    assert.equal(ctx.window.hasUnsavedChanges,false);
    assert.equal(commitAndFinish(ctx),undefined);
    assert.equal(data.get('B'),prior);
    assert.deepEqual(JSON.parse(data.get('A')),[group]);
});

for (const type of ['live2d','live3d','pngtuber']) {
    test('confirming the same target again retains the original source for ' + type, async () => {
        const {ctx,data,prior,group} = await stageCollectionLink([],false,type);
        const draft = ctx.groupSnapshot;
        const choice = {key:'skin',owner:'B',type,group:ctx.ownedGroup()};
        await ctx.linkCard('B',choice);
        await ctx.linkCard('B',choice);
        assert.equal(data.get('B'),prior);
        assert.deepEqual(JSON.parse(data.get('A')),[group]);
        assert.equal(commitAndFinish(ctx),true);
        assert.deepEqual(JSON.parse(data.get('A')),[]);
        assert.deepEqual(JSON.parse(data.get('B'))[0].keys,['original','skin','alternate']);
        assert.equal(ctx.groupSnapshot,draft);
    });
}

test('same-target relink merges another local group without losing the source cleanup or retry baseline', async () => {
    const other = {name:'extra',keys:['more','second']};
    const {ctx,data,group} = await stageCollectionLink([other]);
    const independent = {name:'untouched',keys:['kept']};
    data.set('A',JSON.stringify([group,independent]));
    assert.equal(commitAndFinish(ctx),false);
    ctx.activeGroup = ctx.groups.find(g=>g.name==='extra');
    ctx.selected = 'more';
    await ctx.linkCard('B',{key:'more',owner:'B',type:'live2d',group:ctx.activeGroup});
    assert.equal(commitAndFinish(ctx),true);
    assert.deepEqual(JSON.parse(data.get('A')),[independent]);
    const saved = JSON.parse(data.get('B'));
    assert.equal(saved.length,1);
    assert.deepEqual(saved[0].keys,['original','skin','alternate','more','second']);
    assert.equal(saved[0].last,'more');
});

test('same-target reconfirmation cannot adopt a replacement UID or bypass reassignment conflicts', async () => {
    const {ctx,data,group} = await stageCollectionLink();
    const choice = {key:'skin',owner:'B',type:'live2d',group:ctx.ownedGroup()};
    ctx.cardUid = ()=>'new-uid';
    await ctx.linkCard('B',choice);
    assert.equal(ctx.window.commitWardrobeTransfer('B','new-uid'),false);
    ctx.cardUid = ()=>'uid-b';
    const changed = JSON.stringify([{name:'other',keys:['skin']}]);
    data.set('B',changed);
    assert.equal(commitAndFinish(ctx),false);
    await ctx.linkCard('B',choice);
    const result = {};
    assert.equal(commitAndFinish(ctx,result),false);
    assert.equal(result.conflict,true);
    assert.deepEqual(JSON.parse(data.get('A')),[group]);
    assert.equal(data.get('B'),changed);
});

test('reconfirming a staged skin keeps independent edits when saving the original destination skin', async () => {
    const {ctx,data,group} = await stageCollectionLink();
    ctx.commitChoice({key:'added'}, {owner:'B',family:'live2d',mode:'skin',group:ctx.ownedGroup()});
    ctx.commitChoice({key:'independent',text:'C'}, {owner:'B',family:'live2d',mode:'manage'});
    ctx.activeGroup = ctx.ownedGroup();
    await ctx.linkCard('B',{key:'skin',owner:'B',type:'live2d',group:ctx.activeGroup});
    ctx.selected = 'original';
    assert.equal(commitAndFinish(ctx),true);
    assert.deepEqual(JSON.parse(data.get('A')),[group]);
    assert.deepEqual(JSON.parse(data.get('B')).map(g=>g.keys),[['original','added'],['skin'],['independent']]);
});

test('reconfirming an original destination skin does not consume the source or publish its skins', async () => {
    const {ctx,data,group,prior} = await stageCollectionLink();
    ctx.selected = 'original';
    await ctx.linkCard('B',{key:'original',owner:'B',type:'live2d',group:ctx.ownedGroup()});
    assert.equal(commitAndFinish(ctx),true);
    assert.deepEqual(JSON.parse(data.get('A')),[group]);
    assert.equal(data.get('B'),prior);
});

test('cancelling a second link leaves independent edits in the first draft', async () => {
    const {ctx,data,prior} = await stageCollectionLink();
    ctx.commitChoice({key:'extra',text:'extra'}, {owner:'B',family:'live2d',mode:'manage'});
    ctx.activeGroup = ctx.ownedGroup();
    ctx.roster.C = {};
    let confirms = 0;
    ctx.window.confirmWardrobeDiscard = async()=>{confirms++;return false;};
    await ctx.linkCard('C',{key:'skin',owner:'B',type:'live2d',group:ctx.activeGroup});
    assert.equal(confirms,1);
    assert.equal(ctx.target,'B');
    assert.equal(data.get('B'),prior);
    assert.equal(data.has('C'),false);
    assert.equal(commitAndFinish(ctx),true);
    assert.ok(JSON.parse(data.get('B')).some(g=>g.name==='extra'));
});

test('saving outside the staged group fails without discarding the transfer', async () => {
    const {ctx, data, group, prior} = await stageCollectionLink([{name:'other',keys:['spare']}]);
    const result = {};
    ctx.activeGroup = ctx.groups.find(g=>g.name==='other');
    ctx.selected = 'spare';
    assert.equal(commitAndFinish(ctx,result),false);
    assert.ok(!result.conflict);
    assert.equal(data.get('B'),prior);
    assert.deepEqual(JSON.parse(data.get('A')),[group]);
    ctx.activeGroup = ctx.ownedGroup();
    ctx.selected = 'skin';
    assert.equal(commitAndFinish(ctx),true);
    assert.equal(data.get('A'),'[]');
});

test('a destination conflict keeps added skins for retry without overwriting unrelated edits', async () => {
    const { ctx, data, group } = await stageCollectionLink();
    ctx.selected = 'added';
    ctx.commitChoice({key:'added'}, {owner:'B', family:'live2d', mode:'skin', group:ctx.ownedGroup()});
    const other = JSON.stringify([{name:'B',card:'B',keys:['original','other']}]);
    data.set('B',other);
    const snapshot = {};
    assert.equal(commitAndFinish(ctx,snapshot),false);
    assert.equal(snapshot.conflict,true);
    assert.equal(data.get('B'),other);
    assert.deepEqual(JSON.parse(data.get('A')), [group]);
    assert.ok(ctx.ownedGroup().keys.includes('added'));
    assert.equal(commitAndFinish(ctx),true);
    const [saved] = JSON.parse(data.get('B'));
    assert.deepEqual(saved.keys, ['original','other','skin','alternate','added']);
    assert.equal(saved.last,'added');
    assert.equal(data.get('A'),'[]');
});

test('retry preserves additions to other groups without reviving deleted skins', async () => {
    const { ctx, data } = await stageCollectionLink([{name:'spare',keys:['kept','removed']}]);
    const spare = ctx.groups.find(g=>g.name==='spare');
    ctx.commitChoice({key:'new-skin'}, {owner:'B', family:'live2d', mode:'skin', group:spare});
    ctx.commitChoice({key:'new-role',text:'C'}, {owner:'B', family:'live2d', mode:'manage'});
    ctx.activeGroup = ctx.ownedGroup();
    data.set('B',JSON.stringify([{name:'B',card:'B',keys:['other']}, {name:'spare',keys:['kept','external']}]));
    assert.equal(commitAndFinish(ctx),false);
    assert.equal(commitAndFinish(ctx),true);
    const saved = JSON.parse(data.get('B'));
    assert.deepEqual(saved.map(g=>g.keys), [['other','skin','alternate'],['kept','external','new-skin'],['new-role']]);
    assert.equal(saved[2].name,'C');
});

test('retry does not steal a newly assigned skin from another group', async () => {
    const { ctx, data, group } = await stageCollectionLink();
    ctx.commitChoice({key:'added'}, {owner:'B', family:'live2d', mode:'skin', group:ctx.ownedGroup()});
    const concurrent = JSON.stringify([{name:'other',keys:['added']}]);
    data.set('B',concurrent);
    assert.equal(commitAndFinish(ctx),false);
    assert.equal(commitAndFinish(ctx),false);
    assert.equal(data.get('B'),concurrent);
    assert.deepEqual(JSON.parse(data.get('A')), [group]);
    assert.ok(ctx.ownedGroup().keys.includes('added'));
});

for (const outcome of ['retained','deleted','reassigned']) {
    test('relinking a published local group after partial cleanup: ' + outcome, async () => {
        const {ctx,data,group} = await stageCollectionLink();
        ctx.commitChoice({key:'new-role',text:'C'}, {owner:'B',family:'live2d',mode:'manage'});
        const local = ctx.activeGroup;
        ctx.activeGroup = ctx.ownedGroup();
        const write = ctx.localStorage.setItem;
        ctx.localStorage.setItem = (key,value) => {
            if (key !== 'A') return write(key,value);
            const latest = JSON.parse(data.get('B'));
            latest.push({name:'external',keys:['other']});
            if (outcome !== 'retained') {
                latest.splice(latest.findIndex(g=>g.name==='C'),1);
                if (outcome === 'reassigned') latest.at(-1).keys.push('new-role');
            }
            write('B',JSON.stringify(latest));
            throw new Error('source cleanup failed');
        };
        assert.equal(commitAndFinish(ctx),false);
        ctx.localStorage.setItem = write;
        const before = data.get('B');
        ctx.activeGroup = local;
        ctx.selected = 'new-role';
        await ctx.linkCard('B',{key:'new-role',owner:'B',type:'live2d',group:local});
        const result = {};
        assert.equal(commitAndFinish(ctx,result),outcome === 'retained');
        if (outcome !== 'retained') {
            assert.equal(result.conflict,true);
            assert.equal(data.get('B'),before);
            assert.deepEqual(JSON.parse(data.get('A')),[group]);
            return;
        }
        assert.equal(data.get('A'),'[]');
        const saved = JSON.parse(data.get('B'));
        assert.deepEqual(saved.map(g=>g.keys),[['original','skin','alternate','new-role'],['other']]);
        assert.equal(saved[0].last,'new-role');
    });
}

test('partial destination commit keeps concurrent deletions and accepts its own new group on retry', async () => {
    const { ctx, data, group } = await stageCollectionLink([{name:'spare',keys:['kept']}]);
    const spare = ctx.groups.find(g=>g.name==='spare');
    ctx.commitChoice({key:'new-skin'}, {owner:'B', family:'live2d', mode:'skin', group:spare});
    ctx.commitChoice({key:'new-role',text:'C'}, {owner:'B', family:'live2d', mode:'manage'});
    ctx.activeGroup = ctx.ownedGroup();
    const write = ctx.localStorage.setItem;
    ctx.localStorage.setItem = (key,value) => {
        if (key !== 'A') return write(key,value);
        const changed = JSON.parse(data.get('B'));
        changed.find(g=>g.name==='spare').keys = ['kept','external'];
        write('B',JSON.stringify(changed));
        throw new Error('source write failed');
    };
    assert.equal(commitAndFinish(ctx),false);
    assert.deepEqual(JSON.parse(data.get('A')), [group]);
    ctx.localStorage.setItem = write;
    ctx.commitChoice({key:'after-failure'}, {owner:'B', family:'live2d', mode:'skin', group:spare});
    ctx.activeGroup = ctx.ownedGroup();
    assert.equal(commitAndFinish(ctx),true);
    const saved = JSON.parse(data.get('B'));
    assert.deepEqual(saved.find(g=>g.name==='spare').keys, ['kept','external','after-failure']);
    assert.deepEqual(saved.filter(g=>g.name==='C').map(g=>g.keys), [['new-role']]);
    assert.equal(data.get('A'),'[]');
});

for (const removed of ['added','alternate']) {
    test('retry after partial write protects a deleted target skin: ' + removed, async () => {
        const { ctx, data, group } = await stageCollectionLink();
        ctx.commitChoice({key:'added'}, {owner:'B',family:'live2d',mode:'skin',group:ctx.ownedGroup()});
        const write = ctx.localStorage.setItem;
        ctx.localStorage.setItem = (key,value) => {
            if (key !== 'A') return write(key,value);
            const changed = JSON.parse(data.get('B'));
            changed[0].keys = changed[0].keys.filter(k=>k!==removed);
            write('B',JSON.stringify(changed));
            throw new Error('source write failed');
        };
        assert.equal(commitAndFinish(ctx),false);
        ctx.localStorage.setItem = write;
        const canRemoveSource = removed === 'added';
        assert.equal(commitAndFinish(ctx),canRemoveSource);
        assert.equal(JSON.parse(data.get('B'))[0].keys.includes(removed),false);
        assert.deepEqual(JSON.parse(data.get('A')),canRemoveSource ? [] : [group]);
    });
}

test('a competing new group with the same name still blocks a transfer retry', async () => {
    const { ctx, data, group } = await stageCollectionLink();
    ctx.commitChoice({key:'new-role',text:'C'}, {owner:'B',family:'live2d',mode:'manage'});
    ctx.activeGroup = ctx.ownedGroup();
    const concurrent = JSON.stringify([{name:'C',keys:['other']}]);
    data.set('B',concurrent);
    assert.equal(commitAndFinish(ctx),false);
    assert.equal(commitAndFinish(ctx),false);
    assert.equal(data.get('B'),concurrent);
    assert.deepEqual(JSON.parse(data.get('A')), [group]);
});

test('destination overwritten after publication leaves the source available for retry', async () => {
    const { ctx, data, group } = await stageCollectionLink();
    const write = ctx.localStorage.setItem;
    const other = JSON.stringify([{name:'B',card:'B',keys:['external']}]);
    ctx.localStorage.setItem = (key,value) => write(key,key==='B' ? other : value);
    const beforeCleanup = {};
    assert.equal(commitAndFinish(ctx,beforeCleanup),false);
    assert.equal(beforeCleanup.conflict,true);
    assert.deepEqual(JSON.parse(data.get('A')), [group]);
    assert.equal(data.get('B'),other);
    ctx.localStorage.setItem = write;
    assert.equal(commitAndFinish(ctx),true);
    assert.deepEqual(JSON.parse(data.get('B'))[0].keys,['external','skin','alternate']);
    assert.equal(data.get('A'),'[]');
});

test('losing the destination during source cleanup restores the exact source and reports a conflict', async () => {
    const {ctx, data, group} = await stageCollectionLink();
    const other = {name:'other',keys:['unchanged']};
    const before = JSON.stringify([group,other]);
    data.set('A',before);
    // First detect an unrelated source edit, then retry with its updated snapshot.
    const sourceEdit = {};
    assert.equal(commitAndFinish(ctx,sourceEdit),false);
    assert.equal(sourceEdit.conflict,true);
    const write = ctx.localStorage.setItem;
    ctx.localStorage.setItem = (key,value) => {
        if (key === 'A') write('B','[]');
        write(key,value);
    };
    const afterCleanup = {};
    assert.equal(commitAndFinish(ctx,afterCleanup),false);
    assert.equal(afterCleanup.conflict,true);
    assert.equal(data.get('A'),before);
    assert.equal(data.get('B'),'[]');
    ctx.localStorage.setItem = write;
    // The destination was confirmed before cleanup. A retry must explain the conflict.
    const result = {};
    assert.equal(commitAndFinish(ctx,result),false);
    assert.equal(result.conflict,true);
    const messages = [];
    Object.assign(ctx, {saveContext:{characterName:'B'}, linkedUid:'uid-b', shouldOfferCardFace:false,
        t:key=>key, showStatus(){}, showModelManagerToast:message=>messages.push(message)});
    const save = section('function rememberLinkedResult()', 'if (modelSavedAtLeastPartially && saveContextStillCurrent)')
        + section('const transferResult = {};', 'if (!restoreOnly) await window.refreshWardrobeBindings');
    Object.assign(ctx,{bindingOnly:true,modelFullySaved:true,restoreOnly:false,
        retry:null, currentReceipt:()=>ctx.linkedSaveReceipt, verifyTransferDestination:async()=>true, isCurrentPreview:()=>true,
        linkedSaveReceipt:null,selectionGeneration:1,modelSaveResult:{status:'ok'}});
    await vm.runInNewContext('(async function(){'+save+'})()',ctx);
    assert.deepEqual(messages,['wardrobe.transferConflict']);
    assert.equal(ctx.window.hasUnsavedChanges,true);
    assert.equal(data.get('A'),before);
    assert.equal(data.get('B'),'[]');
});

for (const removed of ['added','alternate']) {
    test('retry after successful cleanup respects concurrent deletions: ' + removed, async () => {
        const {ctx, data, group} = await stageCollectionLink();
        const skin = {owner:'B',family:'live2d',mode:'skin',group:ctx.ownedGroup()};
        ctx.commitChoice({key:'added'},skin);
        ctx.commitChoice({key:'independent',text:'C'}, {owner:'B',family:'live2d',mode:'manage'});
        ctx.activeGroup = ctx.ownedGroup();
        const write = ctx.localStorage.setItem;
        ctx.localStorage.setItem = (key,value) => {
            write(key,value);
            if (key !== 'A') return;
            const changed = JSON.parse(data.get('B')).filter(g=>g.name!=='C');
            changed[0].keys = changed[0].keys.filter(k=>k!==removed);
            write('B',JSON.stringify(changed));
        };
        assert.equal(commitAndFinish(ctx),false);
        assert.deepEqual(JSON.parse(data.get('A')),[group]);
        ctx.localStorage.setItem = write;
        ctx.commitChoice({key:'later'},skin);
        const canFinish = removed === 'added';
        assert.equal(commitAndFinish(ctx),canFinish);
        const saved = JSON.parse(data.get('B'));
        assert.equal(saved[0].keys.includes(removed),false);
        assert.equal(saved[0].keys.includes('later'),canFinish);
        assert.equal(saved.some(g=>g.name==='C'),false);
        assert.deepEqual(JSON.parse(data.get('A')),canFinish ? [] : [group]);
    });
}

test('a cleanup conflict does not roll back a newer source edit', async () => {
    const {ctx, data, group} = await stageCollectionLink();
    const newer = JSON.stringify([group,{name:'new',keys:['new']}]);
    const write = ctx.localStorage.setItem;
    ctx.localStorage.setItem = (key,value) => {
        write(key,value);
        if (key === 'A') {
            write('B','[]');
            write('A',newer);
        }
    };
    assert.equal(commitAndFinish(ctx),false);
    assert.equal(data.get('A'),newer);
    assert.equal(data.get('B'),'[]');
});

test('choosing an original destination skin keeps separate edits without transferring the source', async () => {
    const { ctx, data, group } = await stageCollectionLink();
    ctx.commitChoice({key:'added'}, {owner:'B',family:'live2d',mode:'skin',group:ctx.ownedGroup()});
    ctx.commitChoice({key:'independent',text:'C'}, {owner:'B',family:'live2d',mode:'manage'});
    ctx.selected = 'original';
    ctx.commitChoice({key:'original'}, {owner:'B',family:'live2d',mode:'skin',group:ctx.ownedGroup()});
    assert.equal(commitAndFinish(ctx),true);
    assert.deepEqual(JSON.parse(data.get('A')), [group]);
    const saved = JSON.parse(data.get('B'));
    assert.deepEqual(saved.map(g=>g.keys), [['original','added'],['skin'],['independent']]);
    assert.equal(saved[0].last,'original');
});

test('a server-only original skin can save separate edits without reviving removed or reassigned skins', async () => {
    for (const mode of ['first','deleted','serverOnlyDeleted','reassigned']) {
        const {ctx, data, group} = await stageCollectionLink([],mode !== 'deleted');
        ctx.commitChoice({key:'added'}, {owner:'B',family:'live2d',mode:'skin',group:ctx.ownedGroup()});
        ctx.selected = 'original';
        if (mode === 'deleted' || mode === 'serverOnlyDeleted') data.set('B','[]');
        if (mode === 'reassigned') data.set('B',JSON.stringify([{name:'other',keys:['original']}]));
        const prior = data.get('B');
        assert.equal(commitAndFinish(ctx),mode === 'first');
        assert.deepEqual(JSON.parse(data.get('A')), [group]);
        if (mode === 'first') {
            assert.deepEqual(JSON.parse(data.get('B')), [{name:'B',card:'B',keys:['original','added'],last:'original'}]);
        } else assert.equal(data.get('B'),prior);
    }
});

test('a server-only skin can initialize an unchanged partition alongside existing collections', async () => {
    const other = {name:'other',keys:['kept']};
    const {ctx, data, group} = await stageCollectionLink([other],true);
    ctx.commitChoice({key:'added'}, {owner:'B',family:'live2d',mode:'skin',group:ctx.ownedGroup()});
    ctx.selected = 'original';
    assert.equal(commitAndFinish(ctx),true);
    assert.deepEqual(JSON.parse(data.get('A')),[group]);
    assert.deepEqual(JSON.parse(data.get('B')),[
        {name:'B',card:'B',keys:['original','added'],last:'original'},other
    ]);
});

for (const mode of ['renamed','missing','modified','overlap']) {
    test('transfer retry after source rename with concurrent changes: '+mode,async()=>{
        const {ctx,data,group,prior}=await stageCollectionLink([],false,'live2d','uid-b',true);
        const key=ctx.groupKey('A');
        const other={name:'other',keys:[mode==='overlap'?'alternate':'independent']};
        const changed=JSON.stringify([mode==='modified'?{...group,name:'edited'}:group,other]);
        data.set(key,changed);
        if(mode!=='missing') ctx.roster.A2=ctx.roster.A;
        ctx.roster.A={character_uid:'replacement'};
        assert.equal(commitAndFinish(ctx),false);
        assert.equal(commitAndFinish(ctx),mode==='renamed');
        assert.equal(data.get(key),mode==='renamed'?JSON.stringify([other]):changed);
        if(mode==='missing') {
            data.set(key,JSON.stringify([group]));
            assert.equal(commitAndFinish(ctx),false);
        }
        if(mode!=='renamed') assert.equal(data.get(ctx.groupKey('B')),prior);
    });
}

test('preflight rejects source changes and retry preserves unrelated source edits', async () => {
    const { ctx, data, group, prior } = await stageCollectionLink();
    const other = {name:'unrelated',keys:['other']};
    data.set('A',JSON.stringify([group,other]));
    assert.equal(commitAndFinish(ctx),false);
    assert.equal(data.get('B'),prior);
    assert.equal(commitAndFinish(ctx),true);
    assert.deepEqual(JSON.parse(data.get('A')), [other]);
});

for (const intervening of [false,true]) {
    test('failed source cleanup preserves the publication and any newer destination write, concurrent edit=' + intervening, async () => {
        const { ctx, data, group, prior } = await stageCollectionLink();
        ctx.localStorage.setItem = (key,value) => {
            if (key === 'A') {
                if (intervening) data.set('B','[]');
                throw new Error('write failed');
            }
            data.set(key,value);
        };
        const result = {};
        assert.equal(commitAndFinish(ctx,result),false);
        assert.equal(result.conflict,false);
        assert.deepEqual(JSON.parse(data.get('A')), [group]);
        if (intervening) assert.equal(data.get('B'),'[]');
        else {
            assert.deepEqual(JSON.parse(data.get('B'))[0].keys,['original','skin','alternate']);
            ctx.localStorage.setItem=(key,value)=>data.set(key,value);
            assert.equal(result.finishSource(),true);
            assert.equal(data.get('A'),'[]');
        }
    });
}

test('saving a pre-existing destination skin does not consume an unrelated source collection', async () => {
    const { ctx, data, prior, group } = await stageCollectionLink();
    ctx.selected = 'original';
    ctx.commitChoice({key:ctx.selected}, {owner:'B', family:'live2d', mode:'skin', group:ctx.ownedGroup()});
    commitAndFinish(ctx);
    assert.equal(data.get('B'),prior);
    assert.deepEqual(JSON.parse(data.get('A')), [group]);
});

function vrmReloadFixture() {
    const select = {value:'a.vrma',options:[], set innerHTML(_) {this.options=[];}, appendChild(o){this.options.push(o);}};
    const target = {character_uid:'uid-b',lighting:{ambient:0.4},vrm_animation:'b.vrma'};
    const noop = () => {};
    let failed = true, light, ready = true;
    const ctx = vm.createContext({
        isMmdAnimationPlaying:false, isMmdIdlePlaying:false, vrmManager:null,
        characterRevision:1, modelDisplaySwitchGeneration:1, userModelSelectionGeneration:0,
        vrmIdleEditRevision:0, vrmAdmittedSelectionLoad:null, selectionJob:{}, isVrmAnimationPlaying:false,
        linkedTarget:'B', linkedUid:'uid-b', showModelManagerToast:noop, document:{getElementById:()=>null,createElement:()=>({
            setAttribute(k,v){this[k]=v;},getAttribute(k){return this[k];}
        })}, console:{log:noop,error:noop}, t:k=>k, showStatus:noop, window:{VRM_DEFAULT_LIGHTING:{main:2}},
        vrmAnimationSelect:select, vrmAnimationSelectBtn:null, getCharacterName:async ()=>'B',
        lastVrmAnimationSelection:'_no_motion_',vrmMotionEdit:null,
        vrmAnimationPlaybackRequestId:0,vrmMotionCatalogPlayer:null,playVrmAnimationBtn:null,
        loadIdleAnimationOptions:async()=>true, getSelectedIdleAnimations:()=>[], setSelectedIdleAnimations:noop, stopIdleRotation:noop,
        applyLightingValues(value){light=value;return ready;}, isCurrentSelection:()=>true,
        isSuppressedModelManagerChangeEvent:()=>true,e:{},loadVrmMotionCatalog:async ()=>[],
        ModelPathHelper:{vrmToUrl:path=>path},mergeVrmAnimationLists:list=>list,
        updateVRMAnimationDropdown:noop, updateVRMAnimationSelectButtonText:noop,
        normalizeBundledVrmAnimationUrl:path=>path,
        RequestHelper:{fetchJson:async url=>{
            if (url==='/api/model/vrm/animations') return {success:true,animations:['a.vrma','b.vrma']};
            if (failed) throw new Error('settings unavailable');
            return {猫娘:{B:target}};
        }}
    });
    vm.runInContext('let vrmLightingOwner = null;'+section('function applyMmdIdleSelection(', '// 注意：VRM 模型列表')
        + section('async function getSavedVrmAnimationUrl(', 'async function loadMmdIdleAnimationOptions(')
        + section('async function loadVRMAnimations(', 'function updateVRMAnimationDropdown('),ctx);
    const reload = () => vm.runInContext('(async()=>{' +
        section('const restoring = isSuppressedModelManagerChangeEvent(e);', "window.dispatchEvent(new Event('wardrobe:3d-ready'))") +
        'return true;})()',ctx);
    return {ctx, select, target, reload, get light(){return light;},
        set failed(value){failed=value;}, set ready(value){ready=value;}};
}

test('MMD save sends only local controls despite a different card in shared storage', async () => {
    const collected = {lighting:{ambientIntensity:1},rendering:{exposure:1.2}};
    let sent;
    const ctx = {characterName:'B',modelData:{expected_character_uid:'uid-b'},saveMmdSettings:true,
        savedAppearance:{kind:'mmd',fields:{model_path:'b.pmx'}},
        linking:false,settingsSkipped:false,_mmdSettingsLoadPromise:null,
        isCurrentPreview:()=>true,retryMmdSettingsForSave:async()=>{},
        collectMmdSettings:()=>collected,captureMmdLightingSnapshot:()=>({}),submittedSettings:{},
        localStorage:{getItem:()=>JSON.stringify({physics:{enabled:false},rendering:{pixelRatio:2}})},
        RequestHelper:{fetchJson:async (url,options)=>{
            sent=JSON.parse(options.body);
            return {success:true,saved_settings:{lighting:sent.lighting,rendering:{...sent.rendering,pixelRatio:1.5}}};
        }}};
    await vm.runInNewContext('(async()=>{' +
        section('let mmdSettingsResult = null;', 'const modelDisplayName =')+'})()',ctx);
    assert.equal(sent.expected_character_uid,'uid-b');
    assert.deepEqual(sent,collected);
    assert.deepEqual(ctx.savedAppearance.fields.rendering,{exposure:1.2,pixelRatio:1.5});
    sent = null;
    ctx.console = {warn(){}};
    collected.expected_character_uid = 'replacement';
    const retry = await vm.runInNewContext('(async()=>{' +
        section('let mmdSettingsResult = null;', 'const modelDisplayName =')+'return mmdSettingsResult;})()',ctx);
    assert.equal(retry.success,false);
    assert.equal(sent,null);
});

test('ordinary MMD loads cannot import another window’s settings through the shared cache', async () => {
    const {createModelManagerLightingMmdControls} = require('../../static/js/model_manager/lighting-mmd-controls.js');
    const slider = {};
    const settings = ambientIntensity=>({lighting:{ambientIntensity},rendering:{exposure:1}});
    const storage = {getItem:()=>JSON.stringify(settings(9)),setItem(){}};
    let name = 'A', offline = true;
    const controls = createModelManagerLightingMmdControls({
        window:{},document:{getElementById:id=>id==='mmd-ambient-intensity-slider' ? slider : null},
        getCharacterName:async()=>name,localStorage:storage,setTimeout(){},
        requestHelper:{async fetchJson(){
            if (offline) throw new Error('offline');
            return {success:true,settings:settings(2)};
        }}
    });
    controls.loadMmdSettingsToUI();
    assert.equal(slider.value,3);
    assert.equal(await controls.loadMmdSettingsFromServer(),false);
    assert.equal(slider.value,3);
    const writes = [];
    const ctx = {characterName:'A',modelData:{},savedAppearance:null,saveMmdSettings:true,linking:false,settingsSkipped:false,_mmdSettingsLoadPromise:null,
        isCurrentPreview:()=>true,retryMmdSettingsForSave:controls.retryMmdSettingsForSave,
        collectMmdSettings:controls.collectMmdSettings, captureMmdLightingSnapshot:()=>({}), submittedSettings:{},
        console:{warn(){}},RequestHelper:{fetchJson:async(url,opt)=>{writes.push(JSON.parse(opt.body));return {success:true};}}};
    const save = ()=>vm.runInNewContext('(async()=>{' +
        section('let mmdSettingsResult = null;', 'const modelDisplayName =')+'return mmdSettingsResult.success;})()',ctx);
    assert.equal(await save(),false);
    assert.equal(writes.length,0);
    offline = false;
    assert.equal(await save(),true);
    assert.equal(writes[0].lighting.ambientIntensity,2);
    name = 'B';
    assert.throws(()=>controls.collectMmdSettings(name));
    offline = true;
    assert.equal(await controls.loadMmdSettingsFromServer(),false);
    assert.equal(slider.value,3);
    assert.throws(()=>controls.collectMmdSettings(name));
    assert.throws(()=>controls.collectMmdSettings('A'));
});

test('MMD Save retries only its failed load and keeps edits across failures and in-flight changes', async () => {
    const {createModelManagerLightingMmdControls} = require('../../static/js/model_manager/lighting-mmd-controls.js');
    let name = 'A', online = false, duringFetch, reset, reads = 0;
    const control = ()=>({addEventListener(event,fn){this[event]=()=>fn({target:this});}});
    const slider = control(), color = control(), outline = control();
    const applied = [], writes = [];
    const controls = createModelManagerLightingMmdControls({
        window:{mmdManager:{applySettings:s=>applied.push(s)}},
        document:{getElementById:id=>id==='mmd-reset-lighting' ? {addEventListener:(_,fn)=>{reset=fn;}} : null},
        mmdAmbientIntensitySlider:slider,mmdAmbientColorPicker:color,mmdOutlineToggle:outline,
        getCharacterName:async()=>name,localStorage:{getItem:()=>'{}',setItem(){}},setTimeout(){},
        requestHelper:{async fetchJson(url){
            reads++;
            assert.equal(url,'/api/characters/catgirl/'+name+'/mmd_settings');
            if (!online) return {success:false};
            duringFetch?.();
            return {success:true,settings:{lighting:{ambientIntensity:2,ambientColor:'#111111'},rendering:{outline:true}}};
        }}
    });
    controls.setupMmdControlBindings();
    const ctx = {characterName:'A',modelData:{},savedAppearance:null,saveMmdSettings:true,linking:false,settingsSkipped:false,_mmdSettingsLoadPromise:null,
        isCurrentPreview:()=>true,retryMmdSettingsForSave:controls.retryMmdSettingsForSave,
        collectMmdSettings:controls.collectMmdSettings,captureMmdLightingSnapshot:()=>({}),submittedSettings:{},
        console:{warn(){}},RequestHelper:{fetchJson:async(url,opt)=>{writes.push(JSON.parse(opt.body));return {success:true};}}};
    const save = ()=>vm.runInNewContext('(async()=>{' +
        section('let mmdSettingsResult = null;', 'const modelDisplayName =')+'return mmdSettingsResult?.success;})()',ctx);
    assert.equal(await controls.loadMmdSettingsFromServer(),false);
    slider.value = '4';
    slider.input();
    assert.equal(await save(),false);
    assert.equal(slider.value,'4');
    online = true;
    duringFetch = ()=>{outline.checked=false;outline.change();};
    assert.equal(await save(),true);
    assert.equal(writes[0].lighting.ambientIntensity,4);
    assert.equal(writes[0].lighting.ambientColor,'#111111');
    assert.equal(writes[0].rendering.outline,false);
    assert.deepEqual(applied.at(-1),writes[0]);
    const appliedCount = applied.length;
    assert.equal(await save(),true);
    assert.equal(reads,3);

    online = false;
    assert.equal(await controls.loadMmdSettingsFromServer(),false);
    online = true;
    ctx.characterName = 'B';
    assert.equal(await save(),false);
    assert.equal(reads,4);
    ctx.characterName = 'A';
    let current = true;
    ctx.isCurrentPreview = ()=>current;
    duringFetch = ()=>{current=false;};
    assert.equal(await save(),undefined);
    assert.equal(writes.length,2);
    assert.equal(applied.length,appliedCount);
    assert.equal(color.value,'#aaaaaa');
    current = true;
    ctx.settingsSkipped = false;
    duringFetch = null;
    reset();
    assert.equal(await save(),true);
    assert.equal(writes[2].lighting.ambientIntensity,3);
    assert.equal(writes[2].lighting.ambientColor,'#aaaaaa');

    online = false;
    assert.equal(await controls.loadMmdSettingsFromServer({restoreFor:'A'}),false);
    online = true;
    assert.equal(await save(),false);
    assert.equal(writes.length,3);
});

test('MMD retry preserves explicit defaults and rejects a same-name replacement', async () => {
    const {createModelManagerLightingMmdControls} = require('../../static/js/model_manager/lighting-mmd-controls.js');
    const slider = {addEventListener(_,fn){this.edit=value=>{this.value=value;fn({target:this});};}};
    const color = {addEventListener(){}};
    let uid;
    const controls = createModelManagerLightingMmdControls({
        window:{},document:{getElementById:()=>null},mmdAmbientIntensitySlider:slider,mmdAmbientColorPicker:color,
        localStorage:{getItem:()=>'{}',setItem(){}},setTimeout(){},
        requestHelper:{async fetchJson(){return {success:!!uid,character_uid:uid,
            settings:{lighting:{ambientIntensity:2,ambientColor:'#123456'},rendering:{}}};}}
    });
    controls.setupMmdControlBindings();
    assert.equal(await controls.loadMmdSettingsFromServer({ordinaryFor:'A',expectedUid:'original'}),false);
    slider.edit('5');
    slider.edit('3');
    uid = 'replacement';
    await controls.retryMmdSettingsForSave('A',()=>true);
    assert.throws(()=>controls.collectMmdSettings('A'));
    assert.equal(controls.getMmdSettingsUid('A'),'original');
    uid = 'original';
    await controls.retryMmdSettingsForSave('A',()=>true);
    const saved = controls.collectMmdSettings('A');
    assert.equal(saved.expected_character_uid,uid);
    assert.equal(saved.lighting.ambientIntensity,3);
    assert.equal(saved.lighting.ambientColor,'#123456');
});

test('ordinary MMD requests are scoped to a card, ignore stale responses and tolerate cache quota errors', async () => {
    const {createModelManagerLightingMmdControls} = require('../../static/js/model_manager/lighting-mmd-controls.js');
    const slider = {value:0}, timers = [], requests = [], writes = [], applied = [];
    let release, stale = false;
    const controls = createModelManagerLightingMmdControls({
        window:{mmdManager:{applySettings:s=>applied.push(s)}},document:{getElementById:()=>null},
        mmdAmbientIntensitySlider:slider, setTimeout:fn=>timers.push(fn),
        localStorage:{setItem(k,v){writes.push(JSON.parse(v));throw new Error('quota');}},
        requestHelper:{async fetchJson(url){
            requests.push(url);
            if (url.includes('/A/')) await new Promise(resolve=>{release=resolve;});
            return {success:true,settings:{lighting:{ambientIntensity:url.includes('/A/') ? 8 : 2},rendering:{}}};
        }}
    });
    const load = controls.loadMmdSettingsFromServer;
    const first = load({ordinaryFor:'A'});
    assert.equal(load({ordinaryFor:'A'}),first);
    const second = load({ordinaryFor:'B',isSuperseded:()=>stale});
    assert.notEqual(first,second);
    release();
    assert.equal(await first,false);
    assert.equal(await second,true);
    assert.deepEqual(requests,['/api/characters/catgirl/A/mmd_settings','/api/characters/catgirl/B/mmd_settings']);
    assert.equal(writes.length,1);
    assert.equal(writes[0].lighting.ambientIntensity,2);
    assert.equal(controls.collectMmdSettings('B').lighting.ambientIntensity,2);
    assert.throws(()=>controls.collectMmdSettings('A'));
    stale = true;
    timers.forEach(fn=>fn());
    assert.equal(applied.length,0);
    stale = false;
    const pending = load({ordinaryFor:'A',isSuperseded:()=>stale});
    stale = true;
    release();
    assert.equal(await pending,false);
    assert.equal(slider.value,2);
    assert.equal(writes.length,1);
    assert.throws(()=>controls.collectMmdSettings('A'));
});

test('MMD restore fetches the target after an older request and refuses failed or stale cache fallback', async () => {
    const {createModelManagerLightingMmdControls} = require('../../static/js/model_manager/lighting-mmd-controls.js');
    const {ctx, target} = vrmReloadFixture();
    const slider = {};
    const urls = [];
    let cached, applied, failed = false, stale = false;
    const controls = createModelManagerLightingMmdControls({
        window:{mmdManager:{applySettings(value){applied=value;}}},
        document:{getElementById:id=>id==='mmd-ambient-intensity-slider' ? slider : null},
        getCharacterName:async()=>'A', setTimeout(){},
        localStorage:{setItem(k,v){cached=JSON.parse(v);},getItem(){return JSON.stringify(cached);}},
        requestHelper:{async fetchJson(url) {
            urls.push(url);
            if (failed) throw new Error('offline');
            const old = url.includes('/A/');
            return {success:true,character_uid:old ? 'uid-a' : 'uid-b',settings:{lighting:{ambientIntensity:old ? 9 : 2},
                rendering:{pixelRatio:old ? 2 : 1},physics:{enabled:old}}};
        }}
    });
    const load = controls.loadMmdSettingsFromServer;
    const old = load();
    const fresh = load({restoreFor:'B'});
    await old;
    assert.equal(await fresh,true);
    assert.deepEqual(urls,['/api/characters/catgirl/A/mmd_settings','/api/characters/catgirl/B/mmd_settings']);
    assert.equal(slider.value,2);
    assert.equal(cached.physics.enabled,false);
    assert.equal(applied.rendering.pixelRatio,1);
    assert.equal(applied.rendering.exposure,1);
    const pending = load({restoreFor:'A',isSuperseded:()=>stale});
    stale = true;
    assert.equal(await pending,false);
    assert.equal(slider.value,2);
    assert.equal(cached.physics.enabled,false);
    ctx.RequestHelper.fetchJson = async()=>({猫娘:{B:target}});
    ctx.loadMmdSettingsFromServer = load;
    ctx.loadMmdIdleAnimationOptions = async()=>true;
    const reload = ()=>ctx.loadCharacterLighting({restore:true,isMmdSuperseded:()=>false});
    failed = true;
    assert.equal(await reload(),false);
    assert.equal(urls.at(-1),'/api/characters/catgirl/B/mmd_settings');
    failed = false;
    assert.equal(await reload(),target);
});

function mmdMotionFixture(t) {
    const {createRequire} = require('node:module');
    const {JSDOM} = createRequire(path.resolve(__dirname,'../../frontend/react-neko-chat/package.json'))('jsdom');
    const dom = new JSDOM('<div id="mmd-idle-animation-multiselect"><div class="idle-animation-options"></div></div>'
        + '<select><option value="old.vmd">Old</option><option value="_no_motion_">None</option></select>');
    t.after(()=>dom.window.close());
    const {document} = dom.window;
    const {createModelManagerIdleAnimationPicker} = require('../../static/js/model_manager/idle-animation-picker.js');
    const {ctx,target} = vrmReloadFixture();
    const owner = {name:'B',uid:'uid-b'};
    ctx.window._modelManagerLoadedOwner = owner;
    ctx.window._modelManagerCharacterName = 'B';
    const writes = [];
    let failed = true;
    target.mmd_idle_animations = ['pose.vmd'];
    Object.assign(ctx,createModelManagerIdleAnimationPicker({document,window:ctx.window,normalizeBundledVrmAnimationUrl:v=>v}),{
        document, characterRevision:1, characterName:'B', linkedTarget:null, linkedUid:null,
        isCurrentPreview:()=>true,
        mmdAnimationSelect:document.querySelector('select'), playMmdAnimationBtn:null,
        mmdAnimationSelectBtn:null, updateMMDAnimationDropdown(){}, isMmdIdlePlaying:false,
        mmdIdleOwner:null, mmdMotionSelection:null, manualMmdOwner:null, isMmdAnimationPlaying:false, pendingMmdPreview:null,
        updateMMDAnimationPlayButtonIcon(){}, updateMMDAnimationSelectButtonText(){}, startIdleRotation(){}, loadMmdSettingsFromServer:async()=>true,
        getMmdSettingsUid:()=>owner.uid, checkedUid:undefined, savingModelType:'live3d', effectiveLive3dSubType:'mmd',
        positionPath:'', captureSettingsSnapshot:()=>({live3d:'cat.pmx'}),
        RequestHelper:{async fetchJson(url,opts){
            if (url==='/api/model/mmd/animations') return {success:true,animations:['wait01.vmd','pose.vmd']};
            if (url==='/api/characters') {
                if (failed) throw new Error('unavailable');
                return {猫娘:{B:target}};
            }
            assert.equal(opts.method,'PUT');
            writes.push(JSON.parse(opts.body));
            return {success:true};
        }}
    });
    vm.runInContext(section('function captureMmdEditOwner()', 'function updateMMDAnimationDropdown(')
        + section('async function loadMmdIdleAnimationOptions(', 'setupMmdControlBindings();')
        + section('function onIdleAnimationCheckboxChange(', 'async function loadIdleAnimationOptions()')
        + 'if (mmdAnimationSelect) {' + section("mmdAnimationSelect.addEventListener('change'",'function updateMMDAnimationPlayButtonIcon()'),ctx);
    const save = async () => {
        await vm.runInContext('(async()=>{const modelData={mmd:"cat.pmx"};'
            + section('if (mmdAnimationSelect) {', 'modelData.mmd_idle_animation = mmdIdleUrls;')
            + 'modelData.mmd_idle_animation = mmdIdleUrls;'
            + section('// An unavailable catalog is not', 'let lightingResult = null;') + '})()',ctx);
        return writes.at(-1);
    };
    const restore = () => ctx.loadCharacterLighting({restore:true,isMmdSuperseded:()=>false});
    const modelOnly = {mmd:'cat.pmx',expected_character_uid:'uid-b'};
    return {dom,document,ctx,save,restore,modelOnly,target,writes,recover(){failed=false;}};
}

function startUnnamedMmdPage(ctx, pageConfig) {
    delete ctx.window._modelManagerLoadedOwner;
    ctx.window._modelManagerCharacterName = '';
    ctx.window.location = {search:''};
    ctx.userModelSelectionGeneration = 0;
    ctx.URLSearchParams = URLSearchParams;
    const request = ctx.RequestHelper.fetchJson;
    ctx.RequestHelper.fetchJson = (url, opts) => url === '/api/config/page_config'
        ? pageConfig() : request(url, opts);
    vm.runInContext(section('let nameLookupSequence = 0;', 'let live2dModelLoadGeneration')
        + section('async function getCharacterName()', '// 动态设置参数编辑器链接')
        + section('async function loadCurrentCharacterModel(', '// 所有事件监听器已注册'), ctx);
    return ctx.loadCurrentCharacterModel();
}

for (const uid of ['uid-b', null]) {
    test('manual MMD save keeps the page_config name after a failed roster read, uid=' + uid, async t => {
        const {dom,ctx,save,target,recover} = mmdMotionFixture(t);
        Object.assign(target,{character_uid:uid,model_type:'live3d',live3d_sub_type:'mmd',mmd:'cat.pmx'});
        ctx.getMmdSettingsUid = name => name === 'B' ? uid : null;
        await startUnnamedMmdPage(ctx, () => ({success:true,lanlan_name:'B'}));
        assert.equal(ctx.window._modelManagerLoadedOwner,undefined);
        ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
        recover();
        ctx.characterName = await ctx.getCharacterName();
        assert.deepEqual(await save(),{mmd:'cat.pmx',expected_character_uid:uid,mmd_animation:'old.vmd'});
        assert.equal(ctx.window._modelManagerCharacterName,'B');
    });
}

test('a legacy MMD choice made before page_config recovers needs a fresh selection', async t => {
    const {dom,ctx,save,target,recover,writes} = mmdMotionFixture(t);
    Object.assign(target,{character_uid:null,model_type:'live3d',live3d_sub_type:'mmd',mmd:'cat.pmx'});
    ctx.getMmdSettingsUid = () => null;
    let online = false;
    await startUnnamedMmdPage(ctx, () => ({success:online,lanlan_name:'B'}));
    const choose = () => ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
    choose();
    online = true;
    recover();
    ctx.characterName = await ctx.getCharacterName();
    await assert.rejects(save(), /checkBinding/);
    assert.equal(writes.length,0);
    choose();
    assert.deepEqual(await save(),{mmd:'cat.pmx',expected_character_uid:null,mmd_animation:'old.vmd'});
});

test('a changed page_config rejects prior MMD edits and accepts a fresh selection without reload', async t => {
    const {dom,ctx,save,recover,writes,modelOnly} = mmdMotionFixture(t);
    let name = 'A';
    ctx.getMmdSettingsUid = role => role === 'A' ? 'uid-a' : 'uid-b';
    await startUnnamedMmdPage(ctx, () => ({success:true,lanlan_name:name}));
    const choose = () => ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
    choose();
    recover();
    name = 'B';
    ctx.characterName = await ctx.getCharacterName();
    await assert.rejects(save(), /checkBinding/);
    assert.equal(writes.length,0);
    assert.equal(ctx.window._modelManagerCharacterName,'B');
    choose();
    assert.deepEqual(await save(),{...modelOnly,mmd_animation:'old.vmd'});
});

test('page_config switching away from a loaded card requires a fresh MMD selection', async t => {
    const {dom,ctx,save,recover,writes,modelOnly} = mmdMotionFixture(t);
    let name = 'A';
    await startUnnamedMmdPage(ctx, () => ({success:true,lanlan_name:name}));
    ctx.window._modelManagerLoadedOwner = {name:'A',uid:'uid-a'};
    ctx.mmdIdleOwner = null;
    const choose = () => ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
    choose();
    recover();
    name = 'B';
    ctx.characterName = await ctx.getCharacterName();
    await assert.rejects(save(), /checkBinding/);
    assert.equal(writes.length,0);
    choose();
    assert.deepEqual(await save(),{...modelOnly,mmd_animation:'old.vmd'});
});

test('late page_config bridge lookup keeps the newly selected character', async () => {
    let finish;
    const ctx = {window:{},rememberModelManagerCharacterNameFallback(){},
        RequestHelper:{fetchJson:()=>new Promise(resolve=>{finish=resolve;})}};
    vm.runInNewContext(bridge.slice(bridge.indexOf('async function resolveModelManagerCharacterName('),
        bridge.indexOf('async function notifyMainPageModelReload(')),ctx);
    const pending = ctx.resolveModelManagerCharacterName();
    ctx.window._modelManagerCharacterName = 'B';
    finish({success:true,lanlan_name:'A'});
    assert.equal(await pending,'B');
    assert.equal(ctx.window._modelManagerCharacterName,'B');
});

test('out-of-order page_config responses cannot roll back the current MMD edit owner', async t => {
    const {ctx} = mmdMotionFixture(t);
    let finish;
    const loading = startUnnamedMmdPage(ctx, () => new Promise(resolve=>{finish=resolve;}));
    ctx.RequestHelper.fetchJson = async url => {
        assert.equal(url,'/api/config/page_config');
        return {success:true,lanlan_name:'B'};
    };
    assert.equal(await ctx.getCharacterName(),'B');
    const owner = ctx.captureMmdEditOwner();
    finish({success:true,lanlan_name:'A'});
    await loading;
    assert.equal(ctx.window._modelManagerCharacterName,'B');
    assert.equal(ctx.captureMmdEditOwner(),owner);
});

for (const generation of ['characterRevision','userModelSelectionGeneration']) {
    test('page_config ignores an old ' + generation + ' even with unchanged URL', async t => {
        const {ctx} = mmdMotionFixture(t);
        let finish;
        const loading = startUnnamedMmdPage(ctx, () => new Promise(resolve=>{finish=resolve;}));
        ctx[generation]++;
        finish({success:true,lanlan_name:'A'});
        await loading;
        assert.equal(ctx.window._modelManagerCharacterName,'');
    });
}

test('late page_config does not replace a newly selected MMD character', async t => {
    const {ctx} = mmdMotionFixture(t);
    let finish;
    const loading = startUnnamedMmdPage(ctx, () => new Promise(resolve=>{finish=resolve;}));
    ctx.characterRevision++;
    ctx.window.location.search = '?lanlan_name=C';
    ctx.window._modelManagerCharacterName = 'C';
    finish({success:true,lanlan_name:'B'});
    await loading;
    assert.equal(ctx.window._modelManagerCharacterName,'C');
    assert.equal(ctx.captureMmdEditOwner().name,'C');
});

test('manual MMD preview retries unowned edits without saving catalog defaults or crossing cards', async t => {
    const {dom,document,ctx,save,modelOnly,target,writes,recover} = mmdMotionFixture(t);
    delete ctx.window._modelManagerLoadedOwner;
    assert.equal(await ctx.loadMmdIdleAnimationOptions(),true);
    await ctx.restoreMmdIdleAnimation();
    ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
    assert.equal(ctx.window.hasUnsavedChanges,true);
    await assert.rejects(save(), /unavailable/);
    assert.equal(writes.length,0);
    recover();
    assert.deepEqual(await save(),{...modelOnly,mmd_animation:'old.vmd'});
    assert.equal(ctx.window._modelManagerLoadedOwner,undefined);
    document.querySelector('input').click();
    target.character_uid='replacement';
    await assert.rejects(save(), /saveModelSettingsFailed/);
    target.character_uid='uid-b';
    ctx.isCurrentPreview=()=>false;
    await assert.rejects(save(), /saveModelSettingsFailed/);
    assert.equal(writes.length,1);
    ctx.isCurrentPreview=()=>true;
    assert.deepEqual(await save(),{...modelOnly,mmd_animation:'old.vmd',mmd_idle_animation:[]});
});

test('manual idle edits require reselection after discovering a UID and pin it across edits', async t => {
    const {document,ctx,save,modelOnly,target,writes,recover} = mmdMotionFixture(t);
    delete ctx.window._modelManagerLoadedOwner;
    ctx.getMmdSettingsUid=()=>null;
    await ctx.loadMmdIdleAnimationOptions();
    document.querySelector('input').click();
    recover();
    await assert.rejects(save(), /checkBinding/);
    assert.equal(writes.length,0);
    document.querySelector('input').click();
    document.querySelector('input').click();
    assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:[]});
    target.character_uid='replacement';
    document.querySelector('input').click();
    await assert.rejects(save(), /checkBinding/);
    ctx.window.wardrobeCardUid=()=>target.character_uid;
    document.querySelector('input').click();
    await assert.rejects(save(), /checkBinding/);
    assert.equal(writes.length,1);
});

test('manual VMD reselection keeps the original card until a character switch', async t => {
    const {dom,ctx,save,modelOnly,target,writes,recover} = mmdMotionFixture(t);
    delete ctx.window._modelManagerLoadedOwner;
    ctx.getMmdSettingsUid=()=>null;
    ctx.window.wardrobeCardUid=()=>target.character_uid;
    const select = () => ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
    recover();
    select();
    assert.deepEqual(await save(),{...modelOnly,mmd_animation:'old.vmd'});
    target.character_uid='replacement';
    ctx.mmdAnimationSelect.value='_no_motion_';
    select();
    await assert.rejects(save(), /checkBinding/);
    assert.equal(writes.length,1);
    ctx.characterRevision++;
    select();
    assert.deepEqual(await save(),{mmd:'cat.pmx',expected_character_uid:'replacement',mmd_animation:''});
});

test('manual legacy MMD edits require the exact active binding and cannot follow an assigned UID', async t => {
    const {dom,ctx,save,target,writes,recover} = mmdMotionFixture(t);
    delete ctx.window._modelManagerLoadedOwner;
    ctx.getMmdSettingsUid=()=>null;
    delete target.character_uid;
    Object.assign(target,{model_type:'live3d',live3d_sub_type:'vrm',mmd:'cat.pmx'});
    const select = () => ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
    recover();
    select();
    await assert.rejects(save(), /checkBinding/);
    target.live3d_sub_type='mmd';
    target.mmd='other/cat.pmx';
    await assert.rejects(save(), /checkBinding/);
    target.mmd='cat.pmx';
    assert.deepEqual(await save(),{mmd:'cat.pmx',expected_character_uid:null,mmd_animation:'old.vmd'});
    target.character_uid='replacement';
    ctx.window.wardrobeCardUid=()=>target.character_uid;
    select();
    await assert.rejects(save(), /checkBinding/);
    assert.equal(writes.length,1);
});

test('restoring MMD keeps catalog defaults unless an empty list was explicitly saved', async t => {
    const {ctx,save,target,recover,modelOnly,restore} = mmdMotionFixture(t);
    Object.assign(target,{model_type:'live3d',live3d_sub_type:'mmd',mmd:'cat.pmx'});
    delete target.mmd_idle_animations;
    recover();
    const calls=[];
    ctx.isMmdIdlePlaying=true;
    ctx.window.mmdManager={currentModel:{},stopAnimation:()=>calls.push('stop')};
    ctx.startIdleRotation=(type,urls)=>calls.push([type,...urls]);
    assert.equal(await restore(),target);
    assert.deepEqual(calls,[['mmd','wait01.vmd']]);
    assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:['wait01.vmd']});
    target.mmd_idle_animation=[];
    assert.equal(await restore(),target);
    assert.equal(calls.at(-1),'stop');
    assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:[]});
});

function useVrmIdlePicker(t, ctx, catalog) {
    const {createRequire} = require('node:module');
    const {JSDOM} = createRequire(path.resolve(__dirname,'../../frontend/react-neko-chat/package.json'))('jsdom');
    const dom = new JSDOM('<div id="vrm-idle-animation-multiselect" data-type="vrm">'
        + '<div class="multiselect-header"></div><div class="idle-animation-options"></div></div>');
    t.after(()=>dom.window.close());
    const {document}=dom.window;
    const {createModelManagerIdleAnimationPicker}=require('../../static/js/model_manager/idle-animation-picker.js');
    vm.runInContext(section('function normalizeBundledVrmAnimationUrl(', 'async function loadVrmModelWithCatalogReset(')
        + section('function onIdleAnimationCheckboxChange(', '// 与 restoreVrmIdleAnimation 对偶'),ctx);
    Object.assign(ctx,{characterRevision:1,modelDisplaySwitchGeneration:1,userModelSelectionGeneration:0});
    Object.assign(ctx,createModelManagerIdleAnimationPicker({
        document, window:dom.window, t:ctx.t, normalizeBundledVrmAnimationUrl:ctx.normalizeBundledVrmAnimationUrl
    }),{document,captureVrmLightingSnapshot:()=>({}),startIdleRotation(){}});
    const fetch=ctx.RequestHelper.fetchJson;
    ctx.RequestHelper.fetchJson=async url=>url==='/api/model/vrm/animations'
        ? {success:true,animations:catalog} : fetch(url);
    return ()=>ctx.getSelectedIdleAnimations('vrm-idle-animation-multiselect');
}

for (const key of ['characterRevision','modelDisplaySwitchGeneration','userModelSelectionGeneration','manual edit','edit and revert']) {
    test('late VRM restore cannot add old options after a change to '+key,async t=>{
        const {ctx}=vrmReloadFixture();
        const current='/static/vrm/animation/wait01.vrma';
        const selected=useVrmIdlePicker(t,ctx,[current]);
        await ctx.loadIdleAnimationOptions();
        const pending=Promise.withResolvers(), started=Promise.withResolvers();
        ctx.getCharacterName=async()=>'A';
        ctx.RequestHelper.fetchJson=()=>{started.resolve();return pending.promise;};
        const stale=ctx.restoreVrmIdleAnimation();
        await started.promise;
        if (key==='manual edit' || key==='edit and revert') {
            const option=ctx.document.querySelector('input');
            option.click();
            if (key==='edit and revert') option.click();
        } else {
            ctx[key]++;
            ctx.getCharacterName=async()=>'B';
            ctx.RequestHelper.fetchJson=async()=>({猫娘:{B:{idle_animation:[current]}}});
            await ctx.restoreVrmIdleAnimation();
        }
        const expected=key==='manual edit'?[]:[current];
        assert.deepEqual(selected(),expected);
        pending.resolve({猫娘:{A:{idle_animation:['/user_vrm/animation/old.vrma']}}});
        await stale;
        assert.deepEqual(selected(),expected);
        assert.equal(ctx.document.querySelectorAll('input').length,1);
    });
}

for (const change of ['keep','clear','characterRevision','modelDisplaySwitchGeneration','userModelSelectionGeneration','owner']) {
    test('VRM catalog refresh preserves only current edits: '+change,async t=>{
        const {ctx}=vrmReloadFixture();
        const custom='/user_vrm/animation/custom.vrma', next='/static/vrm/animation/wait02.vrma';
        const selected=useVrmIdlePicker(t,ctx,[custom]);
        await ctx.loadIdleAnimationOptions();
        const pending=Promise.withResolvers();
        ctx.RequestHelper.fetchJson=()=>pending.promise;
        const refresh=ctx.loadIdleAnimationOptions();
        ctx.document.querySelector('input').click();
        if (change==='clear') ctx.document.querySelector('input').click();
        else if (change==='owner') vm.runInContext('vrmLightingOwner={}',ctx);
        else if (change!=='keep') ctx[change]++;
        pending.resolve({success:true,animations:[next]});
        assert.equal(await refresh,true);
        assert.deepEqual(selected(),change==='clear'?[]:change==='keep'?[custom]:[next]);
    });
}

test('VRM rotation checks only supported clips on loop and timer reads',async t=>{
    const {ctx}=vrmReloadFixture();
    const one='/user_vrm/animation/one.vrma', two='/user_vrm/animation/two.vrma';
    const selected=useVrmIdlePicker(t,ctx,[one,two]);
    await ctx.loadIdleAnimationOptions();
    const played=[];
    const timers=new Set();
    let loop;
    Object.assign(ctx.window,require('../../static/js/model_manager/idle-rotation.js'),{
        setTimeout(fn){timers.add(fn);return fn;},clearTimeout(fn){timers.delete(fn);}
    });
    Object.assign(ctx,{
        currentModelType:'live3d', currentLive3dSubType:'vrm', materialFade:{restore(){},fadeAlpha(){}},
        vrmManager:{currentModel:{},animation:{vrmaMixer:{
            addEventListener(_,fn){loop=fn;},removeEventListener(){loop=null;}
        }},async playVRMAAnimation(url){played.push(url);return true;}}
    });
    const rotation=vm.runInContext('(()=>{'+section('const { startIdleRotation, stopIdleRotation } =', '    const {')
        +'return {startIdleRotation,stopIdleRotation};})()',ctx);
    rotation.startIdleRotation('vrm',ctx.applyVrmIdleSelection([one,'old.vrma']));
    await new Promise(setImmediate);
    assert.deepEqual(selected(),[one,'old.vrma']);
    assert.equal(timers.size,0);
    loop({});
    await new Promise(setImmediate);
    assert.deepEqual(played,[one]);
    ctx.applyVrmIdleSelection([one,two,'old.vrma']);
    rotation.startIdleRotation('vrm',[one]);
    await new Promise(setImmediate);
    assert.equal(timers.size,1);
    const [tick]=timers;
    tick();
    await new Promise(setImmediate);
    assert.deepEqual(played,[one,one,two]);
    rotation.stopIdleRotation('vrm');
});

test('unsupported legacy VRM idle paths cannot block model or lighting writes',async t=>{
    const fixture=vrmReloadFixture();
    fixture.failed=false;
    const {ctx,target}=fixture;
    const valid='/user_vrm/animation/valid.vrma';
    const invalid=['old.vrma','/static/vrm/animation/../bad.vrma','/user_vrm/animation/http://bad'];
    const selected=useVrmIdlePicker(t,ctx,[valid]);
    target.idle_animation=[valid,...invalid];
    const writes=[];
    const savedControls={};
    const played=[];
    Object.assign(ctx,{
        linkedTarget:null,linkedUid:null,modelName:'b.vrm',characterName:'B',positionPath:'',
        checkedUid:undefined, savingModelType:'live3d',effectiveLive3dSubType:'vrm',isCurrentPreview:()=>true,
        createModelSaveResult:(status,message,details)=>({status,message,details}),
        captureSettingsSnapshot:()=>({idleAnimation:JSON.stringify(selected())}),
        startIdleRotation:(_,urls)=>played.push(Array.from(urls))
    });
    ctx.document.body.insertAdjacentHTML('beforeend','<input id="ambient-light-slider" value="0.6"><input id="main-light-slider" value="1.5">');
    assert.equal(await ctx.loadCharacterLighting({restore:true,restoreOwner:{name:'B',uid:'uid-b',savedControls}}),target);
    ctx.window._savedModelSnapshot=null; // early slider edit before the first page snapshot
    ctx.RequestHelper.fetchJson=async (url,opts)=>{
        writes.push([url,JSON.parse(opts.body)]);
        return {success:true,saved_appearance:{uid:'uid-b',kind:'vrm',fields:{model_path:'b.vrm'}}};
    };
    const save=section('// An unavailable catalog is not', 'if (error?.writeUnconfirmed)').split('} catch (error) {')[0];
    const submit=()=>{
        ctx.modelData={vrm:'b.vrm',idle_animation:selected()};
        return vm.runInContext('(async()=>{'+save+'})()',ctx);
    };
    const saved=await submit();
    assert.equal(saved.status,'ok');
    assert.equal(saved.details.savedAppearance.fields.lighting.ambient,0.6);
    assert.deepEqual(writes[0][1],{vrm:'b.vrm',expected_character_uid:'uid-b'});
    assert.equal(writes[1][1].lighting.ambient,0.6);
    assert.deepEqual(played,[[valid]]);
    assert.match(ctx.document.querySelector('.multiselect-header').textContent,/invalid_path/);
    const inputs=ctx.document.querySelectorAll('.idle-animation-options input');
    inputs[1].click();
    const changed=await submit();
    assert.equal(changed.status,'partial');
    assert.equal(changed.details.idleDraftSkipped,true);
    assert.equal('idle_animation' in writes[2][1],false);
    inputs[2].click();
    inputs[3].click();
    assert.equal((await submit()).status,'ok');
    assert.deepEqual(writes[4][1].idle_animation,[valid]);
    inputs[0].click();
    assert.equal((await submit()).status,'ok');
    assert.deepEqual(writes[6][1].idle_animation,[]);
});

test('VRM picker preserves absent clips and resolves legacy paths for playback and save',async t=>{
    const fixture=vrmReloadFixture();
    fixture.failed=false;
    const {ctx,target}=fixture;
    const legacy='/static/vrm/animation/wait01.vrma', compressed=legacy+'.gz';
    const missing='/user_vrm/animation/custom.vrma';
    const catalog=[compressed];
    const selected=useVrmIdlePicker(t,ctx,catalog);
    const savedControls={};
    let playing;
    ctx.startIdleRotation=(_,urls)=>{playing=Array.from(urls);};
    ctx.stopIdleRotation=()=>{playing=[];};
    const restore=()=>ctx.loadCharacterLighting({restore:true,restoreOwner:{name:'B',uid:'uid-b',savedControls}});
    target.idle_animation=[legacy,missing];
    assert.equal(await restore(),target);
    assert.deepEqual(selected(),[compressed,missing]);
    assert.deepEqual(playing,selected());
    assert.equal(savedControls.idleAnimation,JSON.stringify(selected()));
    const payload=()=>vm.runInContext('(()=>{const modelData={};'+
        section("const vrmIdleUrls = getSelectedIdleAnimations(", '// The selected catalog row').split('}')[0]
        +'return modelData.idle_animation;})()',ctx);
    assert.deepEqual(payload(),[compressed,missing]);
    ctx.document.querySelectorAll('input')[1].click();
    assert.deepEqual(playing,[compressed]);
    assert.deepEqual(payload(),[compressed]);
    catalog.length=0;
    await ctx.loadIdleAnimationOptions();
    await ctx.restoreVrmIdleAnimation();
    assert.deepEqual(selected(),[legacy,missing]);
    assert.equal(ctx.document.querySelectorAll('.multiselect-item').length,2);
    for (const input of ctx.document.querySelectorAll('input')) input.click();
    assert.deepEqual(payload(),[]);
    assert.deepEqual(playing,[]);
    target.idle_animation=[];
    await restore();
    assert.equal(ctx.document.querySelectorAll('input').length,0);
    assert.equal(savedControls.idleAnimation,'[]');
});

test('restoring VRM uses the fresh default selection only for a missing idle list', async () => {
    const fixture=vrmReloadFixture();
    fixture.failed=false;
    const {ctx,target}=fixture;
    const calls=[];
    ctx.getSelectedIdleAnimations=()=>['wait02.vrma'];
    ctx.startIdleRotation=(type,urls)=>calls.push([type,...urls]);
    ctx.stopIdleRotation=type=>calls.push(type);
    assert.equal(await ctx.loadCharacterLighting({restore:true}),target);
    target.idle_animation=[];
    assert.equal(await ctx.loadCharacterLighting({restore:true}),target);
    assert.deepEqual(calls,[['vrm','wait02.vrma'],'vrm']);
});

for (const mode of ['bootstrap','manual','catalog unavailable','clear selection']) {
    test('empty VRM idle selection stops only idle playback: '+mode, async()=>{
        const fixture = vrmReloadFixture();
        fixture.failed = false;
        const {ctx,target} = fixture;
        const action = {};
        const calls = [];
        const manual = mode==='manual';
        target.idle_animation = [];
        Object.assign(ctx,{
            isVrmAnimationPlaying:manual,
            vrmManager:{
                animation:{isIdleAnimation:!manual,currentAction:action},
                cancelIdleAnimationRetry(){calls.push('cancel');},
                stopVRMAAnimation(options){
                    assert.equal(options.expectedAction,action);
                    assert.equal(options.preservePending,true);
                    calls.push('stop');
                }
            },
            updateVRMAnimationPlayButtonIcon(){calls.push('refresh');},
            stopIdleRotation(type){calls.push(type);},
            loadIdleAnimationOptions:async()=>mode!=='catalog unavailable'
        });
        if (mode==='clear selection') {
            vm.runInContext(section('function onIdleAnimationCheckboxChange(', 'async function loadIdleAnimationOptions()'),ctx);
            ctx.onIdleAnimationCheckboxChange('vrm');
        } else {
            const result = await ctx.loadCharacterLighting({restore:true});
            assert.equal(result,mode==='catalog unavailable'?false:target);
        }
        assert.deepEqual(calls,manual?['vrm','cancel']:['vrm','cancel','stop','refresh']);
        assert.equal(ctx.isVrmAnimationPlaying,manual);
    });
}

function vrmBootstrapFixture() {
    const managerSource = fs.readFileSync(path.join(__dirname,'../../static/vrm/vrm-manager.js'),'utf8');
    const timers = new Set();
    const window = {addEventListener(){},dispatchEvent(){}};
    vm.runInNewContext(managerSource,{window,CustomEvent,requestAnimationFrame(){},
        setTimeout(fn){timers.add(fn);return fn;},clearTimeout(fn){timers.delete(fn);}
    });
    const manager = Object.create(window.VRMManager.prototype);
    const model = {vrm:{scene:{updateMatrixWorld(){}}}};
    Object.assign(manager,{
        _activeLoadToken:1,_animationFrameId:1,scene:{},camera:{},renderer:{},
        _initModules(){},_disposeShadowResources(){},loadPhysicsProfile:async()=>true,
        _waitForSceneStability:async()=>true,core:{loadModel:async()=>model},
        currentModel:model,animation:{}
    });
    function tick(){
        assert.equal(timers.size,1);
        const [attempt] = timers;
        timers.delete(attempt);
        return attempt();
    }
    return {manager,timers,tick};
}

for (const stage of ['model','clip']) {
    test('clearing VRM idle during '+stage+' loading cancels bootstrap and keeps the empty selection',async()=>{
        const {manager,timers} = vrmBootstrapFixture();
        const fixture = vrmReloadFixture();
        fixture.failed = false;
        const {ctx,target} = fixture;
        target.idle_animation = ['saved.vrma'];
        const started = Promise.withResolvers(), pending = Promise.withResolvers();
        const played = [];
        manager.animation.playVRMAAnimation = async (_,opts)=>{
            if (!opts.isIdle) { played.push('manual'); return true; }
            started.resolve();
            await pending.promise;
            if (opts.shouldStart && !opts.shouldStart()) return false;
            played.push('idle');
            return true;
        };
        ctx.vrmManager = manager;
        ctx.vrmAdmittedSelectionLoad = ctx.selectionJob;
        ctx.startIdleRotation = ()=>played.push('rotation');
        let picked;
        ctx.setSelectedIdleAnimations = (_,urls)=>{picked=Array.from(urls);};
        vm.runInContext(section('function onIdleAnimationCheckboxChange(', 'async function loadIdleAnimationOptions()'),ctx);
        const load = manager._loadModelInternal('test.vrm',{addShadow:false},1);
        if (stage==='clip') await started.promise;
        ctx.onIdleAnimationCheckboxChange('vrm');
        pending.resolve();
        await load;
        assert.deepEqual(played,[]);
        assert.equal(timers.size,0);
        assert.equal(await fixture.reload(),true);
        assert.deepEqual(picked,[]);
        await manager.playVRMAAnimation('manual.vrma',{isIdle:false});
        assert.deepEqual(played,['manual']);
    });
}

for (const success of [true,false]) {
    test('VRM recovery yields to pending manual playback, success='+success,async()=>{
        const {manager,timers,tick} = vrmBootstrapFixture();
        const motion = Promise.withResolvers(), first = Promise.withResolvers();
        let attempts = 0;
        manager.animation.playVRMAAnimation = async (_,opts)=>{
            if (opts.isIdle) return ++attempts===1 ? first.promise : true;
            await motion.promise;
            if (!success) throw new Error('bad manual clip');
            manager.animation.currentAction = {isRunning:()=>true};
            manager.animation.vrmaIsPlaying = true;
            return true;
        };
        manager._scheduleIdleAnimationRetry(1,'wait03');
        const interrupted = tick();
        const manual = manager.playVRMAAnimation('manual.vrma',{isIdle:false});
        first.resolve(false);
        await interrupted;
        await tick();
        // More than 20 half-second intervals may elapse before parsing finishes.
        for (let i=0;i<25 && timers.size;i++) await tick();
        assert.equal(attempts,1);
        assert.equal(timers.size,0);
        motion.resolve();
        if (success) await manual;
        else await assert.rejects(manual,/bad manual clip/);
        await tick();
        assert.equal(attempts,success?1:2);
        assert.equal(timers.size,0);
    });
}

test('VRM recovery waits for the latest clip and respects cancellation while paused',async()=>{
    for (const reason of ['cancel','dispose','replace','retry']) {
        const {manager,timers,tick} = vrmBootstrapFixture();
        const older=Promise.withResolvers(), newer=Promise.withResolvers();
        let attempts=0;
        manager.animation.playVRMAAnimation = async (url,opts)=>{
            if (opts.isIdle) { attempts++; return false; }
            return url==='older' ? older.promise : newer.promise;
        };
        manager._scheduleIdleAnimationRetry(1,'wait03');
        const first=manager.playVRMAAnimation('older',{});
        await tick();
        assert.equal(timers.size,0);
        const second=manager.playVRMAAnimation('newer',{});
        older.resolve(false);
        await first;
        assert.equal(timers.size,0);
        if (reason==='cancel') manager.cancelIdleAnimationRetry();
        if (reason==='dispose') manager._isDisposed=true;
        if (reason==='replace') manager._activeLoadToken++;
        newer.resolve(false);
        await second;
        if (reason==='retry') {
            for(let i=0;i<20;i++) await tick();
            assert.equal(attempts,20);
        }
        assert.equal(timers.size,0);
    }
});

test('a cancelled VRM bootstrap retry cannot start or reschedule after a pending load', async()=>{
    const {manager,timers} = vrmBootstrapFixture();
    const pending = Promise.withResolvers();
    let shouldStart;
    Object.assign(manager,{
        _isLoadTokenActive:()=>true,currentModel:{vrm:{}},animation:{},
        playVRMAAnimation(_,opts){shouldStart=opts.shouldStart;return pending.promise;}
    });
    manager._scheduleIdleAnimationRetry(1,'wait03');
    manager.cancelIdleAnimationRetry();
    assert.equal(timers.size,0);
    manager._scheduleIdleAnimationRetry(1,'wait03');
    const [attempt] = timers;
    timers.delete(attempt);
    const loading = attempt();
    assert.equal(shouldStart(),true);
    manager.cancelIdleAnimationRetry();
    assert.equal(shouldStart(),false);
    pending.reject(new Error('late failure'));
    await loading;
    assert.equal(timers.size,0);
});

function restoreRosterFixture() {
    const src=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
    const old={character_uid:'uid-a',live2d:'X'};
    const next={A:{...old,live2d:'Y'},B:{character_uid:'uid-b',live2d:'B'}};
    const loads=[], warnings=[];
    const ctx={URLSearchParams,CustomEvent,console,location:{search:'?lanlan_name=A'},
        target:'A', switching:false, roster:{A:old}, pendingTransfer:null,
        groups:[{}], groupKey:name=>name,groupSnapshot:{key:'A'},loadGroups(){throw Error('wrong groups');},
        RequestHelper:{fetchJson:async()=>({猫娘:next})},deferredPreview:null,
        tr:key=>key,window:{dispatchEvent:event=>warnings.push(event.detail)},
        sync(){},list:{querySelector(){}},reveal(){},updateArrows(){},
        selectCharacter:async (name,uid)=>{loads.push([name,uid]);return false;}};
    vm.runInNewContext(src.slice(src.indexOf('let portraitGeneration ='),src.indexOf('function translateWardrobe()')),ctx);
    return {ctx,next,loads,warnings};
}

for (const background of [false,true]) {
    test('same UID restore checks the actual model on '+(background?'background refresh':'card close'),async()=>{
        const {ctx,next,loads,warnings}=restoreRosterFixture();
        if (background) await ctx.refreshBindings();
        else await ctx.characters('',new Set(['A','B']),true);
        assert.deepEqual(loads,[['A','uid-a']]);
        assert.equal(ctx.roster.A.live2d,'X');
        assert.equal(ctx.roster.B,next.B);
        let prompts=0;
        ctx.window.confirmWardrobeOverwrite=async()=>++prompts===2;
        assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),false);
        assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),true);
        assert.equal(await ctx.window.wardrobeCheckSaveTarget('B'),false);
        next.A.character_uid='new';
        assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),false);
        assert.equal(prompts,2);
        assert.equal(warnings.length,2);
    });
}

for (const newer of [false,true]) {
    test('save reveals a namesake unless superseded by a newer roster, newer='+newer,async()=>{
        const {ctx,next,warnings}=restoreRosterFixture();
        const read=Promise.withResolvers();
        const fetch=ctx.RequestHelper.fetchJson;
        ctx.RequestHelper.fetchJson=()=>read.promise;
        const saving=ctx.window.wardrobeCheckSaveTarget('A');
        if (newer) {
            ctx.RequestHelper.fetchJson=fetch;
            next.A.character_uid='latest';
            await ctx.refreshOtherCards();
        }
        read.resolve({猫娘:{A:{character_uid:'replacement'}}});
        assert.equal(await saving,false);
        assert.equal(ctx.roster.A.character_uid,'uid-a');
        assert.deepEqual(warnings,['bindingChangedRetry']);
        assert.equal(vm.runInNewContext('replacementPortraits.get(roster)?.uid',ctx),newer?'latest':'replacement');
    });
}

test('a delayed background roster read follows the confirmed link without replacing the draft',async()=>{
    const {ctx,next,loads}=restoreRosterFixture();
    const read=Promise.withResolvers();
    const original=ctx.RequestHelper.fetchJson;
    ctx.RequestHelper.fetchJson=()=>read.promise;
    const pending=ctx.refreshBindings();
    ctx.target='B';
    ctx.location.search='?lanlan_name=B';
    ctx.groupSnapshot={key:'B'};
    ctx.roster.B=next.B;
    const draft=ctx.pendingTransfer={destination:ctx.groupSnapshot};
    ctx.RequestHelper.fetchJson=original;
    read.resolve({猫娘:{A:{live2d:'old'}}});
    await pending;
    assert.equal(ctx.target,'B');
    assert.equal(ctx.pendingTransfer,draft);
    assert.equal(ctx.roster.B,next.B);
    assert.deepEqual(loads,[]);
});

test('refreshing stale portraits updates other UIDs but never acknowledges a replacement preview',async()=>{
    const {ctx,next}=restoreRosterFixture();
    ctx.roster.B={character_uid:'removed'};
    await ctx.refreshOtherCards();
    assert.equal(ctx.roster.B.character_uid,'uid-b');
    assert.equal(ctx.roster.A.live2d,'X');
    next.A.character_uid='replacement';
    await ctx.refreshBindings({afterSave:true});
    assert.equal(ctx.roster.A.character_uid,'uid-a');
    assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),false);
});

for (const concurrent of [false,true]) {
    test('saving during a slider edit acknowledges only the submitted lighting, concurrent='+concurrent,async()=>{
        const {ctx,next}=restoreRosterFixture();
        const save=section('// Slider edits during the request','if (modelFullySaved && saveContextStillCurrent)');
        const card=ambient=>({character_uid:'uid-a',model_type:'live3d',lighting:{ambient},
            _reserved:{avatar:{model_type:'live3d',live3d_sub_type:'vrm',vrm:{model_path:'a.vrm',lighting:{ambient}}}}});
        ctx.roster.A=card(0.5);
        next.A=card(concurrent ? 1.5 : 1);
        const savedAppearance={uid:'uid-a',kind:'vrm',fields:{model_path:'a.vrm',lighting:{ambient:1}}};
        Object.assign(ctx,{saveContextStillCurrent:false,modelFullySaved:true,bindingOnly:false,saveTarget:{},
            restoreOnly:false,linkedTarget:null,isCurrentPreview:()=>true,saveContext:{characterName:'A'},
            modelSaveResult:{details:{characterName:'A',savedAppearance}}});
        let prompts=0;
        Object.assign(ctx.window,{hasUnsavedChanges:true,_modelManagerCharacterName:'A',
            confirmWardrobeOverwrite:async()=>{prompts++;return false;},refreshWardrobeBindings:ctx.refreshBindings});
        const refresh=()=>vm.runInNewContext('(async()=>{'+save+'})()',ctx);
        await refresh();
        assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),!concurrent);
        assert.equal(prompts,Number(concurrent));
        assert.equal(ctx.window.hasUnsavedChanges,true);
        assert.equal(ctx.roster.A._reserved.avatar.vrm.lighting.ambient,1);
        ctx.isCurrentPreview=()=>false;
        ctx.modelSaveResult.details.savedAppearance=null;
        await refresh();
        assert.equal(ctx.roster.A._reserved.avatar.vrm.lighting.ambient,1);
    });
}

test('a same-UID rebind after saving Y keeps Y as the comparison for Z',async()=>{
    const {ctx,next}=restoreRosterFixture();
    const card=path=>({_reserved:{character_uid:'uid-a',avatar:{model_type:'live2d',
        live2d:{model_path:path},asset_source_id:''}}});
    ctx.roster.A=card('X');
    next.A=card('Z');
    const savedAppearance={uid:'uid-a',kind:'live2d',fields:{model_path:'Y'},asset_source_id:''};
    await ctx.refreshBindings({afterSave:true,submission:{characterName:'A',savedAppearance}});
    assert.equal(ctx.roster.A._reserved.avatar.live2d.model_path,'Y');
    assert.equal(ctx.roster.B,next.B);
    ctx.window.confirmWardrobeOverwrite=async()=>false;
    assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),false);
    next.A=card('Y');
    assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),true);
});

test('a save receipt never acknowledges the wrong card or a later change to omitted settings',async()=>{
    const {ctx,next}=restoreRosterFixture();
    const card=idle=>({_reserved:{character_uid:'uid-a',avatar:{model_type:'live2d',
        live2d:{model_path:'new',idle_animation:idle},asset_source_id:''}},live2d_idle_animation:idle});
    ctx.roster.A=card('wait');
    next.A=card('wave');
    const savedAppearance={uid:'wrong',kind:'live2d',fields:{model_path:'wrong'},asset_source_id:''};
    const save=()=>ctx.refreshBindings({afterSave:true,submission:{characterName:'A',savedAppearance}});
    await save();
    assert.equal(ctx.roster.A._reserved.avatar.live2d.model_path,'new');
    savedAppearance.uid='uid-a';
    savedAppearance.fields.model_path='new';
    await save();
    assert.equal(ctx.roster.A.live2d_idle_animation,'wait');
    ctx.window.confirmWardrobeOverwrite=async()=>false;
    assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),false);
    savedAppearance.fields.idle_animation='wave';
    await save();
    assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),true);
});

for (const renamed of [false,true]) {
    test('cancelling a switch after '+(renamed?'rename':'deletion')+' keeps the draft linkable',async()=>{
        const {ctx}=await stageCollectionLink([],false,'live2d','uid-b',true,'uid-a',async(ctx,src,group)=>{
            const next={B:{character_uid:'uid-b'}};
            if (renamed) next.A2={character_uid:'uid-a'};
            const errors=[];
            Object.assign(ctx,{URLSearchParams,CustomEvent,location:{search:'?lanlan_name=A'},activeGroup:group,
                selector:()=>({disabled:false}),selectCharacter:async()=>false,tr:key=>key});
            ctx.RequestHelper.fetchJson=async()=>({猫娘:next});
            ctx.window.dispatchEvent=e=>errors.push(e.detail);
            vm.runInNewContext(src.slice(src.indexOf('let portraitGeneration ='),src.indexOf('function translateWardrobe()'))
                +src.slice(src.indexOf('window.wardrobeCanSave ='),src.indexOf('function openCards(')),ctx);
            await ctx.characters(renamed?'A2':'B',new Set(['A','B']),true);
            assert.deepEqual(Object.keys(ctx.roster),Object.keys(next));
            assert.equal(ctx.groupKey('A'),ctx.groupSnapshot.key);
            assert.equal(await ctx.window.wardrobeCanSave('live2d'),true);
            assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),false);
            assert.deepEqual(errors,['bindingChangedRetry']);
        });
        assert.equal(ctx.target,'B');
        assert.equal(ctx.activeGroup.keys.includes('skin'),true);
    });
}

test('relinking a draft to the renamed card never cleans up the same UID partition',async()=>{
    const {ctx,data}=await stageCollectionLink([],false,'live2d','uid-b',true,'uid-a',async(ctx,src)=>{
        vm.runInNewContext(src.slice(src.indexOf('let portraitGeneration ='),src.indexOf('function translateWardrobe()')),ctx);
        ctx.mergeRosterKeepingPreview({A2:ctx.roster.A,B:ctx.roster.B});
        return 'A2';
    });
    const result={};
    assert.equal(ctx.window.commitWardrobeTransfer('A2','uid-a',result),true);
    assert.equal(result.finishSource,undefined);
    assert.equal(JSON.parse(data.get(ctx.groupKey('A2')))[0].card,'A2');
});

for (const phase of ['read','confirm']) {
    test('same appearance refresh during save preserves the '+phase+' step',async()=>{
        const {ctx,next,warnings}=restoreRosterFixture();
        const initial=ctx.roster.A;
        let prompts=0;
        const refresh=()=>{ctx.roster.A={...initial,description:'updated'};};
        ctx.window.confirmWardrobeOverwrite=async()=>{
            prompts++;
            if (phase==='confirm') refresh();
            return true;
        };
        const attempt={};
        const check=ctx.window.wardrobeCheckSaveTarget('A',attempt);
        if (phase==='read') refresh();
        assert.equal(await check,true);
        const submission={characterName:'A',savedAppearance:{kind:'live2d',uid:'uid-a',fields:{model_path:'Y'}}};
        await ctx.refreshBindings({afterSave:true,submission,confirmed:attempt.confirmed});
        assert.equal(warnings.length,0);
        assert.equal(prompts,1);
        assert.equal(ctx.roster.A.character_uid,next.A.character_uid);
    });
}

for (const mode of ['live2d','pngtuber','vrm','mmd']) {
    for (const uid of ['uid-a',null]) {
        test('save button pins the checked owner through overwrite confirmation: '+mode+', uid='+uid,async()=>{
            const {ctx,next}=restoreRosterFixture();
            ctx.roster.A.character_uid=next.A.character_uid=uid;
            ctx.window.confirmWardrobeOverwrite=async()=>{
                next.A={character_uid:'replacement',live2d:'untouched'};
                return true;
            };
            ctx.window.live2dManager={saveUserPreferences:async()=>true};
            const type=['vrm','mmd'].includes(mode)?'live3d':mode;
            const subType=type==='live3d'?mode:'';
            const path=({vrm:'/user_vrm/models/hero.vrm',mmd:'/user_mmd/models/cat.pmx'})[mode];
            const writes=[];
            let click;
            // Simulate a manual selection after the initial 3D model failed to load (no loaded owner).
            const save={
                window:ctx.window,document:{getElementById:()=>null},linkedTarget:null,
                console:{log(){},warn(){},error(_,e){if (e?.name==='ReferenceError'||e?.name==='TypeError') throw e;}},
                currentModelType:type,currentLive3dSubType:subType,currentModelFiles:{},
                currentModelInfo:{type:mode,name:'old',path,pngtuber:{idle_image:'cat.png'}},
                modelSelect:null,mergePNGTuberConfigForSave:(_,config)=>({...config}),
                vrmModelSelect:{value:path,options:[]},vrmAnimationSelect:null,mmdAnimationSelect:null,
                getSelectedIdleAnimations:()=>[],getMmdSettingsUid:()=>null,mmdMotionSelection:null,mmdIdleOwner:null,
                live2dModel:{scale:{}},live2DPreferencePath:()=>'/first',live2dPreviewStillCurrent:()=>true,
                getCharacterName:async()=>'A',rememberModelManagerCharacterNameFallback(){},
                userModelSelectionGeneration:1,modelDisplaySwitchGeneration:1,live2dModelLoadGeneration:1,
                savePositionBtn:{disabled:false,addEventListener(_,fn){click=fn;}},savingInProgress:false,
                modelSaveBlocked:()=>false,optionalPNGTuberSelectionReadyToSave:()=>true,isVrmUploadPreview:()=>false,
                restorePendingParameterEditorSaveState:async()=>false,clearPendingParameterEditorSaveState(){},
                snapshotsEqual,captureSettingsSnapshot:()=>({}),modelSelectionChanged:()=>false,
                isModelManagerSaveContextCurrent:()=>true,
                captureModelManagerSaveContext:()=>({characterName:'A',modelType:type,live3dSubType:subType}),
                showStatus(){},showModelManagerToast(){},t:key=>key,recordModelManagerSave(){},notifyModelManagerCardSaved(){},
                RequestHelper:{fetchJson:async(url,request)=>{
                    const payload=JSON.parse(request.body);
                    writes.push({url,method:request.method,payload});
                    if ('expected_character_uid' in payload && payload.expected_character_uid!==next.A.character_uid) throw Error('409');
                    Object.assign(next.A,payload);
                    return {success:true};
                }}
            };
            vm.runInNewContext(section('function createModelSaveResult(', 'function optionalPNGTuberSelectionReadyToSave(')
                +section('async function saveModelToCharacter(', 'async function switchModelDisplay(')
                +section("savePositionBtn.addEventListener('click', async () => {",'// 情感配置伴生'),save);
            await click();
            assert.equal(writes.length,1);
            assert.equal(writes[0].method,'PUT');
            assert.equal(writes[0].url,'/api/characters/catgirl/l2d/A');
            assert.equal(writes[0].payload.expected_character_uid,uid);
            assert.deepEqual(next.A,{character_uid:'replacement',live2d:'untouched'});

            // The card can also be recreated between model load and the
            // roster refresh completing a switch. Both roster reads now
            // agree on the successor, but the controls still belong to A.
            ctx.window._modelManagerLoadedOwner={name:'A',uid};
            ctx.switching=true;
            await ctx.characters();
            ctx.switching=false;
            assert.equal(ctx.roster.A.character_uid,'replacement');
            await click();
            assert.equal(writes.length,1);
            // The reverse mismatch must also fail, including a null checked UID.
            ctx.window._modelManagerLoadedOwner={name:'A',uid:'replacement'};
            const conflict=await save.saveModelToCharacter(path || 'old',null,{
                characterName:'A',checkedUid:uid,isCurrentPreview:()=>true
            });
            assert.equal(conflict.status,'fail');
            assert.equal(conflict.details.error.message,'wardrobe.bindingChangedRetry');
            assert.equal(writes.length,1);
        });
    }
}

for (const uid of ['uid-a',null]) {
    test('stale idle selection cannot override the checked owner, uid='+uid,async()=>{
        const writes=[];
        const save={window:{},document:{getElementById:()=>null},console:{log(){},error(){}},showStatus(){},t:key=>key,
            currentModelType:'live2d',currentLive3dSubType:'',currentModelFiles:{},currentModelInfo:{name:'old'},linkedTarget:null,
            RequestHelper:{fetchJson:async()=>writes.push('unexpected')}};
        vm.runInNewContext(section('function createModelSaveResult(', 'function optionalPNGTuberSelectionReadyToSave(')
            +section('async function saveModelToCharacter(', 'async function switchModelDisplay('),save);
        const attempt={characterName:'A',checkedUid:uid,isCurrentPreview:()=>true};
        save.document.getElementById=id=>id==='motion-select'?{dataset:{idleOwnerUid:'replacement'}}:null;
        const conflict=await save.saveModelToCharacter('old',null,attempt);
        assert.equal(conflict.status,'fail');
        assert.equal(conflict.details.error.message,'wardrobe.bindingChangedRetry');
        assert.equal(writes.length,0);
    });
}

test('save reports a genuinely changed preview during confirmation',async()=>{
    const {ctx,warnings}=restoreRosterFixture();
    ctx.window.confirmWardrobeOverwrite=async()=>{ctx.roster.A={...ctx.roster.A,live2d:'Z'};return true;};
    assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),false);
    assert.deepEqual(warnings,['bindingChangedRetry']);
});

for (const mode of ['live2d','live3d','pngtuber']) {
    test('retained '+mode+' groups remain selectable separately from a namesake',()=>{
        const {ctx,next,loads}=restoreRosterFixture();
        const src=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
        const {window}=new (require('jsdom').JSDOM)('<div></div><section></section>');
        try {
            const options=['first','second'].map((key,index)=>({key,index,text:key,dataset:{modelName:key}}));
            const groups=[{name:'A',card:'A',keys:['first']},{name:'extra',keys:['second']}];
            const picker={selectedOptions:[options[0]],dispatchEvent:event=>{picker.group=event.detail.wardrobeGroup;}};
            const list=window.document.querySelector('section');
            Object.assign(ctx,{Image:window.Image,document:window.document,groups,activeGroup:groups[0],
                modelKey:o=>o.key,selector:()=>picker,family:()=>mode,artwork:new Set(),thumbnail:()=>null,
                panel:{querySelector:()=>window.document.querySelector('div')},list,catalog:()=>options,
                cardUid:name=>ctx.roster[name].character_uid,addRole:{},stripSignature:''});
            vm.runInNewContext(src.slice(src.indexOf('function chooseGroup('),src.indexOf('let portraitGeneration =')),ctx);
            ctx.mergeRosterKeepingPreview({});
            ctx.renderStrip(options);
            assert.equal(list.querySelector('[aria-pressed=true]').title,'first');
            assert.equal(list.querySelector('img'),null);
            next.A.character_uid='new';
            ctx.mergeRosterKeepingPreview(next);
            assert.equal(ctx.roster.A.character_uid,'uid-a');
            assert.deepEqual(Object.keys(ctx.roster),['B']);
            ctx.renderStrip(options);
            assert.equal(list.querySelector('[aria-pressed=true]').title,'first');
            assert.equal(list.querySelectorAll('img[src$="/A/card-face"]').length,1);
            const replacement=list.querySelector('[title=A]');
            Object.assign(ctx,{binding:name=>ctx.roster[name].live2d,picker:{options:[]},portraits:new Map(),artwork:new Set(['X'])});
            replacement.querySelector('img').onerror();
            assert.equal(replacement.textContent,'A');
            list.querySelector('[title=extra]').click();
            assert.equal(picker.group,groups[1]);
            assert.equal(picker.selectedIndex,1);
            assert.deepEqual(loads,[]);
            replacement.click();
            assert.deepEqual(loads,[['A','new']]);
        } finally { window.close(); }
    });
}

test('a save detecting a namesake leaves the requested card switch pending',async()=>{
    const {ctx,next,loads,warnings}=restoreRosterFixture();
    const read=Promise.withResolvers();
    ctx.RequestHelper.fetchJson=()=>read.promise;
    const closing=ctx.characters('B',new Set(['A','B']),true);
    next.A={character_uid:'replacement'};
    ctx.RequestHelper.fetchJson=async()=>({猫娘:next});
    assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),false);
    assert.deepEqual(warnings,['bindingChangedRetry']);
    // The older read still has A's previous UID. Cancelling the switch must
    // not remove the replacement just offered by the save check.
    read.resolve({猫娘:{A:ctx.roster.A,B:next.B}});
    await closing;
    assert.deepEqual(loads,[['B','uid-b']]);
    assert.equal(ctx.roster.A.character_uid,'uid-a');
    assert.equal(vm.runInNewContext('replacementPortraits.get(roster)?.uid',ctx),'replacement');
});

test('card manager selection blocks a new save until the requested switch finishes',async()=>{
    const {ctx,next,loads}=restoreRosterFixture();
    Object.assign(ctx,{savingInProgress:false,characterLoading:false,currentModelType:'live2d',isVrmUploadPreview:()=>false});
    vm.runInNewContext(section('function modelSaveBlocked()', 'function recordModelManagerSave('),ctx);
    const roster=Promise.withResolvers(), switchStarted=Promise.withResolvers(), switched=Promise.withResolvers();
    ctx.RequestHelper.fetchJson=()=>roster.promise;
    ctx.selectCharacter=async(...args)=>{
        if (ctx.savingInProgress) return;
        loads.push(args);
        switchStarted.resolve();
        return switched.promise;
    };
    const closing=ctx.characters('B',new Set(['A','B']),true);
    assert.equal(ctx.modelSaveBlocked(),true);
    roster.resolve({猫娘:next});
    await switchStarted.promise;
    assert.equal(ctx.modelSaveBlocked(),true);
    switched.resolve(true);
    await closing;
    assert.deepEqual(loads,[['B','uid-b']]);
    assert.equal(ctx.modelSaveBlocked(),false);
    ctx.RequestHelper.fetchJson=async()=>{throw Error('offline');};
    await assert.rejects(ctx.characters('B',null,true),/offline/);
    assert.equal(ctx.modelSaveBlocked(),false);
});

for (const saveFirst of [true,false]) {
    test('a save read started before page_config cannot replace a newer selection list, saveFirst='+saveFirst,async()=>{
        const {ctx,next,loads}=restoreRosterFixture();
        ctx.location.search='';
        const config=Promise.withResolvers(), saveRead=Promise.withResolvers(), selectionRead=Promise.withResolvers();
        let reads=0;
        ctx.RequestHelper.fetchJson=url=>url==='/api/config/page_config'?config.promise:
            (++reads===1?saveRead.promise:selectionRead.promise);
        const closing=ctx.characters('B',new Set(['A','B']),true);
        const saving=ctx.window.wardrobeCheckSaveTarget('A');
        const stale={猫娘:{A:{character_uid:'replacement'},B:{character_uid:'old-b'}}};
        if (saveFirst) {saveRead.resolve(stale);await saving;}
        config.resolve({lanlan_name:'A'});
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(reads,2);
        saveRead.resolve(stale);
        assert.equal(await saving,false);
        selectionRead.resolve({猫娘:next});
        await closing;
        assert.deepEqual(loads,[['B','uid-b']]);
    });
}

test('an ownerless draft can explicitly link a new namesake without adopting a stale picker choice',async t=>{
    const {ctx,data,group}=await stageCollectionLink([],false,'live2d','uid-b',true,null);
    const oldKey=ctx.groupKey('B'),result={};
    assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',result),true);
    const published=data.get(oldKey);
    assert.equal(result.finishSource(),true);
    ctx.RequestHelper.fetchJson=async()=>({猫娘:{}});
    assert.equal(await result.verifyCleanup(),false);
    assert.equal(result.reselectTarget,true);

    const src=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
    const {window}=new (require('jsdom').JSDOM)('');
    t.after(()=>window.close());
    window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
    window.HTMLDialogElement.prototype.close=function(){this.open=false;};
    const warnings=[],previews=[];
    Object.assign(ctx,{document:window.document,Option:window.Option,URLSearchParams,CustomEvent,
        location:{search:'?lanlan_name=B'},tr:key=>key,selector:()=>({selectedOptions:[{text:'skin'}]}),
        currentChoice:()=>({key:'skin',owner:'B',type:'live2d',group:ctx.activeGroup})});
    Object.assign(ctx.window,{NekoUI:{playLeave:(_,done)=>done()},dispatchEvent:e=>warnings.push(e.detail),
        previewWardrobeCharacter:async(...args)=>{previews.push(args);return true;}});
    vm.runInNewContext(src.slice(src.indexOf('let portraitGeneration ='),src.indexOf('function translateWardrobe()'))
        +src.slice(src.indexOf('function showBinding('),src.indexOf('bindingButton.onclick =')),ctx);
    const cards={B:{character_uid:'new'}};
    ctx.RequestHelper.fetchJson=async()=>({猫娘:cards});
    await ctx.refreshBindings();
    await ctx.refreshOtherCards();
    const choose=()=>{
        ctx.showBinding();
        const select=ctx.document.querySelector('select');
        assert.equal(select.value,'');
        select.value='B';
        select.onchange();
        const confirm=ctx.document.querySelector('footer button:last-child');
        assert.equal(confirm.disabled,false);
        return confirm;
    };
    const stale=choose();
    cards.B={_reserved:{character_uid:'newer'}};
    await ctx.refreshBindings();
    stale.click();
    assert.deepEqual(warnings,['bindingChangedRetry']);
    assert.deepEqual(previews,[]);
    assert.equal(ctx.cardUid('B'),'');
    // Suspend the real controller while it checks source recovery. A new
    // namesake arriving here must not commit the stale link on either side.
    const recovery=Promise.withResolvers(), started=Promise.withResolvers();
    const receipt={cleanup:{restoreSource:()=>{started.resolve();return recovery.promise;}}};
    const changes=[];
    Object.assign(ctx,{URL,savingInProgress:false,characterLoading:false,linkedSaveReceipt:receipt,
        linkedTarget:'B',linkedUid:'uid-b',location:{href:'https://example.test/?lanlan_name=B',search:'?lanlan_name=B'},
        history:{replaceState:()=>changes.push('url')},markModelChangedForCardFacePrompt:()=>changes.push('changed')});
    ctx.window._modelManagerCharacterName='B';
    vm.runInNewContext(section('async function restoreWardrobeSource(', 'function modelSaveBlocked(')
        +section('window.previewWardrobeCharacter =', 'async function loadCurrentCharacterModel'),ctx);
    const draft=vm.runInNewContext('pendingTransfer',ctx);
    choose().click();
    await started.promise;
    const latest={character_uid:'latest'};
    cards.B=latest;
    assert.equal(await ctx.refreshBindings({afterSave:true}),true);
    recovery.resolve(true);
    await new Promise(resolve=>setImmediate(resolve));
    assert.deepEqual(warnings,['bindingChangedRetry','bindingChangedRetry']);
    assert.equal(vm.runInNewContext('pendingTransfer',ctx),draft);
    assert.equal(ctx.groupSnapshot,draft.destination);
    assert.equal(ctx.linkedUid,'uid-b');
    assert.equal(ctx.linkedSaveReceipt,receipt);
    assert.equal(ctx.cardUid('B'),'');
    assert.deepEqual(changes,[]);
    choose().click();
    await new Promise(resolve=>setImmediate(resolve));
    assert.deepEqual(changes,['url','changed']);
    assert.equal(ctx.linkedUid,'latest');
    assert.equal(ctx.roster.B,latest);
    assert.equal(ctx.window.commitWardrobeTransfer('B','latest',{}),true);
    assert.deepEqual(JSON.parse(data.get(ctx.groupKey('B')))[0].keys,group.keys);
    assert.equal(data.get(oldKey),published);
});

test('an ownerless rollback draft keeps its groups and exposes the new card for explicit selection',async()=>{
    const {ctx,next}=restoreRosterFixture();
    delete ctx.roster.A;
    ctx.pendingTransfer={detached:true};
    next.A.character_uid='new';
    await ctx.refreshOtherCards();
    assert.equal(vm.runInNewContext('replacementPortraits.get(roster)?.uid',ctx),'new');
    assert.equal(Object.hasOwn(ctx.roster,'A'),false);
    await ctx.refreshBindings();
    assert.equal(Object.hasOwn(ctx.roster,'A'),false);
    assert.equal(vm.runInNewContext('replacementPortraits.get(roster)?.uid',ctx),'new');
});

test('binding picker rejects a namesake even when replacement happens while it is open',()=>{
    const {ctx,next,warnings}=restoreRosterFixture();
    const src=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
    const {window}=new (require('jsdom').JSDOM)('');
    try {
        window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
        window.HTMLDialogElement.prototype.close=function(){this.open=false;};
        ctx.window.NekoUI={playLeave:(_,done)=>done()};
        Object.assign(ctx,{document:window.document,Option:window.Option,currentChoice:()=>({group:{name:'draft'}}),
            cardUid:name=>ctx.roster[name].character_uid,linkCard:()=>assert.fail('linked a replacement')});
        vm.runInNewContext(src.slice(src.indexOf('function isListedCard('),src.indexOf('async function linkCard('))
            +src.slice(src.indexOf('function showBinding('),src.indexOf('bindingButton.onclick =')),ctx);
        ctx.showBinding('A');
        const link=ctx.document.querySelector('footer button:last-child');
        assert.equal(link.disabled,false);
        next.A.character_uid='new';
        ctx.mergeRosterKeepingPreview(next);
        link.onclick();
        assert.deepEqual(warnings,['bindingChangedRetry']);
        ctx.showBinding();
        const options=ctx.document.querySelector('select').options;
        assert.deepEqual(Array.from(options,o=>o.value),['','B']);
        assert.match(ctx.document.querySelector('p').textContent,/bindingChangedRetry/);
    } finally { window.close(); }
});

test('only a successful save acknowledges the compared MMD settings, never a later change',async()=>{
    const {ctx,next}=restoreRosterFixture();
    const card=(strength,path='old')=>({_reserved:{character_uid:'uid-a',avatar:{model_type:'live3d',
        live3d_sub_type:'mmd',mmd:{model_path:path,physics:{strength}}}}});
    ctx.roster.A=card(1);
    next.A=card(2);
    let prompts=0;
    ctx.window.confirmWardrobeOverwrite=async()=>{prompts++;return true;};
    const attempt={};
    assert.equal(await ctx.window.wardrobeCheckSaveTarget('A',attempt),true);
    assert.equal(ctx.roster.A._reserved.avatar.mmd.physics.strength,1);
    const submission={characterName:'A',savedAppearance:{kind:'mmd',uid:'uid-a',fields:{model_path:'new'}}};
    next.A=card(2,'new');
    ctx.roster.A=card(1); // An equivalent roster refresh before the receipt arrives.
    await ctx.refreshBindings({afterSave:true,submission,confirmed:attempt.confirmed});
    assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),true);
    assert.equal(prompts,1);
    next.A=card(3,'new');
    assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),true);
    assert.equal(prompts,2);
});

test('cancelling a new card switch updates the available cards without adopting a restore',async()=>{
    const {ctx,next,loads}=restoreRosterFixture();
    next.C={character_uid:'uid-c'};
    await ctx.characters('C',new Set(['A','B']),true);
    assert.deepEqual(loads,[['C','uid-c']]);
    assert.equal(ctx.roster.A.live2d,'X');
    assert.equal(ctx.roster.C,next.C);
    assert.equal(ctx.roster.B,next.B);
});

for (const refreshFirst of [true,false]) {
test('closing create shows the new card when the background read finishes '+(refreshFirst?'first':'last'),async()=>{
    const {ctx,next}=restoreRosterFixture();
    const src=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
    const start=src.indexOf('dialog.onclose = async () => {',src.indexOf('function reopenForRestore('));
    let added;
    Object.assign(ctx,{dialog:{remove(){}},leaving:true,suspendedCards:false,checks:new Set(),create:true,
        previous:new Set(['A']),manage:{focus(){}},showBinding:name=>{added=name;}});
    vm.runInNewContext(src.slice(start,src.indexOf('\n        dialog.showModal();',start)),ctx);
    const pending=Promise.withResolvers();
    const refresh=Promise.withResolvers();
    ctx.RequestHelper.fetchJson=()=>pending.promise;
    const closing=ctx.dialog.onclose();
    ctx.RequestHelper.fetchJson=()=>refresh.promise;
    const background=ctx.refreshOtherCards();
    if (refreshFirst) {
        refresh.resolve({猫娘:next});
        await background;
    }
    const created={character_uid:'created'};
    pending.resolve({猫娘:{A:next.A,B:created}});
    await closing;
    assert.equal(added,'B');
    assert.equal(ctx.roster.B,refreshFirst?next.B:created);
    refresh.resolve({猫娘:next});
    await background;
    assert.equal(ctx.roster.B,next.B);
});
}

test('closing create after a restore keeps the loaded appearance until overwrite is confirmed',async()=>{
    const {ctx,next}=restoreRosterFixture();
    const src=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
    const start=src.indexOf('dialog.onclose = async () => {',src.indexOf('function reopenForRestore('));
    let added;
    Object.assign(ctx,{dialog:{remove(){}},leaving:true,suspendedCards:false,checks:new Set(),create:true,
        previous:new Set(['A']),manage:{focus(){}},showBinding:name=>{added=name;}});
    vm.runInNewContext(src.slice(start,src.indexOf('\n        dialog.showModal();',start)),ctx);
    await ctx.dialog.onclose();
    assert.equal(added,'B');
    assert.equal(ctx.roster.B,next.B);
    assert.equal(ctx.roster.A.live2d,'X');
    ctx.window.confirmWardrobeOverwrite=async()=>false;
    assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),false);
});

test('cancelling a switch keeps the previous preview baseline after a cloud restore',async()=>{
    const {ctx,loads}=restoreRosterFixture();
    await ctx.characters('B',new Set(['A','B']),true);
    assert.deepEqual(loads,[['B','uid-b']]);
    assert.equal(ctx.roster.A.live2d,'X');
    ctx.window.confirmWardrobeOverwrite=async()=>false;
    assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),false);
});

for (const [type,kind,change] of [
    ['live3d','vrm',{lighting:{ambient:0.1}}],
    ['live3d','mmd',{idle_animation:[]}],
    ['live2d','live2d',{idle_animation:'wave'}],
    ['pngtuber','pngtuber',{x:12,scale:1.1}]
]) {
    test('same model restore checks settings for '+kind,async()=>{
        const {ctx,loads,next}=restoreRosterFixture();
        const settings=kind==='pngtuber'?{idle_image:'idle.png'}:{model_path:'same'};
        const card=values=>({character_uid:'uid-a',model_type:type,_reserved:{avatar:{[kind]:{...settings,...values}}}});
        ctx.roster.A=card({});
        next.A=card(change);
        await ctx.refreshBindings();
        assert.deepEqual(loads,[['A','uid-a']]);
        ctx.window.confirmWardrobeOverwrite=async()=>false;
        assert.equal(await ctx.window.wardrobeCheckSaveTarget('A'),false);
    });
}

test('saved binding comparison includes placement, ignores key order and dormant settings',()=>{
    const {ctx}=restoreRosterFixture();
    const key=avatar=>ctx.appearanceKey({_reserved:{avatar},model_type:avatar.pngtuber?'pngtuber':'live3d'});
    assert.notEqual(key({vrm:'v'}),key({mmd:'v'}));
    assert.notEqual(key({mmd:{model_path:'a'}}),key({mmd:{model_path:'b'}}));
    assert.notEqual(key({pngtuber:{idle_image:'a'}}),key({pngtuber:{idle_image:'b'}}));
    assert.notEqual(key({pngtuber:{idle_image:'a',x:10}}),key({pngtuber:{idle_image:'a',x:15}}));
    assert.equal(key({pngtuber:{idle_image:'a',x:10}}),key({pngtuber:{x:10,idle_image:'a'},vrm:'dormant'}));
    assert.notEqual(ctx.appearanceKey({vrm:'v',idleAnimations:[]}),ctx.appearanceKey({vrm:'v'}));
});

test('first MMD binding on Live2D keeps checked defaults, but respects an explicit empty selection', async t => {
    const {ctx,save,target,recover,modelOnly,document} = mmdMotionFixture(t);
    target.model_type = 'live2d';
    delete target.mmd_idle_animations;
    recover();
    await ctx.loadMmdIdleAnimationOptions();
    await ctx.restoreMmdIdleAnimation();
    assert.equal(document.querySelector('input').checked,true);
    assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:['wait01.vmd']});
    target.mmd_idle_animation = [];
    await ctx.loadMmdIdleAnimationOptions();
    await ctx.restoreMmdIdleAnimation();
    assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:[]});
    ctx.RequestHelper.fetchJson = ((request) => (url,opts) => url === '/api/characters'
        ? {猫娘:{}} : request(url,opts))(ctx.RequestHelper.fetchJson);
    await ctx.loadMmdIdleAnimationOptions();
    await ctx.restoreMmdIdleAnimation();
    assert.deepEqual(await save(),modelOnly);
});

test('an MMD catalog refresh must not re-save a truncated unedited list', async t => {
    const {ctx,save,target,recover,modelOnly} = mmdMotionFixture(t);
    Object.assign(target,{model_type:'live3d',live3d_sub_type:'mmd'});
    recover();
    await ctx.loadMmdIdleAnimationOptions();
    await ctx.restoreMmdIdleAnimation();
    await ctx.loadMmdIdleAnimationOptions({catalog:{success:true,animations:['wait01.vmd']},keepSelection:()=>true});
    assert.deepEqual(await save(),modelOnly);
});

for (const lighting of [false,true]) {
    test('partial MMD idle catalogs cannot silently replace saved clips, lighting='+lighting, async t => {
        const {ctx,document,save,target,recover,modelOnly,restore} = mmdMotionFixture(t);
        Object.assign(target,{model_type:'live3d',live3d_sub_type:'mmd',mmd_idle_animations:['pose.vmd','missing.vmd']});
        recover();
        if (lighting) await restore();
        else {
            await ctx.loadMmdIdleAnimationOptions();
            await ctx.restoreMmdIdleAnimation();
        }
        assert.deepEqual(Array.from(ctx.getSelectedIdleAnimations('mmd-idle-animation-multiselect')),['pose.vmd']);
        assert.deepEqual(await save(),modelOnly);
        document.querySelector('input[value="wait01.vmd"]').click();
        assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:['wait01.vmd','pose.vmd']});
    });
}

test('a successful idle read authorizes first MMD binding even if the original model never loaded', async t => {
    const {ctx,dom,save,target,recover,modelOnly} = mmdMotionFixture(t);
    delete ctx.window._modelManagerLoadedOwner;
    target.model_type = 'live2d';
    delete target.mmd_idle_animations;
    recover();
    ctx.getMmdSettingsUid = () => null;
    await ctx.loadMmdIdleAnimationOptions();
    await ctx.restoreMmdIdleAnimation();
    const defaults = {...modelOnly,mmd_idle_animation:['wait01.vmd']};
    assert.deepEqual(await save(),defaults);
    ctx.getMmdSettingsUid = () => 'uid-b';
    ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
    assert.deepEqual(await save(),{...defaults,mmd_animation:'old.vmd'});
    ctx.mmdAnimationSelect.value = '';
    ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
    assert.equal(ctx.mmdMotionSelection,null);
    ctx.getMmdSettingsUid = () => 'other-uid';
    assert.deepEqual(await save(),{mmd:'cat.pmx',expected_character_uid:'other-uid'});
    ctx.getMmdSettingsUid = () => null;
    ctx.characterName = 'A';
    assert.deepEqual(await save(),{mmd:'cat.pmx'});
});

test('an empty VMD placeholder chosen during loading cannot block a different card', async t => {
    const {ctx,dom,save} = mmdMotionFixture(t);
    delete ctx.window._modelManagerLoadedOwner;
    ctx.mmdAnimationSelect.value = '';
    ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
    ctx.window._modelManagerCharacterName = ctx.characterName = 'A';
    ctx.window._modelManagerLoadedOwner = {name:'A',uid:'uid-a'};
    ctx.getMmdSettingsUid = () => 'uid-a';
    assert.deepEqual(await save(),{mmd:'cat.pmx',expected_character_uid:'uid-a'});
});

for (const mode of ['saved','draft','first binding','manual preview']) {
    test('empty MMD idle selection stops bootstrap playback only, '+mode, async t => {
        const {ctx,target,document,recover} = mmdMotionFixture(t);
        Object.assign(target,{model_type:'live3d',live3d_sub_type:'mmd',mmd_idle_animations:[]});
        recover();
        await ctx.loadMmdIdleAnimationOptions();
        if (mode==='first binding') target.model_type='live2d';
        if (mode==='draft' || mode==='first binding') document.querySelector('input').click();
        const stopped=[];
        ctx.stopIdleRotation=type=>stopped.push(type);
        ctx.window.mmdManager={currentModel:{},stopAnimation:()=>stopped.push('animation')};
        ctx.isMmdIdlePlaying=true;
        ctx.isMmdAnimationPlaying=mode==='manual preview';
        assert.equal(await ctx.loadCharacterLighting({isMmdSuperseded:()=>false}),target);
        assert.deepEqual(stopped,mode==='manual preview' ? ['mmd'] : ['mmd','animation']);
        if (mode!=='manual preview') assert.equal(ctx.isMmdIdlePlaying,false);
    });
}

for (const mode of ['model switch','file change']) {
    test('VMD catalog refresh keeps only available MMD idle edits on '+mode, async t => {
        const {ctx,target,document,recover,save,modelOnly}=mmdMotionFixture(t);
        Object.assign(target,{model_type:'live3d',live3d_sub_type:'mmd'});
        recover();
        await ctx.loadMmdIdleAnimationOptions();
        document.querySelectorAll('input')[1].click();
        const owner=ctx.mmdIdleOwner;
        const request=ctx.RequestHelper.fetchJson;
        ctx.RequestHelper.fetchJson=(url,opts)=>url==='/api/model/mmd/animations'
            ? {success:true,animations:['wait01.vmd','wait02.vmd','added.vmd']} : request(url,opts);
        const rotations=[];
        ctx.startIdleRotation=(type,urls)=>rotations.push([type,...urls]);
        if (mode==='model switch') await ctx.loadCharacterLighting({isMmdSuperseded:()=>false});
        else await ctx.loadMMDAnimations({refreshIdle:true});
        assert.deepEqual(Array.from(document.querySelectorAll('input'),el=>el.value),['wait01.vmd','wait02.vmd','added.vmd']);
        assert.equal(ctx.mmdIdleOwner,owner);
        assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:['wait01.vmd']});
        if (mode==='model switch') assert.deepEqual(rotations,[['mmd','wait01.vmd']]);
    });
}

test('MMD idle refresh keeps clicks during a request and ignores a superseded preview', async t => {
    const {ctx,target,document,recover,save,modelOnly}=mmdMotionFixture(t);
    Object.assign(target,{model_type:'live3d',live3d_sub_type:'mmd'});
    recover();
    await ctx.loadMmdIdleAnimationOptions();
    const request=ctx.RequestHelper.fetchJson;
    let finish, stale=false;
    ctx.RequestHelper.fetchJson=(url,opts)=>url==='/api/model/mmd/animations'
        ? new Promise(resolve=>{finish=resolve;}) : request(url,opts);
    const load=()=>ctx.loadCharacterLighting({isMmdSuperseded:()=>stale});
    const first=load();
    await new Promise(resolve=>setImmediate(resolve));
    document.querySelector('input').click();
    finish({success:true,animations:['wait01.vmd','pose.vmd']});
    assert.equal(await first,target);
    assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:[]});
    const next=load();
    await new Promise(resolve=>setImmediate(resolve));
    stale=true;
    finish({success:true,animations:['other.vmd']});
    assert.equal(await next,false);
    assert.equal(document.querySelector('input').value,'wait01.vmd');
});

test('MMD idle refresh cannot restore deleted files from a slower model request', async t => {
    const {ctx,target,document,recover,save,modelOnly}=mmdMotionFixture(t);
    Object.assign(target,{model_type:'live3d',live3d_sub_type:'mmd'});
    recover();
    await ctx.loadMmdIdleAnimationOptions();
    document.querySelectorAll('input')[1].click();
    const request=ctx.RequestHelper.fetchJson;
    let finish;
    ctx.RequestHelper.fetchJson=(url,opts)=>url==='/api/model/mmd/animations'
        ? new Promise(resolve=>{finish=resolve;}) : request(url,opts);
    const loading=ctx.loadCharacterLighting({isMmdSuperseded:()=>false});
    await new Promise(resolve=>setImmediate(resolve));
    ctx.RequestHelper.fetchJson=(url,opts)=>url==='/api/model/mmd/animations'
        ? {success:true,animations:['wait01.vmd','added.vmd']} : request(url,opts);
    await ctx.loadMMDAnimations({refreshIdle:true});
    finish({success:true,animations:['wait01.vmd','pose.vmd']});
    assert.equal(await loading,target);
    assert.deepEqual(Array.from(document.querySelectorAll('input'),el=>el.value),['wait01.vmd','added.vmd']);
    assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:['wait01.vmd']});
});

for (const switched of [false, true]) {
    test('MMD manual selection and play button guard auto-selection ' + (switched ? 'until model switch' : 'until loading settles'), async t => {
        const {ctx,document,dom}=mmdMotionFixture(t);
        const loads=[];
        Object.assign(ctx,{playMmdAnimationBtn:document.createElement('button'),stopIdleRotation(){},console:{warn(){}},
            showStatus(){},t:key=>key});
        ctx.window.mmdManager={
            loadAnimation:()=>new Promise((resolve,reject)=>loads.push({resolve,reject})),
            playAnimation(){}
        };
        vm.runInContext('if (playMmdAnimationBtn) {' +
            section("playMmdAnimationBtn.addEventListener('click'",'// MMD 模型下拉按钮点击'),ctx);
        ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
        assert.equal(ctx.pendingMmdPreview(),true);
        ctx.playMmdAnimationBtn.click();
        assert.equal(ctx.pendingMmdPreview(),true);
        if (switched) ctx.window.mmdManager.currentModel={};
        loads[0].reject(new Error('superseded load failed'));
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(ctx.pendingMmdPreview(),!switched);
        assert.equal(ctx.playMmdAnimationBtn.disabled,false);
        loads[1].resolve({});
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(ctx.pendingMmdPreview,null);
        assert.equal(ctx.isMmdAnimationPlaying,!switched);
    });
}

for (const buttonFirst of [true, false]) {
    test('MMD preview ignores a superseded ' + (buttonFirst ? 'play click' : 'selection') + ' when the next load fails', async t => {
        const {ctx,document,dom}=mmdMotionFixture(t);
        const loads=[], statuses=[];
        let plays=0;
        Object.assign(ctx,{playMmdAnimationBtn:document.createElement('button'),stopIdleRotation(){},
            console:{warn(){},error(){}}, showStatus:key=>statuses.push(key),t:key=>key});
        ctx.window.mmdManager={
            currentModel:{},
            loadAnimation:()=>new Promise((resolve,reject)=>loads.push({resolve,reject})),
            playAnimation(){ plays++; }
        };
        vm.runInContext('if (playMmdAnimationBtn) {' +
            section("playMmdAnimationBtn.addEventListener('click'",'// MMD 模型下拉按钮点击'),ctx);
        const choose=()=>ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
        if (buttonFirst) ctx.playMmdAnimationBtn.click();
        else choose();
        choose();
        loads[0].resolve(null);
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(plays,0);
        assert.equal(ctx.isMmdAnimationPlaying,false);
        assert.equal(statuses.includes('live2d.mmdAnimation.playing'),false);
        loads[1].reject(new Error('load failed'));
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(ctx.playMmdAnimationBtn.disabled,true);
        assert.equal(ctx.isMmdAnimationPlaying,false);
        assert.equal(ctx.pendingMmdPreview,null);

        // A loader cancellation can also happen without a newer UI request.
        ctx.playMmdAnimationBtn.disabled=false;
        if (buttonFirst) ctx.playMmdAnimationBtn.click();
        else choose();
        loads[2].resolve(null);
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(plays,0);
        assert.equal(ctx.isMmdAnimationPlaying,false);
        assert.equal(ctx.pendingMmdPreview,null);
    });
}

test('MMD catalog keeps the latest choice during refresh and reports only a missing selection', async t => {
    const {ctx,dom}=mmdMotionFixture(t);
    const removed=[];
    const refresh=()=>ctx.loadMMDAnimations({refreshIdle:true,onSelectionRemoved:url=>removed.push(url)});
    let finish;
    ctx.RequestHelper.fetchJson=()=>new Promise(resolve=>{finish=resolve;});
    const select=ctx.mmdAnimationSelect;
    select.add(new dom.window.Option('New','new.vmd'));
    const pending=refresh();
    select.value='new.vmd';
    select.dispatchEvent(new dom.window.Event('change'));
    const selection=ctx.mmdMotionSelection;
    finish({success:true,animations:['old.vmd','new.vmd']});
    assert.equal(await pending,'ready');
    assert.equal(select.value,'new.vmd');
    assert.equal(ctx.mmdMotionSelection,selection);
    assert.deepEqual(removed,[]);
    const retry=refresh();
    finish({success:true,animations:['old.vmd']});
    assert.equal(await retry,'ready');
    assert.equal(select.value,'');
    assert.deepEqual(removed,['new.vmd']);
});

test('MMD catalog failure cannot be cleared by an older idle request', async t => {
    const {ctx,document}=mmdMotionFixture(t);
    let finish;
    ctx.RequestHelper.fetchJson=()=>new Promise(resolve=>{finish=resolve;});
    const older=ctx.loadMmdIdleAnimationOptions({keepSelection:()=>true});
    ctx.RequestHelper.fetchJson=async()=>{throw new Error('offline');};
    assert.equal(await ctx.loadMMDAnimations({refreshIdle:true}),'failed');
    finish({success:true,animations:['removed.vmd']});
    assert.equal(await older,false);
    assert.equal(document.querySelector('#mmd-idle-animation-multiselect').dataset.catalogFailed,'true');
    assert.equal(document.querySelector('input[value="removed.vmd"]'),null);
});

test('MMD catalog distinguishes failed refreshes from a valid empty list', async t => {
    const {ctx,document}=mmdMotionFixture(t);
    const idle=document.querySelector('#mmd-idle-animation-multiselect');
    for (const result of [new Error('offline'),{success:false,animations:[]},{success:true}]) {
        ctx.RequestHelper.fetchJson=async()=>{
            if (result instanceof Error) throw result;
            return result;
        };
        assert.equal(await ctx.loadMMDAnimations({refreshIdle:true}),'failed');
        assert.equal(idle.dataset.catalogFailed,'true');
    }
    ctx.RequestHelper.fetchJson=async()=>({success:true,animations:[]});
    assert.equal(await ctx.loadMMDAnimations({refreshIdle:true}),'ready');
    assert.equal(idle.dataset.catalogFailed,'false');
});

for (const failure of [false,true]) {
    test('MMD catalog generation rejects stale '+(failure?'failure':'success')+' after a file change',async t=>{
        const {ctx,document,save,modelOnly,recover}=mmdMotionFixture(t);
        recover();
        await ctx.loadMmdIdleAnimationOptions();
        const request=ctx.RequestHelper.fetchJson;
        let finish;
        ctx.RequestHelper.fetchJson=()=>new Promise((resolve,reject)=>{
            finish=()=>failure ? reject(new Error('late')) : resolve({success:true,animations:['wait01.vmd']});
        });
        const old=ctx.loadMMDAnimations({refreshIdle:true});
        ctx.RequestHelper.fetchJson=(url,opts)=>url==='/api/model/mmd/animations'
            ? {success:true,animations:['wait01.vmd','new.vmd']} : request(url,opts);
        await ctx.loadMMDAnimations({refreshIdle:true});
        document.querySelectorAll('input')[1].click();
        ctx.mmdAnimationSelect.value='new.vmd';
        finish();
        assert.equal(await old,'stale');
        assert.equal(ctx.mmdAnimationSelect.value,'new.vmd');
        assert.equal(document.querySelector('#mmd-idle-animation-multiselect').dataset.catalogFailed,'false');
        assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:['wait01.vmd','new.vmd']});
    });
}

for (const phase of ['catalog','roster','superseded']) {
    test('MMD mode initialization preserves edits during '+phase+' read',async t=>{
        const {ctx,document,save,modelOnly,recover}=mmdMotionFixture(t);
        recover();
        await ctx.loadMmdIdleAnimationOptions();
        const request=ctx.RequestHelper.fetchJson;
        let count=0, finish, stale=false;
        ctx.RequestHelper.fetchJson=(url,opts)=>{
            if (phase==='roster' ? url==='/api/characters' : ++count===2) {
                return new Promise(resolve=>{finish=()=>resolve(phase==='superseded'
                    ? {success:true,animations:['other.vmd']} : request(url,opts));});
            }
            return request(url,opts);
        };
        const loading=ctx.initializeMmdAnimations(()=>stale);
        await new Promise(resolve=>setImmediate(resolve));
        document.querySelector('input').click();
        const owner=ctx.mmdIdleOwner;
        stale=phase==='superseded';
        finish();
        await loading;
        assert.equal(ctx.mmdIdleOwner,owner);
        assert.equal(document.querySelector('input').value,'wait01.vmd');
        assert.equal(document.querySelector('input').checked,false);
        assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:[]});
    });
}

test('incomplete MMD save leaves a retained idle edit dirty until the catalog recovers',async t=>{
    const {ctx,document,writes,recover,modelOnly}=mmdMotionFixture(t);
    recover();
    await ctx.loadMmdIdleAnimationOptions();
    document.querySelector('input').click();
    const idle=document.querySelector('#mmd-idle-animation-multiselect');
    idle.dataset.catalogFailed='true';
    Object.assign(ctx,{modelName:'cat.pmx',_mmdSettingsLoadPromise:null,retryMmdSettingsForSave:async()=>{},
        collectMmdSettings:()=>({}),captureMmdLightingSnapshot:()=>({}),
        captureSettingsSnapshot:()=>({live3d:'cat.pmx',mmdIdleAnimation:'[]'}),
        createModelSaveResult:(status,message,details)=>({status,message,details})});
    const submit=()=>vm.runInContext('(async()=>{const modelData={mmd:"cat.pmx",mmd_idle_animation:[]};'
        + section('// An unavailable catalog is not', 'if (error?.writeUnconfirmed)').split('} catch (error) {')[0]
        + '})()',ctx);
    const owner=ctx.mmdIdleOwner;
    const previous={live3d:'cat.pmx',mmdIdleAnimation:'["wait01.vmd"]'};
    ctx.window._savedModelSnapshot=previous;
    let click, result;
    Object.assign(ctx,{
        currentModelType:'live3d',currentLive3dSubType:'mmd',currentModelInfo:{path:'cat.pmx'},
        vrmModelSelect:{value:'cat.pmx'},userModelSelectionGeneration:1,
        modelDisplaySwitchGeneration:1,live2dModelLoadGeneration:0,savingInProgress:false,
        savePositionBtn:{disabled:false,addEventListener(event,fn){assert.equal(event,'click');click=fn;}},
        modelSaveBlocked:()=>false,isVrmUploadPreview:()=>false,modelSelectionChanged:()=>false,
        restorePendingParameterEditorSaveState:async()=>false,clearPendingParameterEditorSaveState(){},
        captureModelManagerSaveContext:input=>({...input,characterName:'B'}),
        isModelManagerSaveContextCurrent:()=>true,recordModelManagerSave(){},notifyModelManagerCardSaved(){},
        saveModelToCharacter:async()=>{result=await submit();return result;},
        console:{...ctx.console,error:(_,error)=>{throw error;}}
    });
    vm.runInContext(section("savePositionBtn.addEventListener('click', async () => {",'// 情感配置伴生'),ctx);
    await click();
    assert.deepEqual(writes[0],modelOnly);
    assert.equal(result.status,'partial');
    assert.equal(result.details.submittedSettings.mmdIdleAnimation,undefined);
    assert.equal(ctx.mmdIdleOwner,owner);
    assert.equal(ctx.window.hasUnsavedChanges,true);
    assert.equal(ctx.window._savedModelSnapshot,previous);
    assert.equal(ctx.window._savedModelSnapshot.mmdIdleAnimation,'["wait01.vmd"]');
    idle.dataset.catalogFailed='false';
    await click();
    assert.equal(result.status,'ok');
    assert.deepEqual(writes[2],{...modelOnly,mmd_idle_animation:[]});
    assert.equal(ctx.window.hasUnsavedChanges,false);
    assert.equal(ctx.window._savedModelSnapshot.mmdIdleAnimation,'[]');
});

test('failed MMD idle refresh retains the draft without saving unverified paths', async t => {
    const {ctx,target,document,recover,save,modelOnly}=mmdMotionFixture(t);
    Object.assign(target,{model_type:'live3d',live3d_sub_type:'mmd'});
    recover();
    await ctx.loadMmdIdleAnimationOptions();
    document.querySelectorAll('input')[1].click();
    const request=ctx.RequestHelper.fetchJson;
    ctx.RequestHelper.fetchJson=(url,opts)=>url==='/api/model/mmd/animations'
        ? Promise.reject(new Error('offline')) : request(url,opts);
    const load=()=>ctx.loadCharacterLighting({isMmdSuperseded:()=>false});
    assert.equal(await load(),target);
    assert.equal(document.querySelectorAll('input:checked').length,2);
    assert.deepEqual(await save(),modelOnly);
    ctx.RequestHelper.fetchJson=request;
    assert.equal(await load(),target);
    assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:['wait01.vmd','pose.vmd']});
});

test('switching MMD previews keeps unsaved idle edits only for the same card', async t => {
    const {ctx,document,save,target,recover,modelOnly} = mmdMotionFixture(t);
    Object.assign(target,{model_type:'live3d',live3d_sub_type:'mmd'});
    delete target.mmd_idle_animations;
    recover();
    const load = () => ctx.loadCharacterLighting({isMmdSuperseded:()=>false});
    await ctx.loadMmdIdleAnimationOptions();
    await ctx.restoreMmdIdleAnimation();
    document.querySelector('input').click();
    assert.equal(await load(),target);
    assert.equal(document.querySelector('input').checked,false);
    document.querySelectorAll('input')[1].click();
    assert.equal(await load(),target);
    assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:['pose.vmd']});
    document.querySelector('input').click();
    target.character_uid = 'replacement';
    assert.equal(await load(),target);
    assert.equal(document.querySelectorAll('input')[1].checked,false);
});

test('legacy VMD picked before load requires the same active MMD binding and preserves loaded idle edits', async t => {
    const {ctx,dom,document,save,target,recover,writes} = mmdMotionFixture(t);
    delete ctx.window._modelManagerLoadedOwner;
    delete target.character_uid;
    ctx.getMmdSettingsUid = () => null;
    const avatar = {model_type:'live3d',live3d_sub_type:'mmd',mmd:{model_path:'cat.pmx'}};
    target._reserved = {avatar};
    await ctx.loadMmdIdleAnimationOptions();
    ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
    ctx.window._modelManagerLoadedOwner = {name:'B',uid:null};
    document.querySelector('input').click();
    await assert.rejects(save(), /unavailable/);
    recover();
    avatar.live3d_sub_type = 'vrm';
    await assert.rejects(save(), /checkBinding/);
    avatar.live3d_sub_type = 'mmd';
    avatar.mmd.model_path = 'other/cat.pmx';
    await assert.rejects(save(), /checkBinding/);
    avatar.mmd.model_path = 'cat.pmx';
    target.character_uid = 'replacement';
    await assert.rejects(save(), /checkBinding/);
    delete target.character_uid;
    const pending = save();
    document.querySelector('input').click();
    await assert.rejects(pending, /saveModelSettingsFailed/);
    assert.equal(writes.length,0);
    assert.deepEqual(await save(),{mmd:'cat.pmx',expected_character_uid:null,mmd_animation:'old.vmd',
        mmd_idle_animation:['wait01.vmd']});
});

test('legacy load cannot adopt VMD from another card, revision or known UID', async t => {
    for (const cause of ['name','revision','uid']) {
        const {ctx,dom,save,target,recover,writes} = mmdMotionFixture(t);
        delete ctx.window._modelManagerLoadedOwner;
        delete target.character_uid;
        ctx.getMmdSettingsUid = () => null;
        ctx.window.wardrobeCardUid = () => cause === 'uid' ? 'original' : null;
        if (cause === 'name') ctx.window._modelManagerCharacterName = 'A';
        Object.assign(target,{model_type:'live3d',live3d_sub_type:'mmd',mmd:'cat.pmx'});
        ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
        if (cause === 'revision') ctx.characterRevision++;
        ctx.window._modelManagerCharacterName = 'B';
        ctx.window._modelManagerLoadedOwner = {name:'B',uid:null};
        recover();
        await assert.rejects(save(), /checkBinding|saveModelSettingsFailed/);
        assert.equal(writes.length,0,cause);
    }
});

test('VMD picked during loading follows a verified UID, never a same-name replacement', async t => {
    const {ctx,dom,save,modelOnly,writes} = mmdMotionFixture(t);
    delete ctx.window._modelManagerLoadedOwner;
    ctx.mmdIdleOwner = null;
    ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
    ctx.window._modelManagerLoadedOwner = {name:'B',uid:'replacement'};
    await assert.rejects(save(), /wardrobe\.checkBindingMotion/);
    assert.equal(writes.length,0);
    ctx.window._modelManagerLoadedOwner = {name:'B',uid:'uid-b'};
    assert.deepEqual(await save(),{...modelOnly,mmd_animation:'old.vmd'});
});

test('a confirmed MMD save releases previous edits on page_config switch but not edits during PUT', async t => {
    const {ctx,dom,save,document,writes} = mmdMotionFixture(t);
    let name = 'B';
    await startUnnamedMmdPage(ctx,()=>({success:true,lanlan_name:name}));
    ctx.window._modelManagerLoadedOwner = {name:'B',uid:'uid-b'};
    ctx.getMmdSettingsUid = role => role === 'B' ? 'uid-b' : 'uid-a';
    await ctx.loadMmdIdleAnimationOptions();
    document.querySelector('input').click();
    const choose = () => ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
    choose();
    const pending = save();
    ctx.mmdAnimationSelect.value='_no_motion_';
    choose();
    await pending;
    name='A';
    ctx.characterName=await ctx.getCharacterName();
    await assert.rejects(save(),/checkBinding/);
    name='B';
    ctx.characterName=await ctx.getCharacterName();
    assert.equal((await save()).mmd_animation,'');
    name='A';
    ctx.characterName=await ctx.getCharacterName();
    assert.deepEqual(await save(),{mmd:'cat.pmx',expected_character_uid:'uid-a'});
    assert.equal(writes.length,3);
});

test('MMD catalog defaults cannot replace saved motions after character reads fail', async t => {
    const {dom,document,ctx,save,restore,modelOnly,target,recover} = mmdMotionFixture(t);
    assert.equal(await ctx.loadMmdIdleAnimationOptions(),true);
    await ctx.restoreMmdIdleAnimation();
    assert.equal(await restore(),false);
    assert.equal(document.querySelector('input').checked,true);
    assert.deepEqual(await save(),modelOnly);
    document.querySelector('input').click();
    assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:[]});
    ctx.mmdAnimationSelect.value = '_no_motion_';
    ctx.mmdAnimationSelect.dispatchEvent(new dom.window.Event('change'));
    assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:[],mmd_animation:''});
    await ctx.loadMmdIdleAnimationOptions();
    assert.deepEqual(await save(),{...modelOnly,mmd_animation:''});
    recover();
    assert.equal(await restore(),target);
    assert.deepEqual(await save(),{...modelOnly,mmd_idle_animation:['pose.vmd'],mmd_animation:''});
    ctx.window._modelManagerLoadedOwner = {name:'B',uid:'replacement'};
    ctx.getMmdSettingsUid = ()=>'replacement';
    assert.deepEqual(await save(),{mmd:'cat.pmx',expected_character_uid:'replacement'});
});

test('ordinary MMD restore checks the physics flag returned by loadModel', () => {
    const warning = section('if (restoring && !linkedTarget && (!settings || !mmdSnapshot ||',
        'return !restoring || !linkedTarget || Boolean(settings);');
    function warnings(enablePhysics, hasPhysics, settings = {}, mmdSnapshot = {}) {
        const messages = [];
        vm.runInNewContext(warning, {
            restoring:true, linkedTarget:null, settings, mmdSnapshot,
            window:{mmdManager:{enablePhysics}}, loadedModel:{hasPhysics},
            t:key=>key, showModelManagerToast:key=>messages.push(key)
        });
        return messages;
    }
    assert.deepEqual(warnings(true, true), []);
    assert.deepEqual(warnings(false, false), []);
    const failure = ['modelManager.loadLightingConfigFailed'];
    assert.deepEqual(warnings(true, false), failure);
    assert.deepEqual(warnings(true, true, null), failure);
    assert.deepEqual(warnings(true, true, {}, null), failure);
});

test('MMD restores target physics before loading and verifies the engine before releasing the link', async () => {
    const {createModelManagerLightingMmdControls} = require('../../static/js/model_manager/lighting-mmd-controls.js');
    const {ctx, target} = vrmReloadFixture();
    const calls = [];
    let enabled = true, uid = 'uid-b', ambient = 3, cached;
    const manager = {
        enablePhysics:false,
        applySettings(s){this.enablePhysics=s.physics.enabled; this.ambient=s.lighting.ambientIntensity;},
        loadModel() {
            this.currentModel = {physics:this.enablePhysics ? {} : null};
            return {hasPhysics:!!this.currentModel.physics};
        }
    };
    const storage = {getItem:()=>JSON.stringify({physics:{enabled:false}}),setItem(k,v){cached=JSON.parse(v);}};
    const controls = createModelManagerLightingMmdControls({
        window:{mmdManager:manager},document:{getElementById:()=>null},localStorage:storage,setTimeout(){},
        requestHelper:{async fetchJson(url){
            calls.push(url);
            return {success:true,character_uid:uid,settings:{physics:{enabled},lighting:{ambientIntensity:ambient},rendering:{}}};
        }}
    });
    Object.assign(ctx,{...controls,localStorage:storage,modelPath:'B.pmx',loadingSessionId:1,
        _mmdSettingsLoadPromise:null,isMmdLoadSuperseded:()=>false,abortSupersededMmdLoad(){},loadMmdIdleAnimationOptions:async()=>true});
    ctx.window.mmdManager = manager;
    ctx.RequestHelper.fetchJson = async()=>({猫娘:{B:target}});
    const load = ()=>vm.runInContext('(async()=>{' +
        section('// 预置物理开关','const loadedModel = await window.mmdManager.loadModel') +
        'window.mmdManager.loadModel(); return mmdSnapshot;})()',ctx);
    const restore = mmdSnapshot=>ctx.loadCharacterLighting({restore:true,isMmdSuperseded:()=>false,mmdSnapshot});
    const snapshot = await load();
    assert.ok(manager.currentModel.physics);
    ambient = 1;
    assert.equal(await restore(snapshot),target);
    assert.deepEqual(calls,Array(2).fill('/api/characters/catgirl/B/mmd_settings'));
    assert.equal(manager.ambient,1);
    assert.equal(cached.lighting.ambientIntensity,1);
    ambient = 4;
    uid = 'replacement';
    assert.equal(await restore(snapshot),false);
    uid = 'uid-b';
    enabled = false;
    assert.equal(await restore(snapshot),false);
    assert.equal(cached.lighting.ambientIntensity,1);
    assert.equal(manager.ambient,1);
    enabled = true;
    manager.currentModel.physics = null;
    assert.equal(await restore(snapshot),false);
    ctx.linkedTarget = ctx.linkedUid = null;
    assert.equal(await restore(snapshot),target);
    const fetchSettings = ctx.fetchMmdSettings;
    ctx.fetchMmdSettings = async()=>null;
    assert.equal(await load(),null);
    ctx.fetchMmdSettings = fetchSettings;
    ctx.linkedTarget = 'B';
    ctx.linkedUid = 'uid-b';
    enabled = false;
    const disabled = await load();
    assert.equal(manager.enablePhysics,false);
    assert.equal(await restore(disabled),target);
    assert.equal(await restore({...disabled,characterName:'A'}),false);
    enabled = true;
    uid = 'replacement';
    const priorModel = manager.currentModel;
    assert.equal(await load(),false);
    assert.equal(manager.enablePhysics,false);
    assert.equal(manager.currentModel,priorModel);

    // Ordinary restores must reject a replacement both before and after physics initialization.
    ctx.linkedTarget = ctx.linkedUid = null;
    ctx.e.restoreOwner = {name:'B',uid:'uid-b'};
    assert.equal(await load(),false);
    assert.equal(ctx.e.restoreOwner.changed,true);
    assert.equal(manager.currentModel,priorModel);
    const owner = {name:'B',uid:'uid-b'};
    const priorAmbient = manager.ambient;
    ambient = 7;
    assert.equal(await ctx.loadCharacterLighting({restore:true,restoreOwner:owner,
        isMmdSuperseded:()=>false,mmdSnapshot:snapshot}),false);
    assert.equal(owner.changed,true);
    assert.equal(manager.ambient,priorAmbient);

    // The active card changed while the failed switch was rolling back in an unnamed window.
    ctx.getCharacterName = async () => 'C';
    ctx.e.restoreOwner = {name:'B',uid:'uid-b'};
    uid = 'uid-b';
    const rollback = await load();
    assert.equal(rollback.characterName,'B');
    assert.equal(await ctx.loadCharacterLighting({restore:true,restoreOwner:ctx.e.restoreOwner,
        isMmdSuperseded:()=>false,mmdSnapshot:rollback}),target);
    assert.deepEqual(calls.slice(-2),Array(2).fill('/api/characters/catgirl/B/mmd_settings'));
});

test('failed idle catalogs block VRM and MMD restore while successful empty lists are valid', async () => {
    for (const mmd of [false,true]) {
        const fixture = vrmReloadFixture();
        const {ctx, target} = fixture;
        fixture.failed = false;
        const options = {appendChild(){}};
        const container = {dataset:{},querySelectorAll:()=>[],querySelector:selector=>selector==='.idle-animation-options' ? options : null};
        ctx.document.getElementById = ()=>container;
        ctx.updateIdleMultiselectHeader = ()=>{};
        ctx.loadMmdSettingsFromServer = async()=>true;
        vm.runInContext(section('async function loadIdleAnimationOptions()', 'async function restoreVrmIdleAnimation(')
            + section('async function loadMmdIdleAnimationOptions(', 'async function restoreMmdIdleAnimation('),ctx);
        const reload = ()=>ctx.loadCharacterLighting({restore:true,isMmdSuperseded:mmd ? ()=>false : null});
        let result;
        ctx.RequestHelper.fetchJson = async url=>{
            if (url==='/api/characters') return {猫娘:{B:target}};
            if (!result) throw new Error('network failure');
            return result;
        };
        assert.equal(await reload(),false);
        result = {success:false,animations:[]};
        assert.equal(await reload(),false);
        ctx.linkedTarget = ctx.linkedUid = null;
        assert.equal(await reload(),target);
        assert.equal(container.dataset.catalogFailed,'true');
        ctx.linkedTarget = 'B';
        ctx.linkedUid = 'uid-b';
        result = {success:true,animations:[]};
        assert.equal(await reload(),target);
        assert.equal(container.dataset.catalogFailed,'false');
    }
});

for (const pinned of [false,true]) {
    test('VRM picker restores the saved motion from No motion, pinned='+pinned, async () => {
        const fixture = vrmReloadFixture();
        const {ctx, select} = fixture;
        fixture.failed = false;
        select.value = '_no_motion_';
        ctx.getCharacterName = async () => pinned ? 'C' : 'B';
        const owner = pinned ? {name:'B',uid:'uid-b'} : undefined;
        assert.equal(await ctx.loadVRMAnimations(true,null,()=>true,owner),true);
        assert.equal(select.value,'b.vrma');
        assert.ok(select.options.some(option=>option.value==='a.vrma'));
    });
}

function vrmPickerFixture() {
    const fixture = vrmReloadFixture();
    const {ctx, select} = fixture;
    fixture.failed = false;
    select.addEventListener = (type,handler)=>{ if (type==='change') select.change=handler; };
    vm.runInContext(section('// VRM 动作选择事件 - 首次点击时加载动作列表',
        '// 更新VRM动作播放按钮图标'),ctx);
    const choose = value => {
        select.value = value;
        return select.change({target:select});
    };
    return {ctx, select, choose};
}

test('explicit VRM No motion survives picker and upload refreshes until a character restore', async () => {
    const {ctx, select, choose} = vrmPickerFixture();
    select.value = '_no_motion_';
    assert.equal(await ctx.loadVRMAnimations(),true);
    assert.equal(select.value,'b.vrma');
    await choose('_no_motion_');
    await choose(''); // Open the upload picker without replacing the selection.
    for (const refresh of [true,false]) {
        assert.equal(await ctx.loadVRMAnimations(refresh),true);
        assert.equal(select.value,'_no_motion_');
    }
    assert.equal(ctx.window.hasUnsavedChanges,true);
    await choose('a.vrma');
    assert.equal(await ctx.loadVRMAnimations(true),true);
    assert.equal(select.value,'a.vrma');
    await choose('_no_motion_');
    assert.equal(await ctx.loadVRMAnimations(false,{vrm_animation:'b.vrma'}),true);
    assert.equal(select.value,'b.vrma');
    await choose('_no_motion_');
    ctx.characterRevision++;
    assert.equal(await ctx.loadVRMAnimations(true),true);
    assert.equal(select.value,'b.vrma');
});

for (const choices of [['_no_motion_'], ['a.vrma'], ['a.vrma','_no_motion_','a.vrma'], ['']]) {
    test('VRM saved motion lookup respects later picker choices: '+JSON.stringify(choices), async () => {
        const {ctx, select, choose} = vrmPickerFixture();
        select.value = '_no_motion_';
        const started = Promise.withResolvers();
        const pending = Promise.withResolvers();
        ctx.getSavedVrmAnimationUrl = () => { started.resolve(); return pending.promise; };
        const refresh = ctx.loadVRMAnimations(true);
        await started.promise;
        for (const value of choices) await choose(value);
        pending.resolve('b.vrma');
        assert.equal(await refresh,true);
        // Opening the upload dialog alone is not a selection.
        const expected = choices.at(-1) || 'b.vrma';
        assert.equal(select.value,expected);
        assert.equal(ctx.lastVrmAnimationSelection,expected);
        assert.equal(select.disabled,false);
    });
}

for (const choice of ['a.vrma','_no_motion_','local.vrma',null]) {
    test('VRM restore honors only edits made during the catalog request: '+choice, async t => {
        const {window} = new (require('jsdom').JSDOM)(
            '<select><option>_no_motion_</option><option>a.vrma</option><option>b.vrma</option><option>local.vrma</option></select>');
        t.after(()=>window.close());
        const {ctx} = vrmReloadFixture();
        const select = window.document.querySelector('select');
        ctx.document = window.document;
        ctx.vrmAnimationSelect = select;
        vm.runInContext(section('// VRM 动作选择事件 - 首次点击时加载动作列表',
            '// 更新VRM动作播放按钮图标'),ctx);
        const choose = value => {
            select.value = value;
            select.dispatchEvent(new window.Event('change'));
        };
        choose('a.vrma'); // Previous character's choice, even if still available.
        const started = Promise.withResolvers();
        const pending = Promise.withResolvers();
        ctx.loadVrmMotionCatalog = () => { started.resolve(); return pending.promise; };
        ctx.getSavedVrmAnimationUrl = async () => 'b.vrma';
        const restore = ctx.loadVRMAnimations(false,null,()=>true,{name:'B',uid:'uid-b'});
        await started.promise;
        if (choice) choose(choice);
        pending.resolve([]);
        assert.equal(await restore,true);
        assert.equal(select.value,choice ?? 'b.vrma');
        assert.equal(ctx.lastVrmAnimationSelection,select.value);
        assert.equal(ctx.persistedVrmAnimationValue,'b.vrma');
    });
}

test('opening the VRM motion picker shares a linked reload without interrupting it', async () => {
    const fixture = vrmReloadFixture();
    const {ctx, select, reload} = fixture;
    fixture.failed = false;
    const fetch = ctx.RequestHelper.fetchJson;
    const started = Promise.withResolvers();
    const resume = Promise.withResolvers();
    let loads = 0;
    ctx.RequestHelper.fetchJson = async url => {
        if (url === '/api/model/vrm/animations' && ++loads === 1) {
            started.resolve();
            await resume.promise;
        }
        return fetch(url);
    };
    const saving = reload();
    await started.promise;
    const picker = ctx.loadVRMAnimations(false);
    resume.resolve();
    assert.equal(await saving,true);
    assert.equal(await picker,true);
    assert.equal(loads,1);
    assert.equal(select.value,'b.vrma');
    select.value = 'a.vrma';
    await ctx.loadVRMAnimations();
    assert.equal(loads,2);
    assert.equal(select.value,'a.vrma');
});

test('an explicit VRM catalog refresh runs after a restore and a failed restore releases the picker', async () => {
    const {ctx, select} = vrmReloadFixture();
    const fetch = ctx.RequestHelper.fetchJson;
    let loads = 0;
    ctx.RequestHelper.fetchJson = async url => {
        if (++loads === 1) throw new Error('offline');
        return fetch(url);
    };
    const failed = ctx.loadVRMAnimations(false,{vrm_animation:'b.vrma'});
    const picker = ctx.loadVRMAnimations();
    assert.ok(!await failed);
    assert.ok(!await picker);
    assert.equal(loads,1);
    const restore = ctx.loadVRMAnimations(false,{vrm_animation:'b.vrma'});
    const refresh = ctx.loadVRMAnimations(true);
    assert.equal(await restore,true);
    assert.equal(await refresh,true);
    assert.equal(loads,3);
    assert.equal(select.value,'b.vrma');
});

test('a new character restore still supersedes a pending VRM motion request', async () => {
    const {ctx, select} = vrmReloadFixture();
    const older = ctx.loadVRMAnimations(false,{vrm_animation:'a.vrma'});
    const newer = ctx.loadVRMAnimations(false,{vrm_animation:'b.vrma'});
    assert.equal(await older,false);
    assert.equal(await newer,true);
    assert.equal(select.value,'b.vrma');
});

for (const initialUid of ['uid-b',null]) {
    for (const fallback of [false,true]) {
        test('ordinary VRM restore pins the first UID, initial='+initialUid+', fallback='+fallback,async()=>{
            const fixture = vrmReloadFixture();
            const {ctx,target,reload} = fixture;
            fixture.failed = false;
            const option = {value:'b.vrm',getAttribute:key=>key==='data-sub-type'?'vrm':'sister1.0.vrm'};
            const select = new EventTarget();
            select.options = [option];
            select.addEventListener('change', event=>{
                ctx.e = event;
                event.modelLoad = reload();
            });
            Object.assign(ctx,{
                linkedTarget:null,linkedUid:null,userModelSelectionGeneration:0,Event,
                currentModelType:'live3d',currentLive3dSubType:'vrm',vrmModelSelect:select,
                currentModelInfo:{path:'b.vrm'},savePositionBtn:{disabled:false},
                switchModelDisplay:async()=>true,rememberDormantLive2DModelFromCharacterConfig(){},
                InitializationTouchSet(){},updateVRMModelSelectButtonText(){},
            });
            ctx.console.warn = ()=>{};
            ctx.ModelPathHelper.findVrmOption = ()=>fallback ? null : option;
            const request = ctx.RequestHelper.fetchJson;
            const load = uid=>{
                let first = true;
                target.character_uid = uid;
                ctx.RequestHelper.fetchJson = async url=>{
                    if (url==='/api/characters' && first) {
                        first = false;
                        return {猫娘:{B:{model_type:'live3d',vrm:option.value,_reserved:{character_uid:initialUid}}}};
                    }
                    return request(url);
                };
                return ctx.loadCurrentCharacterModel(null,initialUid);
            };
            vm.runInContext(bridge.slice(bridge.indexOf('function dispatchModelManagerChange('),
                bridge.indexOf('async function suppressModelManagerChange('))
                + section('function selectDefaultLive3DModel(', 'let mmdModelLoadGeneration =')
                + section('async function loadCurrentCharacterModel(', '// 所有事件监听器已注册'),ctx);
            assert.equal(await load('replacement'),false);
            assert.equal(ctx.window._modelManagerLoadedOwner,undefined);
            assert.equal(ctx.savePositionBtn.disabled,true);
            assert.equal(ctx.currentModelInfo,null);
            assert.equal(fixture.light,undefined);
            assert.equal(await load(initialUid),true);
            assert.equal(ctx.window._modelManagerLoadedOwner.uid,initialUid);
            assert.equal(fixture.light.ambient,0.4);

            // A disappeared. Restore B even though the unnamed URL now resolves to C.
            const originalUrl = 'https://example.test/model_manager';
            const location = {href:originalUrl};
            Object.assign(ctx,{URL,location,history:{replaceState(_,title,url){location.href=String(url);}},
                savingInProgress:false,characterLoading:false,linkedSaveReceipt:null,
                rememberModelManagerCharacterNameFallback(){},
                getCharacterName:async()=>ctx.window._modelManagerCharacterName =
                    new URL(location.href).searchParams.get('lanlan_name') || 'C'});
            ctx.window._modelManagerCharacterName = 'B';
            ctx.savePositionBtn.disabled = false;
            Object.assign(target,{model_type:'live3d',vrm:option.value,lighting:{ambient:0.7}});
            vm.runInContext(section('window.previewWardrobeCharacter =','async function loadCurrentCharacterModel('),ctx);
            assert.equal(await ctx.window.previewWardrobeCharacter('A',false,'uid-a'),false);
            assert.equal(location.href,originalUrl);
            assert.equal(ctx.window._modelManagerCharacterName,'B');
            assert.equal(ctx.savePositionBtn.disabled,false);
            assert.equal(fixture.light.ambient,0.7);
        });
    }
}

for (const retry of ['recovered','offline','replaced']) {
    test('VRM switch drops the previous motion when lighting fails, retry='+retry, async () => {
        const {ctx, select, reload, target} = vrmReloadFixture();
        ctx.linkedTarget = ctx.linkedUid = null;
        ctx.e.restoreOwner = {name:'B',uid:'uid-b'};
        ctx.getCharacterName = async () => 'C';
        const fetch = ctx.RequestHelper.fetchJson;
        let reads = 0;
        ctx.RequestHelper.fetchJson = async url => {
            if (url !== '/api/characters') return fetch(url);
            if (++reads === 1 || retry === 'offline') throw new Error('offline');
            if (retry === 'replaced') target.character_uid = 'replacement';
            return {猫娘:{B:target}};
        };
        assert.equal(select.value,'a.vrma');
        assert.equal(await reload(),true);
        const expected = retry === 'recovered' ? 'b.vrma' : '_no_motion_';
        assert.equal(select.value,expected);
        assert.equal(ctx.lastVrmAnimationSelection,expected);
        assert.equal(ctx.persistedVrmAnimationValue,retry === 'recovered' ? 'b.vrma' : null);
        assert.equal(reads,2);
    });
}

test('opening the VRM picker shares a character restore even without lighting settings', async () => {
    const fixture = vrmReloadFixture();
    const {ctx,select} = fixture;
    fixture.failed = false;
    const restore = ctx.loadVRMAnimations(false,false,()=>true,{name:'B',uid:'uid-b'});
    const picker = ctx.loadVRMAnimations();
    assert.equal(await restore,true);
    assert.equal(await picker,true);
    assert.equal(select.value,'b.vrma');
});

test('ordinary VRM switch keeps the model usable without saving stale settings until recovery', async () => {
    const fixture = vrmReloadFixture();
    const {ctx, reload} = fixture;
    const writes = [];
    const read = ctx.RequestHelper.fetchJson;
    ctx.RequestHelper.fetchJson = async (url, opts) => {
        if (opts?.method !== 'PUT') return read(url);
        writes.push([url, JSON.parse(opts.body)]);
        return {success:true};
    };
    Object.assign(ctx, {
        linkedTarget:null, linkedUid:null, modelName:'b.vrm', characterName:'B',
        positionPath:'', checkedUid:undefined, savingModelType:'live3d', effectiveLive3dSubType:'vrm',
        captureSettingsSnapshot:()=>({live3d:'b.vrm'}), captureVrmLightingSnapshot:()=>({}),
        isCurrentPreview:()=>true, createModelSaveResult:status=>status
    });
    ctx.document.getElementById = id => ({
        'ambient-light-slider':{value:fixture.light?.ambient ?? 0.99},
        'main-light-slider':{value:fixture.light?.main ?? 0.99}
    })[id];
    const save = section('// An unavailable catalog is not', 'if (error?.writeUnconfirmed)').split('} catch (error) {')[0];
    const submit = () => {
        ctx.modelData = {vrm:'b.vrm',idle_animation:['/user_vrm/animation/a.vrma'],vrm_animation:'a.vrma'};
        return vm.runInContext('(async()=>{'+save+'})()',ctx);
    };
    assert.equal(await reload(),true);
    assert.equal(await submit(),'partial');
    assert.deepEqual(writes,[['/api/characters/catgirl/l2d/B',{vrm:'b.vrm'}]]);
    fixture.failed = false;
    fixture.ready = false;
    assert.equal(await reload(),true);
    assert.equal(await submit(),'partial');
    assert.equal(writes.length,2);
    fixture.ready = true;
    ctx.loadIdleAnimationOptions = async()=>false;
    assert.equal(await reload(),true);
    assert.equal(await submit(),'ok');
    assert.equal(writes[3][0],'/api/characters/catgirl/B/lighting');
    assert.equal(writes[3][1].expected_character_uid,'uid-b');
    assert.equal(writes[3][1].lighting.ambient,0.4);
    assert.equal(writes[3][1].lighting.main,2);

    // Losing settings on a later reload must invalidate a previously successful read too.
    fixture.failed = true;
    assert.equal(await reload(),true);
    assert.equal(await submit(),'partial');
    assert.equal(writes.length,5);

    // The first read still owns a model-only save if lighting is unavailable.
    ctx.window._modelManagerLoadedOwner = {name:'B',uid:'uid-b'};
    assert.equal(await submit(),'partial');
    assert.equal(writes[5][1].expected_character_uid,'uid-b');
    fixture.failed = false;
    fixture.target.character_uid = 'successor';
    assert.equal(await reload(),true);
    await assert.rejects(submit(),/loadCurrentModelFailed/);
    assert.equal(writes.length,6);
});

test('VRM reload requires target settings, replaces the prior motion and preserves same-card edits', async () => {
    const fixture = vrmReloadFixture();
    const {ctx, select, target, reload} = fixture;
    assert.equal(await reload(),false);
    fixture.failed = false;
    fixture.ready = false;
    assert.equal(await reload(),false);
    fixture.ready = true;
    assert.equal(await reload(),true);
    assert.equal(fixture.light.ambient,0.4);
    assert.equal(fixture.light.main,2);
    assert.equal(select.value,'b.vrma');
    assert.equal(ctx.persistedVrmAnimationValue,'b.vrma');
    select.value = 'a.vrma';
    await ctx.loadVRMAnimations();
    assert.equal(select.value,'a.vrma');
    delete target.vrm_animation;
    assert.equal(await reload(),true);
    assert.equal(select.value,'_no_motion_');
    assert.equal(ctx.persistedVrmAnimationValue,null);
});

test('lost PNG receipts verify the metadata pinned before PUT even after the catalog changes', async () => {
    const idle='/user_pngtuber/kitten/images/idle.png';
    const save=section('// An unavailable catalog is not', 'let lightingResult = null;');
    for (const metadata of ['', '/user_pngtuber/kitten/metadata.json']) {
        const config={idle_image:idle};
        const stored={...config,layered_metadata:metadata};
        const card={_reserved:{character_uid:'b',avatar:{model_type:'pngtuber',pngtuber:stored}}};
        let reads=0;
        const ctx={
            window:{},linkedTarget:'B',linkedUid:'b',characterName:'B',savingModelType:'pngtuber',
            positionPath:idle,effectiveLive3dSubType:'',modelData:{pngtuber:config},
            modelSelect:{selectedIndex:0,options:[{getAttribute:()=>JSON.stringify(config)}]},
            document:{getElementById:()=>null},isCurrentPreview:()=>true,
            RequestHelper:{fetchJson:async(url,opts)=>{
                if (opts.method==='PUT') {
                    assert.equal(JSON.parse(opts.body).expected_pngtuber_metadata,metadata);
                    throw Error('lost response');
                }
                assert.equal(opts.cache,'no-store');
                if (url==='/api/characters') return {'猫娘':{B:card}};
                assert.equal(url,'/api/characters/catgirl/B/pngtuber_metadata?idle_image='+encodeURIComponent(idle));
                reads++;
                return {success:true,idle_image:idle,metadata};
            }}
        };
        vm.runInNewContext(section('function pngtuberBindingKey(', 'function pngtuberAssetReady('),ctx);
        await assert.rejects(vm.runInNewContext('(async()=>{'+save+'})()',ctx),/lost response/);
        const receipt={name:'B',type:'pngtuber',uid:'b',result:{status:'unconfirmed',details:ctx.linkDetails}};
        assert.equal(await ctx.verifyTransferDestination(receipt),true);
        assert.equal(ctx.linkDetails.expectedBinding.metadata,metadata);
        assert.equal(ctx.linkDetails.expectedBinding.pngtuber.layered_metadata,undefined);
        stored.layered_metadata='/user_pngtuber/kitten/metadata.pngtube-remix.json';
        assert.equal(await ctx.verifyTransferDestination(receipt),false);
        stored.layered_metadata=metadata;
        card._reserved.character_uid='other';
        assert.equal(await ctx.verifyTransferDestination(receipt),false);
        assert.equal(reads,1,'verification must not probe the changed filesystem');
    }
});

for (const mode of ['live2d','vrm','mmd','pngtuber']) {
    const type = ['vrm','mmd'].includes(mode) ? 'live3d' : mode;
    const subType = type === 'live3d' ? mode : 'vrm';
    test('legacy '+mode+' links check the exact binding while both sides lack a UID', async () => {
        const {ctx,data}=await stageCollectionLink([],false,type,null);
        const path='/model';
        const pngtuber={idle_image:path};
        const avatar={model_type:type,live3d_sub_type:subType,[subType]:{model_path:path},pngtuber};
        const expectedBinding={characterName:'B',modelType:type,subType,path,pngtuber};
        const receipt={name:'B',type,uid:null,result:{details:{expectedBinding}}};
        const live={success:true,catgirl_name:'B',character_uid:null,model_type:type,model_name:'model',model_info:{path}};
        const card={_reserved:{avatar}};
        ctx.URLSearchParams=URLSearchParams;
        ctx.RequestHelper.fetchJson=async url=>url==='/api/characters'?{'猫娘':{B:card}}:live;
        vm.runInNewContext(section('function pngtuberBindingKey(', 'function pngtuberAssetReady('),ctx);
        assert.equal(await ctx.verifyTransferDestination({...receipt,uid:'known'}),'missingUid');
        card._reserved.character_uid=live.character_uid='new-b';
        assert.equal(await ctx.verifyTransferDestination(receipt),false);
        delete card._reserved.character_uid;
        live.character_uid=null;
        avatar[subType].model_path=live.model_info.path='/another';
        avatar.pngtuber={idle_image:'/another'};
        assert.equal(await ctx.verifyTransferDestination(receipt),false);
        avatar[subType].model_path=live.model_info.path=path;
        avatar.pngtuber=pngtuber;
        assert.equal(await ctx.verifyTransferDestination(receipt),true);
        const result = {};
        const original=data.get('A');
        assert.equal(ctx.window.commitWardrobeTransfer('B',null,result),true);
        const published=data.get('B');
        assert.equal(data.get('A'),original);
        data.set('B','[]');
        assert.equal(result.finishSource(),false);
        assert.equal(data.get('A'),original);
        data.set('B',published);
        data.set('A','external');
        assert.equal(result.finishSource(),false);
        assert.equal(data.get('A'),'external');
        data.set('A',original);
        assert.equal(result.finishSource(),true);
        assert.equal(data.get('A'),'[]');
        assert.ok(JSON.parse(data.get('B'))[0].keys.includes('alternate'));
    });

    for (const scenario of ['committed','lost-reply','orphaned','rebind-during-cleanup','switch-during-cleanup','edit-during-cleanup',
        ...(mode==='vrm'?['clear-during-reload','edit-during-reload','revert-during-reload','motion-during-reload']:[])]) test(mode+' linked save retry: '+scenario, async t => {
        const staged=await stageCollectionLink([],false,type);
        const checks=[];
        let destination, save, server, available=false, fallback=false;
        const avatar = () => ({model_type:type, live3d_sub_type:subType, [subType]:{model_path:server},
            pngtuber:{idle_image:'same.png', talking_image:server}});
        const writes=[], reads=[], notices=[];
        const window={
            _modelManagerCharacterName:'B', hasUnsavedChanges:true,
            commitWardrobeTransfer(name,uid,result){
                writes.push('transfer');
                return staged.ctx.window.commitWardrobeTransfer(name,uid,result);
            },
            refreshWardrobeBindings(){writes.push('refresh');}
        };
        const ctx={
            window, linkedTarget:'B', linkedUid:'uid-b', linkedSaveReceipt:null,
            URLSearchParams,
            RequestHelper:{fetchJson:async (url,options)=>{
                checks.push([url,options.cache,options.method]);
                if (destination instanceof Error) throw destination;
                if (url==='/api/characters/current_live2d_model?catgirl_name=B') {
                    return {success:true,catgirl_name:'B',model_name:'model',
                        character_uid:destination?._reserved?.character_uid || destination?.character_uid || null,
                        model_type:destination?._reserved?.avatar?.model_type || destination?.model_type,
                        model_info:{path:server,is_fallback:fallback || !destination}};
                }
                return {'猫娘':destination ? {B:destination} : {}};
            }},
            currentModelType:type, currentLive3dSubType:subType, currentModelInfo:{name:'first'},
            vrmModelSelect:{value:'first'}, live2dModel:{scale:{}}, live2DPreferencePath:()=>'/first',
            live2dPreviewStillCurrent:()=>true, getCharacterName:async()=>'B', rememberModelManagerCharacterNameFallback(){},
            userModelSelectionGeneration:1, modelDisplaySwitchGeneration:1, live2dModelLoadGeneration:1,
            savePositionBtn:{disabled:false,addEventListener(_,fn){save=fn;}}, savingInProgress:false,
            modelSaveBlocked:()=>false, optionalPNGTuberSelectionReadyToSave:()=>true, isVrmUploadPreview:()=>false,
            restorePendingParameterEditorSaveState:async()=>false, clearPendingParameterEditorSaveState(){},
            snapshotsEqual, captureSettingsSnapshot:()=>({}), modelSelectionChanged:()=>false, isModelManagerSaveContextCurrent:()=>true,
            captureModelManagerSaveContext:()=>({characterName:'B',modelType:type}),
            showStatus(){}, showModelManagerToast:msg=>{notices.push(msg);}, t:key=>key,
            recordModelManagerSave(){writes.push('record');}, notifyModelManagerCardSaved(){writes.push('notify');},
            saveModelToCharacter:async name=>{
                writes.push(name);
                server=name;
                return {status:scenario==='lost-reply'?'unconfirmed':'ok',details:{characterName:'B',expectedBinding:{
                    characterName:'B', modelType:type, subType, path:name,
                    pngtuber:{idle_image:'same.png',talking_image:name}
                }}};
            },
            loadCurrentCharacterModel:async (binding,uid)=>{
                assert.equal(uid,'uid-b');
                reads.push(binding.path);
                if (!available && type==='live2d') {
                    ctx.live2dModel=null;
                    ctx.currentModelInfo=null;
                    ctx.savePositionBtn.disabled=true;
                }
                return available && server===binding.path;
            },
            console:{error:(_,error)=>{throw error;}}
        };
        vm.runInNewContext(section('function pngtuberBindingKey(', 'function pngtuberAssetReady(')
            + section("savePositionBtn.addEventListener('click', async () => {",'// 情感配置伴生'),ctx);
        const originalSource=staged.data.get('A');
        if (scenario.endsWith('-during-reload')) {
            available=true;
            destination={_reserved:{character_uid:'uid-b',get avatar(){return avatar();}}};
            const fixture=vrmReloadFixture();
            fixture.failed=false;
            const reload=fixture.ctx;
            const defaults=['wait01.vrma'];
            const saved=scenario==='edit-during-reload' ? defaults : ['saved.vrma'];
            if (saved!==defaults) fixture.target.idle_animation=saved[0];
            const catalog=['other.vrma'];
            const selected=useVrmIdlePicker(t,reload,catalog);
            await reload.loadIdleAnimationOptions();
            reload.vrmAdmittedSelectionLoad=reload.selectionJob;
            const motionEdit=scenario==='motion-during-reload';
            if (motionEdit) {
                const picker=reload.document.createElement('select');
                reload.vrmAnimationSelect=picker;
                picker.innerHTML='<option>b.vrma</option><option>a.vrma</option>';
                vm.runInContext(section('// VRM 动作选择事件 - 首次点击时加载动作列表',
                    '// 更新VRM动作播放按钮图标'),reload);
                reload.loadVrmMotionCatalog=async()=>{
                    picker.value='a.vrma';
                    picker.dispatchEvent(new reload.document.defaultView.Event('change'));
                    return [];
                };
            }
            const loadOptions=reload.loadIdleAnimationOptions;
            reload.loadIdleAnimationOptions=async()=>{
                if (motionEdit) return loadOptions();
                const input=reload.document.querySelector('input');
                input.click();
                if (scenario==='clear-during-reload') input.click();
                catalog.splice(0,1,...defaults);
                return loadOptions();
            };
            const edited=scenario==='clear-during-reload' ? [] : ['other.vrma'];
            ctx.captureSettingsSnapshot=()=>({
                idleAnimation:JSON.stringify(selected()),vrmAnimation:reload.vrmAnimationSelect.value
            });
            ctx.loadCurrentCharacterModel=async (binding,uid,savedControls)=>{
                reload.e.restoreOwner={name:'B',uid,savedControls};
                return fixture.reload();
            };
            staged.ctx.RequestHelper.fetchJson=async()=>{
                if (scenario==='revert-during-reload') reload.setSelectedIdleAnimations('vrm-idle-animation-multiselect',saved);
                return {'猫娘':{B:destination}};
            };
            await save();
            const dirty=scenario!=='revert-during-reload';
            assert.equal(ctx.linkedTarget,null);
            assert.deepEqual(selected(),dirty && !motionEdit ? edited : saved);
            assert.equal(window._savedModelSnapshot.idleAnimation,JSON.stringify(saved));
            assert.equal(reload.vrmAnimationSelect.value,motionEdit?'a.vrma':'b.vrma');
            assert.equal(window._savedModelSnapshot.vrmAnimation,'b.vrma');
            assert.equal(window.hasUnsavedChanges,dirty);
            assert.equal(notices.at(-1),dirty?'wardrobe.unsaved':'wardrobe.saved');
            return;
        }
        if (scenario==='edit-during-cleanup') {
            available=true;
            destination={_reserved:{character_uid:'uid-b',get avatar(){return avatar();}}};
            const field={live2d:'live2dIdleAnimation',vrm:'ambient',mmd:'mmdExposure',pngtuber:'pngPlacement'}[mode];
            const controls={'motion-select':{},'ambient-light-slider':{},'mmd-exposure-slider':{}};
            const config={scale:1,offset_x:0,offset_y:0};
            window.pngtuberManager={config};
            window._modelManagerCurrentAvatarType=type;
            Object.assign(ctx,{document:{getElementById:id=>controls[id]},CustomEvent:class {},
                markModelChangedForCardFacePrompt(){},modelManagerText:key=>key});
            window.dispatchEvent=()=>{};
            vm.runInNewContext(bridge.slice(bridge.indexOf('function _getSelectedIdleAnimationsGlobal('),
                bridge.indexOf('function modelSelectionChanged(')) +
                section('function mergePNGTuberConfigForSave(', 'let wardrobeInitialLayout'),ctx);
            let restored;
            const load=ctx.loadCurrentCharacterModel;
            ctx.loadCurrentCharacterModel=async (...args)=>{
                for (const control of Object.values(controls)) control.value='restored';
                config.scale=1.1;
                restored=ctx.captureSettingsSnapshot();
                return load(...args);
            };
            staged.ctx.RequestHelper.fetchJson=async()=>{
                if (type==='pngtuber') {
                    config.offset_x=24;
                    window.stageModelManagerPNGTuberPlacement(config);
                } else {
                    const id={live2d:'motion-select',vrm:'ambient-light-slider',mmd:'mmd-exposure-slider'}[mode];
                    controls[id].value='edited';
                    window.hasUnsavedChanges=true;
                }
                return {'猫娘':{B:destination}};
            };
            await save();
            assert.equal(staged.data.get('A'),'[]');
            assert.equal(ctx.linkedSaveReceipt,null);
            assert.equal(ctx.linkedTarget,null);
            assert.equal(window.hasUnsavedChanges,true);
            assert.equal(window._savedModelSnapshot[field],restored[field]);
            assert.notEqual(ctx.captureSettingsSnapshot()[field],restored[field]);
            assert.equal(notices.at(-1),'wardrobe.unsaved');
            return;
        }
        if (scenario==='rebind-during-cleanup') {
            available=true;
            destination={_reserved:{character_uid:'uid-b',get avatar(){return avatar();}}};
            let rechecks=0;
            staged.ctx.RequestHelper.fetchJson=async()=>{
                if (!rechecks++) {
                    assert.equal(staged.data.get('A'),'[]');
                    server='another-window';
                }
                return {'猫娘':{A:{},B:destination}};
            };
            await save();
            assert.equal(server,'another-window');
            assert.equal(staged.data.get('A'),originalSource);
            assert.equal(window.hasUnsavedChanges,true);
            assert.equal(window._savedModelSnapshot,null);
            assert.equal(ctx.linkedSaveReceipt.transferComplete,true);
            assert.equal(notices.includes('wardrobe.saved'),false);
            writes.length=0;
            await save();
            assert.deepEqual(writes,[]);
            assert.equal(server,'another-window');
            server='first';
            await save();
            assert.equal(staged.data.get('A'),'[]');
            assert.equal(ctx.linkedSaveReceipt,null);
            assert.equal(notices.at(-1),'wardrobe.saved');
            assert.deepEqual(writes,[]);
            return;
        }
        if (scenario==='switch-during-cleanup') {
            available=true;
            destination={_reserved:{character_uid:'uid-b',get avatar(){return avatar();}}};
            let rechecks=0;
            staged.ctx.RequestHelper.fetchJson=async()=>{
                // Change the picker during the final owner read, after source removal.
                rechecks++;
                ctx.currentModelInfo={name:'second'};
                ctx.vrmModelSelect.value='second';
                ctx.userModelSelectionGeneration++;
                staged.ctx.selected='alternate';
                staged.ctx.commitChoice({key:'alternate'},{owner:'B',family:type,group:staged.ctx.ownedGroup()});
                return {'猫娘':{B:destination}};
            };
            await save();
            assert.equal(rechecks,1);
            assert.equal(staged.data.get('A'),'[]');
            assert.equal(JSON.parse(staged.data.get('B'))[0].last,'alternate');
            assert.equal(window.hasUnsavedChanges,true);
            assert.equal(ctx.linkedUid,'uid-b');
            assert.equal(notices.includes('wardrobe.saved'),false);
            await save();
            assert.equal(notices.at(-1),'wardrobe.saved');
            assert.equal(rechecks,1);
            assert.deepEqual(reads,['first','second']);
            assert.equal(ctx.linkedTarget,null);
            assert.equal(ctx.linkedUid,null);
            assert.equal(ctx.linkedSaveReceipt,null);
            assert.equal(window.hasUnsavedChanges,false);
            return;
        }
        if (scenario==='lost-reply') {
            await save();
            assert.deepEqual(writes,['first']);
            assert.equal(notices.at(-1),'wardrobe.checkBinding');
            server='another-window';
            destination={_reserved:{character_uid:'uid-b',get avatar(){return avatar();}}};
            await save();
            assert.equal(notices.at(-1),'wardrobe.checkBinding');
            assert.deepEqual(writes,['first']);
            assert.equal(server,'another-window');
            assert.equal(staged.data.get('A'),originalSource);
            server='first';
            available=true;
            await save();
            assert.deepEqual(writes,['first','record','notify','transfer','refresh']);
            assert.equal(notices.at(-1),'wardrobe.saved');
            assert.equal(ctx.linkedSaveReceipt,null);
            return;
        }
        // B was replaced after the first PUT, before its response arrived.
        // Both storage revisions still match: the owner check alone must block the move.
        server='first';
        destination={_reserved:{character_uid:'new-b',avatar:avatar()}};
        await save();
        assert.deepEqual(writes,['first','record','notify']);
        const url = type==='live2d' ? '/api/characters/current_live2d_model?catgirl_name=B' : '/api/characters';
        assert.deepEqual(checks.splice(0),[[url,'no-store',undefined]]);
        assert.equal(staged.data.get('A'),originalSource);
        assert.equal(staged.data.get('B'),staged.prior);
        assert.equal(notices.at(-1),'cloudsave.error.localCharacterChanged');
        assert.equal(ctx.linkedSaveReceipt.transferComplete,false);
        assert.equal(window.hasUnsavedChanges,true);
        assert.deepEqual(reads,[]);
        writes.length=0;
        // A successful PUT can also be followed by a conflict in local storage.
        destination={_reserved:{character_uid:'uid-b',avatar:avatar()}};
        staged.data.set('B','[]');
        await save();
        assert.deepEqual(writes,['transfer']);
        assert.deepEqual(checks.splice(0),[[url,'no-store',undefined]]);
        assert.equal(notices.at(-1),'wardrobe.transferConflict');
        assert.equal(ctx.linkedSaveReceipt.transferComplete,false);
        writes.length=0;
        const sourceBefore=staged.data.get('A');
        const receipt=ctx.linkedSaveReceipt;
        // The picker still has the old UID. Do not move a collection into
        // an orphaned partition if B was deleted or recreated elsewhere.
        for (destination of [null,{}, {_reserved:{character_uid:'new-b',avatar:avatar()}}, new Error('offline')]) {
            await save();
            assert.equal(ctx.linkedSaveReceipt,receipt);
            assert.equal(staged.data.get('A'),sourceBefore);
            assert.equal(staged.data.get('B'),'[]');
            assert.deepEqual(writes,[]);
            assert.deepEqual(reads,[]);
            assert.equal(notices.at(-1),destination instanceof Error
                ? 'wardrobe.retry' : destination && !destination._reserved
                    ? 'wardrobe.missingUid' : 'cloudsave.error.localCharacterChanged');
        }
        // A retained path for an inactive type (or 3D subtype) is not the binding.
        destination={character_uid:'uid-b',...avatar(),model_type:type==='live3d' ? type : 'live3d',
            live3d_sub_type:subType==='mmd' ? 'vrm' : 'mmd'};
        await save();
        assert.equal(notices.at(-1),'cloudsave.error.localCharacterChanged');
        assert.deepEqual(writes,[]);
        assert.equal(staged.data.get('A'),sourceBefore);
        // An unchanged UID does not prove that the original binding is still current.
        server='another-window';
        destination={_reserved:{character_uid:'uid-b',avatar:avatar()}};
        await save();
        assert.equal(notices.at(-1),'cloudsave.error.localCharacterChanged');
        assert.equal(staged.data.get('A'),sourceBefore);
        assert.equal(staged.data.get('B'),'[]');
        assert.deepEqual(writes,[]);
        assert.equal(server,'another-window');
        server='first';
        destination={character_uid:'uid-b',...avatar()};
        if(type==='live2d') {
            fallback=true;
            await save();
            assert.deepEqual(writes,[]);
            assert.equal(staged.data.get('A'),sourceBefore);
            fallback=false;
        }
        staged.data.set('A','[]');
        await save();
        assert.deepEqual(writes,['transfer']);
        assert.equal(server,'first');
        assert.deepEqual(reads,[]);
        writes.length=0;
        staged.data.set('A',sourceBefore);
        destination={_reserved:{character_uid:'uid-b',avatar:avatar()}};
        await save();
        assert.deepEqual(writes,['transfer','refresh']);
        assert.equal(ctx.linkedSaveReceipt.groupSaved,true);
        assert.equal(ctx.savePositionBtn.disabled,false);
        assert.equal(staged.data.get('A'),originalSource);
        writes.length=0;
        available=true;
        server='another-window';
        ctx.getCharacterName=async()=>'other';
        await save();
        assert.deepEqual(reads,['first']);
        ctx.getCharacterName=async()=>'B';
        await save();
        assert.equal(server,'another-window');
        assert.deepEqual(reads,['first','first']);
        assert.deepEqual(writes,[]);
        assert.equal(ctx.linkedUid,'uid-b');
        assert.equal(notices.at(-1),'wardrobe.groupSavedPreviewFailed');

        const cleanup=ctx.linkedSaveReceipt.cleanup;
        assert.equal(typeof cleanup.finishSource,'function');
        // Explicit selection starts a new binding even for the same card.
        ctx.currentModelInfo={name:'second'};
        ctx.live2dModel={scale:{}};
        ctx.vrmModelSelect.value='second';
        destination={_reserved:{character_uid:'uid-b',get avatar(){return avatar();}}};
        ctx.userModelSelectionGeneration++;
        available=false;
        await save();
        assert.deepEqual(writes,['second','record','notify','transfer','refresh']);
        // The real transfer function has consumed the draft and returns undefined.
        assert.equal(ctx.linkedSaveReceipt.cleanup,cleanup);
        assert.equal(ctx.linkedSaveReceipt.result.details.expectedBinding.path,'second');
        assert.equal(ctx.linkedSaveReceipt.selection,ctx.userModelSelectionGeneration);
        assert.equal(notices.at(-1),'wardrobe.groupSavedPreviewFailed');
        assert.equal(ctx.savePositionBtn.disabled,false);
        writes.length=0;
        if(scenario==='orphaned') {
            const src=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
            Object.assign(staged.ctx,{location:{search:'?lanlan_name=B'},URLSearchParams,roster:{}});
            vm.runInNewContext(src.slice(src.indexOf('window.wardrobeCanSave ='),src.indexOf('function openCards(')),staged.ctx);
            window.wardrobeCanSave=staged.ctx.window.wardrobeCanSave;
            staged.ctx.RequestHelper.fetchJson=async()=>({'猫娘':{A:{character_uid:'uid-a'}}});
            const store=staged.ctx.localStorage;
            const get=store.getItem;
            store.getItem=()=>{throw Error('storage unavailable');};
            await save();
            assert.equal(notices.at(-1),'wardrobe.sourceRecoveryFailed');
            assert.equal(staged.data.get('A'),originalSource);
            store.getItem=get;
            await save();
            assert.equal(notices.at(-1),'wardrobe.sourceRestored');
            assert.equal(staged.data.get('A'),originalSource);
            assert.deepEqual(writes,[]);
            return;
        }
        available=true;
        server='third';
        await save();
        assert.equal(server,'third');
        assert.equal(ctx.linkedUid,'uid-b');
        server='second';
        await save();
        assert.deepEqual(reads,['first','first','second','second','second']);
        assert.deepEqual(checks,Array(type==='live2d'?12:11).fill([url,'no-store',undefined]));
        assert.deepEqual(writes,[]);
        assert.equal(ctx.linkedUid,null);
        assert.equal(ctx.linkedSaveReceipt,null);
        assert.equal(notices.at(-1),'wardrobe.saved');
    });
}

for (const type of ['live2d','live3d','pngtuber']) {
    test(type+' linked save exits binding mode after a concurrent destination addition', async () => {
        const {ctx,data}=await stageCollectionLink([],false,type,'uid-b',true);
        const key=ctx.groupKey('B');
        const sibling={name:'external',keys:['other']};
        let latest;
        const notices=[];
        Object.assign(ctx,{
            retry:null,restoreOnly:false,selectionGeneration:1,modelSavedAtLeastPartially:true,
            saveContextStillCurrent:true,bindingOnly:true,modelFullySaved:true,linkedTarget:'B',
            linkedUid:'uid-b',linkedSaveReceipt:null,saveContext:{characterName:'B',modelType:type},
            currentReceipt:()=>ctx.linkedSaveReceipt,isCurrentPreview:()=>true,
            modelSaveResult:{details:{}},shouldOfferCardFace:false,verifyTransferDestination:async()=>true,
            showStatus(){},showModelManagerToast:key=>notices.push(key),t:key=>key,snapshotsEqual, captureSettingsSnapshot:()=>({}),
            loadCurrentCharacterModel:async()=>{
                const entries=JSON.parse(data.get(key));
                if (type==='live3d') entries[0].last='alternate';
                if (type==='pngtuber') entries[0].keys.push('external-skin');
                latest=JSON.stringify([...entries,sibling]);
                data.set(key,latest);
                return true;
            }
        });
        const code=section('function rememberLinkedResult()', 'if (modelFullySaved && saveContextStillCurrent)');
        await vm.runInNewContext('(async()=>{'+code+'})()',ctx);
        assert.equal(notices.at(-1),'wardrobe.saved');
        assert.equal(ctx.linkedTarget,null);
        assert.equal(ctx.linkedUid,null);
        assert.equal(ctx.linkedSaveReceipt,null);
        assert.equal(data.get(ctx.groupKey('A')),'[]');
        assert.equal(data.get(key),latest);
        assert.equal(ctx.groupSnapshot.raw,latest);
        assert.equal(ctx.persistGroups(),true);
        assert.deepEqual(JSON.parse(data.get(key)).at(-1),sibling);
    });
}

for (const change of ['removed','reassigned','duplicate','overlap','invalid']) {
    test('cleanup retains the source on a conflicting destination revision: '+change, async () => {
        const {ctx,data}=await stageCollectionLink([],false,'live2d','uid-b',true);
        const source=data.get(ctx.groupKey('A'));
        const key=ctx.groupKey('B');
        const result={};
        assert.equal(ctx.window.commitWardrobeTransfer('B','uid-b',result),true);
        const published=data.get(key);
        const entries=JSON.parse(published);
        if (change==='removed') entries.splice(0,1);
        if (change==='reassigned') entries[0].keys=entries[0].keys.filter(k=>k!=='alternate');
        if (change==='duplicate') entries.push({card:'B',name:'other',keys:['other']});
        if (change==='overlap' || change==='reassigned') entries.push({name:'other',keys:['alternate']});
        const latest=change==='invalid'?'broken':JSON.stringify(entries);
        data.set(key,latest);
        assert.equal(result.finishSource(),false);
        assert.equal(data.get(ctx.groupKey('A')),source);
        assert.equal(data.get(key),latest);
        // A retry must recheck the repaired destination, without republishing.
        const repaired=JSON.stringify([...JSON.parse(published),{name:'extra',keys:['k']}]);
        data.set(key,repaired);
        assert.equal(result.finishSource(),true);
        assert.equal(data.get(key),repaired);
        assert.equal(data.get(ctx.groupKey('A')),'[]');
    });
}

test('a deferred cleanup cannot adopt a foreign destination revision after a reload and local edit', async () => {
    const {ctx,data}=await stageCollectionLink([],false,'live2d',null);
    const original=data.get('A');
    const result={};
    assert.equal(ctx.window.commitWardrobeTransfer('B',null,result),true);
    const foreign=JSON.parse(data.get('B'));
    foreign[0].keys.push('foreign');
    data.set('B',JSON.stringify(foreign));
    ctx.loadGroups();
    ctx.commitChoice({key:'alternate'},{owner:'B',family:'live2d',group:ctx.ownedGroup()});
    assert.equal(result.finishSource(),false);
    assert.equal(data.get('A'),original);
    assert.ok(JSON.parse(data.get('B'))[0].keys.includes('foreign'));
});

test('a legacy transfer keeps the original through a failed preview and rechecks before cleanup', async () => {
    const {ctx,data}=await stageCollectionLink([],false,'live2d',null);
    const source=data.get('A');
    const notices=[];
    let ready=false, matches=true;
    Object.assign(ctx,{
        retry:null, restoreOnly:false, selectionGeneration:1, modelSavedAtLeastPartially:true,
        saveContextStillCurrent:true, bindingOnly:true, modelFullySaved:true, linkedTarget:'B',
        linkedUid:null, linkedSaveReceipt:null, saveContext:{characterName:'B',modelType:'live2d'},
        currentReceipt:()=>ctx.linkedSaveReceipt, isCurrentPreview:()=>true,
        modelSaveResult:{details:{}}, shouldOfferCardFace:false, verifyTransferDestination:async()=>matches,
        showStatus(){}, showModelManagerToast:key=>notices.push(key), t:key=>key, snapshotsEqual, captureSettingsSnapshot:()=>({}),
        loadCurrentCharacterModel:async()=>ready
    });
    const code=section('function rememberLinkedResult()', 'if (modelFullySaved && saveContextStillCurrent)');
    const reload=()=>vm.runInNewContext('(async()=>{'+code+'})()',ctx);
    await reload();
    assert.equal(data.get('A'),source);
    ctx.retry=ctx.linkedSaveReceipt;
    ctx.restoreOnly=true;
    matches=false;
    ready=true;
    await reload();
    assert.equal(notices.at(-1),'wardrobe.sourceCleanupPending');
    assert.equal(data.get('A'),source);
    matches=true;
    // A skin change persists last, including after a round trip through another picker.
    ctx.commitChoice({key:'alternate'},{owner:'B',family:'live2d',group:ctx.ownedGroup()});
    assert.equal(JSON.parse(data.get('B'))[0].last,'alternate');
    ctx.loadGroups();
    ctx.commitChoice({key:'original'},{owner:'B',family:'live2d',group:ctx.ownedGroup()});
    ctx.retry=null;
    ctx.restoreOnly=false;
    ctx.selectionGeneration++;
    await reload();
    assert.equal(notices.at(-1),'wardrobe.saved');
    assert.equal(data.get('A'),'[]');
    assert.equal(ctx.linkedTarget,null);
    assert.equal(ctx.linkedSaveReceipt,null);
});

test('restore-only retry rechecks an owner that existed on the first failed preview', async () => {
    const {ctx,data,group}=await stageCollectionLink();
    const notices=[];
    const cards={A:{character_uid:'uid-a'},B:{character_uid:'uid-b'}};
    let reads=0;
    ctx.RequestHelper.fetchJson=async()=>{reads++;return {'猫娘':cards};};
    Object.assign(ctx,{
        retry:null, restoreOnly:false, selectionGeneration:1, modelSavedAtLeastPartially:true,
        saveContextStillCurrent:true, bindingOnly:true, modelFullySaved:true, linkedTarget:'B',
        linkedUid:'uid-b', linkedSaveReceipt:null, saveContext:{characterName:'B',modelType:'live2d'},
        currentReceipt:()=>ctx.linkedSaveReceipt, isCurrentPreview:()=>true,
        modelSaveResult:{details:{}}, shouldOfferCardFace:false, verifyTransferDestination:async()=>true,
        showStatus(){}, showModelManagerToast:key=>notices.push(key), t:key=>key,
        loadCurrentCharacterModel:async()=>false
    });
    const code=section('function rememberLinkedResult()', 'if (modelFullySaved && saveContextStillCurrent)');
    const reload=()=>vm.runInNewContext('(async()=>{'+code+'})()',ctx);
    await reload();
    assert.deepEqual(JSON.parse(data.get('A')),[group]);
    const published=data.get('B');
    delete cards.B;
    ctx.retry=ctx.linkedSaveReceipt;
    ctx.restoreOnly=ctx.retry.transferComplete;
    ctx.window.commitWardrobeTransfer=()=>assert.fail('must not repeat transfer');
    await reload();
    assert.equal(reads,2);
    assert.deepEqual(JSON.parse(data.get('A')),[group]);
    assert.equal(data.get('B'),published);
    assert.deepEqual(notices,['wardrobe.groupSavedPreviewFailed','wardrobe.sourceRestored']);
    data.set('A','[]');
    await reload();
    assert.equal(reads,3);
    assert.equal(notices.at(-1),'wardrobe.sourceRecoveryFailed');
    assert.equal(data.get('A'),'[]');
});

test('failed preview keeps the original group when a new character has taken the name', async () => {
    const {ctx,data,group}=await stageCollectionLink();
    const notices=[];
    Object.assign(ctx,{
        retry:null, restoreOnly:false, selectionGeneration:1, modelSavedAtLeastPartially:true,
        saveContextStillCurrent:true, bindingOnly:true, modelFullySaved:true, linkedTarget:'B',
        linkedUid:'uid-b', linkedSaveReceipt:null, saveContext:{characterName:'B',modelType:'live2d'},
        currentReceipt:()=>ctx.linkedSaveReceipt, isCurrentPreview:()=>true,
        modelSaveResult:{details:{}}, shouldOfferCardFace:false, verifyTransferDestination:async()=>true,
        showStatus(){}, showModelManagerToast:key=>notices.push(key), t:key=>key,
        loadCurrentCharacterModel:async()=>{
            assert.deepEqual(JSON.parse(data.get('A')),[group]);
            ctx.RequestHelper.fetchJson=async()=>({'猫娘':{A:{character_uid:'uid-a'},B:{character_uid:'new-b'}}});
            return false;
        }
    });
    const code=section('function rememberLinkedResult()', 'if (modelFullySaved && saveContextStillCurrent)');
    await vm.runInNewContext('(async()=>{'+code+'})()',ctx);
    assert.deepEqual(JSON.parse(data.get('A')),[group]);
    assert.deepEqual(notices,['wardrobe.sourceRestored']);
    assert.equal(ctx.linkedUid,'uid-b');
    assert.equal(ctx.linkedSaveReceipt.transferComplete,true);
});

test('transfer preserves the source until a confirmed matching link and successful reload ends link mode', async () => {
    const { ctx, data, prior, group } = await stageCollectionLink();
    assert.equal(ctx.persistGroups(),true);
    assert.equal(data.get('B'),prior);
    Object.assign(ctx, {restoreOnly:false,selectionGeneration:1,modelSavedAtLeastPartially:true,saveContextStillCurrent:true,bindingOnly:true,modelFullySaved:true,
        linkedTarget:'B',linkedUid:'uid-b',linkedSaveReceipt:null,saveContext:{characterName:'B',modelType:'live2d',modelKey:'catalog'}, isCurrentPreview:()=>true,
        retry:null, currentReceipt:()=>ctx.linkedSaveReceipt, verifyTransferDestination:async()=>true,
        modelSaveResult:{details:{workshopEntry:'entry'}}, shouldOfferCardFace:true,markModelChangedForCardFacePrompt(){},
        showStatus(){}, showModelManagerToast:message=>notices.push(message), t:key=>key, snapshotsEqual, captureSettingsSnapshot:()=>({}), currentModelInfo:{path:'entry'}});
    const notices=[];
    const code = section('function rememberLinkedResult()', 'if (modelFullySaved && saveContextStillCurrent)');
    const reload = async success => {
        ctx.retry = ctx.linkedSaveReceipt;
        ctx.restoreOnly = ctx.linkedSaveReceipt?.transferComplete === true;
        ctx.loadCurrentCharacterModel = async () => success;
        await vm.runInNewContext('(async () => {' + code + '})()',ctx);
    };
    ctx.modelSavedAtLeastPartially = false;
    await reload(false);
    assert.equal(data.get('B'),prior);
    assert.deepEqual(JSON.parse(data.get('A')), [group]);
    ctx.modelSavedAtLeastPartially = true;
    data.set('B', '[]');
    await reload(true);
    assert.equal(ctx.linkedUid,'uid-b');
    assert.equal(ctx.window.hasUnsavedChanges,true);
    assert.equal(data.get('B'),'[]');
    assert.deepEqual(notices,['wardrobe.transferConflict']);
    data.set('B',prior);
    await reload(false);
    assert.equal(notices.at(-1),'wardrobe.groupSavedPreviewFailed');
    const committed=data.get('B');
    assert.equal(JSON.parse(committed)[0].card, 'B');
    await reload(false);
    assert.equal(notices.at(-1),'wardrobe.groupSavedPreviewFailed');
    assert.equal(ctx.restoreOnly,true);
    assert.equal(data.get('B'),committed);
    assert.deepEqual(JSON.parse(data.get('A')),[group]);
    assert.equal(ctx.linkedUid,'uid-b');
    ctx.window.live2dManager = {_lastLoadedModelPath:'entry'};
    await reload(true);
    assert.equal(data.get('A'),'[]');
    assert.equal(ctx.linkedUid,null);
    assert.equal(ctx.linkedSaveReceipt,null);
    assert.equal(ctx.saveContext.modelKey,'entry');
    assert.equal(notices.at(-1),'wardrobe.saved');
});

for (const type of ['live2d','live3d','pngtuber']) {
    test(type+' only prefers a manual choice from this session to the saved skin', () => {
        const src = fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/wardrobe.js'),'utf8');
        const options = [{key:'X'}, {key:'Y',selected:true}];
        const group = {keys:['X','Y'],last:'Y'};
        const ctx = {target:'A', switching:false, family:()=>type, wide:{matches:true},
            catalog:()=>options, initGroups(){}, ownedGroup:()=>group, modelKey:o=>o.key,
            groups:[group], groupKey:name=>name, persistGroups:()=>true, sync(){},
            window:{wardrobeStagedOption:()=>null,hasUnsavedChanges:true}, savedOptions:()=>[options[0]]};
        vm.runInNewContext(src.slice(src.indexOf('    window.wardrobeStagedOption ='),src.indexOf('function translateIntent('))
            +src.slice(src.indexOf('function commitChoice('),src.indexOf('function binding(name)')),ctx);
        ctx.pendingTransfer=null;
        const preferred=()=>ctx.window.wardrobePreferredOption(type);
        const choice={owner:'A',family:type,group};
        assert.equal(preferred(),options[0]);
        ctx.commitChoice(options[1],{...choice,automatic:true});
        assert.equal(preferred(),options[0]);
        ctx.commitChoice(options[1],choice);
        assert.equal(preferred(),options[1]);
        ctx.target='B';
        assert.equal(preferred(),options[0]);
        ctx.target='A';
        ctx.window.clearWardrobeManualOptions();
        assert.equal(preferred(),options[0]);
        ctx.switching=true;
        assert.equal(preferred(),null);
    });
}

function cardRefreshFixture(document) {
    const src = fs.readFileSync(path.join(__dirname,'../../static/js/character_card_manager/character-data-and-transfer.js'),'utf8');
    const noop = () => {};
    const ctx = vm.createContext({console,window:{addEventListener:noop,setTimeout:noop,t:key=>key},
        document, scanModels:noop, loadMasterProfile:noop, renderHiddenCatgirls:noop,
        renderCharaCardsView:noop, fetch:async()=>({ok:false})});
    vm.runInContext(src,ctx);
    return ctx;
}

test('failed newer card refresh offers retry in the real template and preserves hidden cards', async t => {
    const {JSDOM} = require('node:module').createRequire(path.resolve(__dirname,'../../frontend/react-neko-chat/package.json'))('jsdom');
    const html = fs.readFileSync(path.join(__dirname,'../../templates/character_card_manager.html'),'utf8');
    const dom = new JSDOM(html);
    t.after(()=>dom.window.close());
    const document = dom.window.document;
    const list = document.getElementById('chara-cards-container');
    const hidden = document.getElementById('hidden-catgirl-area');
    const ctx = cardRefreshFixture(document);
    const slow = Promise.withResolvers();
    ctx.loadCharacterData = ()=>slow.promise;
    const stale = ctx.loadCharacterCards();
    ctx.loadCharacterData = async()=>null;
    await ctx.loadCharacterCards();
    slow.resolve({猫娘:{A:{}}});
    await stale;
    const status = list.querySelector(':scope > .empty-state');
    assert.equal(status.querySelector('p').textContent,'steam.loadCharacterDataFailedMessage');
    const retry = status.querySelector('button');
    assert.equal(retry.textContent,'common.retry');
    const rendered = Promise.withResolvers();
    ctx.renderCharaCardsView = ()=>rendered.resolve();
    ctx.loadCharacterData = async()=>({猫娘:{A:{}}});
    retry.click();
    assert.equal(status.querySelector('p').textContent,'steam.loadingCharacterCards');
    await rendered.promise;
    assert.equal(ctx.window.characterCards[0].originalName,'A');
    assert.equal(list.querySelector('#hidden-catgirl-area'),hidden);
    assert.ok(hidden);
});

for (const replacement of [false,true]) {
    test('list publication handles a concurrent autosave, replaced='+replacement,async()=>{
        const ctx = cardRefreshFixture({readyState:'loading',addEventListener(){},getElementById:()=>null});
        const role = (description,model,uid='a')=>({description,voice_id:model,
            _reserved:{character_uid:uid,avatar:{live2d:{model_path:model}}}});
        ctx.syncCharacterCardCache('A',role('initial','old'),{render:false});
        let reads=0, imports=0;
        ctx.loadCharacterData = async()=>{
            reads++;
            const latest = replacement ? role('remote','new','other') : role(reads===1?'before':'saved','new');
            return {猫娘:{B:{},A:latest}};
        };
        const importing = Promise.withResolvers(), pending = Promise.withResolvers();
        ctx.fetch = async url=>{
            if(!url.endsWith('character-card/list')) return {ok:false};
            imports++;
            importing.resolve();
            return {ok:true,json:()=>pending.promise};
        };
        const loading = ctx.loadCharacterCards();
        await importing.promise;
        ctx.syncCharacterCardCache('A',role('saved','old'),{render:false});
        pending.resolve({success:true,character_cards:[{name:'A',description:'imported'}]});
        await loading;
        const [,current,imported] = ctx.window.characterCards;
        assert.equal(current.description,replacement?'remote':'saved');
        assert.equal(current.rawData.description,current.description);
        assert.equal(current.rawData._reserved.avatar.live2d.model_path,'new');
        assert.equal(current.rawData.voice_id,'new');
        assert.equal(reads,2);
        assert.equal(imports,1);
        assert.equal(current.id,2);
        assert.equal(imported.description,'imported');
        assert.equal(vm.runInContext('globalCharacterCards === window.characterCards',ctx),true);
    });
}

for (const mode of ['saved-again','superseded','failed']) {
    test('concurrent card re-read: '+mode, async()=>{
        const ctx = cardRefreshFixture({readyState:'loading',addEventListener(){},getElementById:()=>null});
        const read = Promise.withResolvers(), waiting = Promise.withResolvers();
        let count=0, imports=0;
        ctx.loadCharacterData = async()=>{
            if (++count===2) {
                waiting.resolve();
                return read.promise;
            }
            return {猫娘:{A:{description:count===1?'start':'latest'}}};
        };
        ctx.fetch = async url=>{
            if (url.endsWith('character-card/list') && ++imports===1) {
                ctx.syncCharacterCardCache('A',{description:'local'},{render:false});
            }
            return {ok:false};
        };
        const loading = ctx.loadCharacterCards();
        await waiting.promise;
        if (mode==='saved-again') ctx.syncCharacterCardCache('A',{description:'latest'},{render:false});
        if (mode==='superseded') await ctx.loadCharacterCards();
        read.resolve(mode==='failed'?null:{猫娘:{A:{description:'obsolete'}}});
        await loading;
        assert.equal(ctx.window.characterCards[0].description,mode==='failed'?'local':'latest');
        assert.equal(imports,mode==='superseded'?2:1);
    });
}
