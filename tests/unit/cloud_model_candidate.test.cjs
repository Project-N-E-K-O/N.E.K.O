const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const repoRoot = path.resolve(__dirname, '../..');
const { readMigratedPartSource } = require(path.join(repoRoot, 'static/app-part-test-utils.cjs'));

function extractFunctionBlock(src, signature) {
    const start = src.indexOf(signature);
    assert.notEqual(start, -1, `missing ${signature}`);
    const bodyStart = src.indexOf('{', start);
    assert.notEqual(bodyStart, -1, `missing body for ${signature}`);
    let depth = 0;
    for (let i = bodyStart; i < src.length; i += 1) {
        if (src[i] === '{') depth += 1;
        else if (src[i] === '}') depth -= 1;
        if (depth === 0) return src.slice(start, i + 1);
    }
    throw new Error(`unterminated ${signature}`);
}

const source = readMigratedPartSource(
    'static/app/app-interpage/bootstrap-resources-and-model-reload.js',
    { repoRoot, transpile: true },
);
const helperStart = source.search(/(?:const|var|let) avatarKinds\s*=/);
const helperEnd = source.indexOf('function getModelManagerActiveModelClientRect(');
assert.ok(helperStart >= 0 && helperEnd > helperStart);
const actualReload = source.slice(helperStart, helperEnd)
    + `${extractFunctionBlock(source, 'async function handleModelReload(')}\nI.handleModelReload = handleModelReload;`;
assert.ok(actualReload.includes('async function handleModelReload('));

for (const phase of ['preload', 'idle', 'preferences', 'preferences-error', 'queued']) {
    test(`full reload rejects a candidate after switching away and back during ${phase}`, async () => {
        const original = {}, restored = {};
        let loads = 0, disposed = 0, preloads = 0, release;
        const candidate = { destroy() { disposed++; } };
        const context = {
            I: { isMainUIHiddenByModelManager: () => false, cleanupPNGTuberOverlayUI() {} },
            isMainUIHiddenByModelManager: () => false,
            cleanupPNGTuberOverlayUI() {},
            invalidateModelManagerOverlapBounds() {},
            handleHideMainUI() {},
            handleShowMainUI() {},
            console: { log() {}, warn() {}, error() {} }, Date, JSON, Promise, setTimeout,
            _isModelHostPage: () => true, activeMMDReloadCanvasSessionId: '',
            deferredMainUIShowAfterModelReload: null,
            lanlan_config: { lanlan_name: 'Synthetic', model_type: 'live2d', live3d_sub_type: '' },
            appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
            document: { getElementById() { return null; } },
        };
        function switchAwayAndBack() {
            context.appState.isSwitchingCatgirl = true;
            context.lanlan_config.lanlan_name = 'Other';
            context.appState._switchAttemptCounter++;
            context.lanlan_config.lanlan_name = 'Synthetic';
            context.appState._switchAttemptCounter++;
            context.appState.isSwitchingCatgirl = false;
            context.live2dManager.currentModel = restored;
        }
        context.Live2DModel = { from: async () => {
            preloads++;
            if (phase === 'queued' && preloads === 1) await new Promise(resolve => { release = resolve; });
            if (phase === 'preload') switchAwayAndBack();
            return candidate;
        } };
        context._waitForLive2DManagerIdle = async () => {
            if (phase === 'idle') switchAwayAndBack();
        };
        context.live2dManager = {
            currentModel: original, pixi_app: {},
            async loadUserPreferences() {
                if (phase.startsWith('preferences')) switchAwayAndBack();
                if (phase === 'preferences-error') throw new Error('preferences unavailable');
                return [];
            },
            async loadModel() { loads++; this.currentModel = candidate; throw new Error('stale_candidate_loaded'); },
        };
        context.window = context;
        vm.createContext(context);
        vm.runInContext(actualReload, context);
        const options = {
            temporaryConfig: { model_type: 'live2d', model_path: '/candidate.model3.json' },
            suppressToast: true, throwOnError: true, preservePreviousUntilLoaded: true,
        };
        const operation = context.I.handleModelReload('Synthetic', options);
        let queued;
        if (phase === 'queued') {
            queued = context.I.handleModelReload('Synthetic', {
                ...options, temporaryConfig: { ...options.temporaryConfig, model_path: '/queued.model3.json' },
            });
            switchAwayAndBack();
            release();
        }
        await assert.rejects(operation, /model_role_changed/);
        if (queued) {
            assert.equal(await queued, false);
            assert.equal(preloads, 1);
        }
        assert.equal(loads, 0);
        assert.equal(disposed, 1);
        assert.equal(context.live2dManager.currentModel, restored);
        assert.equal(context.lanlan_config.model_type, 'live2d');
        assert.equal(context._modelReloadInFlight, false);
    });
}

const reloadStart = source.indexOf('async function handleModelReload(');
const pixiInitMatch = reloadStart >= 0
    ? /initPIXI\(\s*['"]live2d-canvas['"]\s*,\s*['"]live2d-container['"]\s*\)/.exec(source.slice(reloadStart))
    : null;
const pixiInitMarker = pixiInitMatch ? reloadStart + pixiInitMatch.index : -1;
assert.ok(reloadStart >= 0 && pixiInitMarker > reloadStart, 'Live2D PIXI init marker must exist');
const commitStart = source.indexOf('await _waitForLive2DManagerIdle(', pixiInitMarker);
const commitEnd = source.indexOf('preparedLive2DModel = null;', commitStart) + 'preparedLive2DModel = null;'.length;
const actualCommit = source.slice(commitStart, commitEnd);
assert.ok(commitStart > pixiInitMarker && actualCommit.includes('loadUserPreferences'));
const rollbackStart = source.indexOf('const canRestoreModelConfig =', commitEnd);
const actualRollback = source.slice(rollbackStart, source.indexOf('if (!suppressToast) {', rollbackStart));
assert.ok(rollbackStart > commitEnd && actualRollback.includes('oldModelType'));

for (const oldType of ['vrm', 'pngtuber']) for (const phase of ['idle', 'idle-returned', 'preferences', 'preferences-returned', 'preferences-error', 'switching', 'unchanged', 'load-error']) {
    test(`cloud candidate rechecks its ${oldType} role after ${phase}`, async () => {
        const current = {}, next = {}, candidate = {};
        let loads = 0;
        const context = {
            console: { log() {}, warn() {}, error() {} },
            // This slice isolates role validation. The full handler above
            // exercises manager ownership and stale candidate cleanup.
            assertReloadOwner() {},
            trackModelLoad: promise => promise,
            confirmModelLoad() {},
            reloadOptions: { preservePreviousUntilLoaded: true },
            normalizedReloadOptions: { preservePreviousUntilLoaded: true },
            currentCharacterName: 'Synthetic',
            currentSwitchAttempt: 1, appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
            newModelPath: '/candidate.model3.json', preparedLive2DModel: candidate,
            typeChanged: true, oldModelType: oldType, oldLive3dSubType: 'mmd',
            pngRestores: 0, loadPNGTuberAvatar: async () => { context.pngRestores++; },
            skipIdleRestore: false, skipPersistentExpressions: false, innerWidth: 1280,
            lanlan_config: { lanlan_name: 'Synthetic', model_type: 'live2d', live3d_sub_type: '', pngtuber: {} },
            document: { getElementById() { return null; } },
        };
        function switchRole() {
            if (phase === 'switching') context.appState = { isSwitchingCatgirl: true };
            else if (phase.endsWith('-returned')) context.appState._switchAttemptCounter += 2;
            else context.lanlan_config.lanlan_name = 'Other';
            context.live2dManager.currentModel = next;
        }
        context._waitForLive2DManagerIdle = async () => { if (phase.startsWith('idle')) switchRole(); };
        context.live2dManager = {
            currentModel: current,
            loadUserPreferences: async () => {
                if (phase.startsWith('preferences') || phase === 'switching') switchRole();
                if (phase === 'preferences-error') throw new Error('preferences unavailable');
                return [];
            },
            loadModel: async () => {
                loads++;
                if (phase === 'load-error') throw new Error('load_failed');
                context.live2dManager.currentModel = candidate;
            },
        };
        context.window = context;
        vm.createContext(context);
        vm.runInContext('async function commitCandidate(){try{' + actualCommit + '}catch(error){' + actualRollback + 'throw error;}}', context);
        if (phase === 'unchanged') {
            await context.commitCandidate();
            assert.equal(loads, 1);
            assert.equal(context.live2dManager.currentModel, candidate);
        } else if (phase === 'load-error') {
            await assert.rejects(context.commitCandidate(), /load_failed/);
            assert.equal(loads, 1);
            assert.equal(context.live2dManager.currentModel, current);
            assert.equal(context.lanlan_config.model_type, oldType);
            assert.equal(context.lanlan_config.live3d_sub_type, 'mmd');
            assert.equal(context.pngRestores, oldType === 'pngtuber' ? 1 : 0);
        } else {
            await assert.rejects(context.commitCandidate(), /model_role_changed/);
            assert.equal(loads, 0);
            assert.equal(context.live2dManager.currentModel, next);
            assert.equal(context.lanlan_config.model_type, 'live2d');
            assert.equal(context.lanlan_config.live3d_sub_type, '');
            assert.equal(context.pngRestores, 0);
        }
    });
}

for (const type of ['live2d', 'vrm']) for (const roleChanges of [false, true]) {
    test(`cloud candidate ${roleChanges ? 'role takeover' : 'load failure'} retains the existing ${type}`, async () => {
        const old = {};
        let cleanups = 0, disposals = 0;
        const context = {
            I: { isMainUIHiddenByModelManager: () => false,
                cleanupLive2DOverlayUI() { cleanups++; }, cleanupVRMOverlayUI() { cleanups++; } },
            isMainUIHiddenByModelManager: () => false,
            cleanupLive2DOverlayUI() { cleanups++; },
            cleanupVRMOverlayUI() { cleanups++; },
            invalidateModelManagerOverlapBounds() {},
            handleHideMainUI() {},
            handleShowMainUI() {},
            console: { log() {}, warn() {}, error() {} }, Date, JSON, Promise, setTimeout, clearTimeout,
            _isModelHostPage: () => true, activeMMDReloadCanvasSessionId: '', deferredMainUIShowAfterModelReload: null,
            lanlan_config: { lanlan_name: 'Synthetic', model_type: type }, live2dManager: { currentModel: old },
            Live2DModel: { from: async () => {
                if (!roleChanges) throw new Error('invalid_model');
                context.lanlan_config.lanlan_name = 'Other';
                return { destroy() { disposals++; } };
            } },
        };
        context.window = context;
        vm.createContext(context);
        vm.runInContext(actualReload, context);
        await assert.rejects(context.I.handleModelReload('Synthetic', {
            temporaryConfig: { model_type: 'live2d', model_path: '/user_live2d/candidate/model.model3.json' },
            suppressToast: true, throwOnError: true, preservePreviousUntilLoaded: true,
        }), roleChanges ? /model_role_changed/ : /invalid_model/);
        assert.equal(context.live2dManager.currentModel, old);
        assert.equal(context.lanlan_config.model_type, type);
        assert.equal(context._modelReloadInFlight, false);
        assert.equal(cleanups, 0);
        assert.equal(disposals, roleChanges ? 1 : 0);
    });
}

test('cloud candidate that was already destroyed still clears the in-flight reload', async () => {
    const context = {
        I: { isMainUIHiddenByModelManager: () => false, cleanupLive2DOverlayUI() {}, cleanupVRMOverlayUI() {} },
        isMainUIHiddenByModelManager: () => false,
        cleanupLive2DOverlayUI() {},
        cleanupVRMOverlayUI() {},
        invalidateModelManagerOverlapBounds() {},
        handleHideMainUI() {},
        handleShowMainUI() {},
        console: { log() {}, warn() {}, error() {} }, Date, JSON, Promise, setTimeout, clearTimeout,
        _isModelHostPage: () => true, activeMMDReloadCanvasSessionId: '', deferredMainUIShowAfterModelReload: null,
        lanlan_config: { lanlan_name: 'Synthetic', model_type: 'live2d' }, live2dManager: { currentModel: {} },
        Live2DModel: { from: async () => {
            context.lanlan_config.lanlan_name = 'Other';
            // The bundled InternalModel.destroy releases its renderer, so a second call throws.
            return { destroy() { throw new TypeError("Cannot read properties of undefined (reading 'release')"); } };
        } },
    };
    context.window = context;
    vm.createContext(context);
    vm.runInContext(actualReload, context);
    await assert.rejects(context.I.handleModelReload('Synthetic', {
        temporaryConfig: { model_type: 'live2d', model_path: '/user_live2d/candidate/model.model3.json' },
        suppressToast: true, throwOnError: true, preservePreviousUntilLoaded: true,
    }), /model_role_changed/);
    assert.equal(context._modelReloadInFlight, false);
});

const modelSource = fs.readFileSync(path.resolve(__dirname, '../../static/live2d/live2d-model.js'), 'utf8');
const modelStart = modelSource.indexOf('Live2DManager.prototype.loadModel = async function');
const loadModelSource = modelSource.slice(modelStart, modelSource.indexOf('\n// 检查加载令牌', modelStart));

for (const phase of ['before-load', 'during-prepare', 'during-remove', 'switch-finished', 'name-changed']) {
    test(`real candidate loader rejects a stale role: ${phase}`, async () => {
        const previous = {}, candidate = { destroy() { this.destroyed = true; } };
        let release, configured = 0, removes = 0;
        const context = {
            Live2DManager: function () {},
            Live2DModel: { from: () => new Promise(resolve => { release = () => resolve(candidate); }) },
            document: { body: { classList: { contains: () => false } } },
            location: { pathname: '/' },
            lanlan_config: { lanlan_name: 'Synthetic', model_type: 'live2d' },
            appState: { isSwitchingCatgirl: phase === 'before-load', _switchAttemptCounter: 1 },
            console: { log() {}, warn() {}, error() {} }, clearTimeout,
        };
        context.window = context;
        vm.createContext(context);
        vm.runInContext(loadModelSource, context);
        const manager = Object.assign(new context.Live2DManager(), {
            pixi_app: { view: { style: {} } }, currentModel: previous,
            _activeLoadToken: 0, _modelLoadState: 'ready', _isModelReadyForInteraction: true,
            _invalidateParameterReloadTickets() {}, _resetDerivedModelMetadata() {},
            _isLoadTokenActive(token) { return token === this._activeLoadToken; },
            removeModel() {
                removes++;
                return new Promise(resolve => { release = () => { this.currentModel = null; resolve(); }; });
            },
            async _configureLoadedModel() { configured++; },
        });
        const operation = manager.loadModel('/candidate', {
            preservePreviousUntilLoaded: true,
            ...(phase === 'during-prepare' ? {} : { preparedModel: candidate }),
        });
        if (release) {
            if (phase === 'name-changed') context.lanlan_config.lanlan_name = 'Other';
            else {
                context.appState._switchAttemptCounter++;
                context.appState.isSwitchingCatgirl = phase !== 'switch-finished';
            }
            release();
        }
        await assert.rejects(operation, error => error.name === 'LoadSuperseded');
        assert.notEqual(manager.currentModel, candidate);
        assert.equal(configured, 0);
        assert.equal(removes, ['before-load', 'during-prepare'].includes(phase) ? 0 : 1);
        if (phase !== 'before-load') assert.equal(candidate.destroyed, true);
    });
}

for (const prepared of [false, true]) for (const failConfiguration of [false, true]) {
    test(`retained model metadata survives candidate preparation; prepared=${prepared}, configureFailure=${failConfiguration}`, async () => {
        const old = { id: 'old' };
        let disposed = 0;
        const candidate = { destroy() { disposed++; } };
        const context = {
            Live2DManager: function () {}, Live2DModel: { from: async () => { throw new Error('prepare-failed'); } },
            document: { body: { classList: { contains: () => false } } },
            location: { pathname: '/' }, lanlan_config: { model_type: 'live2d' },
            console: { log() {}, warn() {}, error() {} }, clearTimeout,
        };
        context.window = context;
        vm.createContext(context);
        vm.runInContext(loadModelSource, context);
        const manager = Object.assign(new context.Live2DManager(), {
            pixi_app: { view: { style: {} } }, currentModel: old,
            _activeLoadToken: 0, _modelLoadState: 'ready', _isModelReadyForInteraction: true, metadata: 'old-metadata',
            _invalidateParameterReloadTickets() {}, _isLoadTokenActive: () => true,
            _resetDerivedModelMetadata() { this.metadata = null; },
            async removeModel() { this.currentModel = null; },
            async _configureLoadedModel() {
                this.metadata = 'candidate-metadata';
                if (failConfiguration) throw new Error('configure-failed');
                this._modelLoadState = 'ready'; this._isModelReadyForInteraction = true;
            },
        });
        const options = { preservePreviousUntilLoaded: true, ...(prepared ? { preparedModel: candidate } : {}) };
        if (!prepared || failConfiguration) {
            await assert.rejects(manager.loadModel('/candidate', options), prepared ? /configure-failed/ : /prepare-failed/);
            assert.equal(manager.currentModel, prepared ? null : old);
            assert.equal(manager.metadata, prepared ? null : 'old-metadata');
            assert.equal(manager._isModelReadyForInteraction, !prepared);
            assert.equal(disposed, prepared ? 1 : 0);
        } else {
            assert.equal(await manager.loadModel('/candidate', options), candidate);
            assert.equal(manager.metadata, 'candidate-metadata');
        }
        assert.equal(manager._isLoadingModel, false);
    });
}
