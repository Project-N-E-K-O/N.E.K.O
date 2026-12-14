const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const PROJECT_ROOT = path.resolve(__dirname, '..', '..');
const PARTS_DIR = path.join(PROJECT_ROOT, 'static', 'avatar', 'avatar-ui-buttons');
const PART_NAMES = [
    'cat-resource-registry.js',
    'core.js',
    'idle-assets-and-question.js',
    'idle-playground.js',
    'idle-actions-and-audio.js',
    'idle-drag-and-subactions.js',
    'idle-journey-and-presentation.js',
    'idle-cat-mind-observations.js',
    'methods-setup.js',
    'methods-buttons.js',
    'methods-return.js',
    'methods-state-and-cleanup.js',
];
const STANDALONE_PART_NAMES = [
    'cat-art-input.js',
    'cat-edge-lift.js',
    'collision-deformation.js',
    'edge-peek-controller.js',
    'idle-desktop-window-edge-peek.js',
    'idle-desktop-window-gravity.js',
    'idle-desktop-window-interactions.js',
    'idle-desktop-window-top-edge.js',
];
const EXPECTED_METHOD_NAMES = [
    '_addReturnButtonBreathingAnimation',
    '_setupReturnButtonDrag',
    '_syncButtonStatesWithGlobalState',
    'cleanupFloatingButtons',
    'createButtonElement',
    'createMicMuteButton',
    'createReturnButton',
    'createScreenShareQuickButton',
    'createVoiceSessionQuickControls',
    'getDefaultButtonConfigs',
    'resetAllButtons',
    'setButtonActive',
    'setupFloatingButtonsBase',
    'syncResponsiveButtonVisibility',
    'updateSeparatePopupTriggerIcon',
];

function loadMixin() {
    const listeners = new Map();
    const document = {
        currentScript: { src: 'http://127.0.0.1/static/avatar/avatar-ui-buttons/core.js?v=test' },
        getElementById() { return null; },
        querySelectorAll() { return []; },
        addEventListener() {},
        removeEventListener() {},
    };
    const window = {
        location: { href: 'http://127.0.0.1/' },
        addEventListener(type, listener) { listeners.set(type, listener); },
        removeEventListener(type) { listeners.delete(type); },
        dispatchEvent(event) {
            const listener = listeners.get(event && event.type);
            if (typeof listener === 'function') listener.call(this, event);
            return true;
        },
    };
    const cancelledAnimationFrames = [];
    const context = vm.createContext({
        URL,
        clearInterval,
        clearTimeout,
        console,
        document,
        Map,
        Object,
        setInterval,
        setTimeout,
        window,
        cancelAnimationFrame(id) { cancelledAnimationFrames.push(id); },
        requestAnimationFrame() { return 1; },
    });

    for (const name of PART_NAMES) {
        const source = fs.readFileSync(path.join(PARTS_DIR, name), 'utf8');
        vm.runInContext(source, context, { filename: name });
    }
    vm.runInContext('globalThis.__avatarButtonMixin = AvatarButtonMixin;', context);
    return { mixin: context.__avatarButtonMixin, cancelledAnimationFrames, window, listeners, context };
}

test('provider itself rejects busy CAT1 presentation and allows it again after settling', () => {
    const { context } = loadMixin();
    let tier = 'cat1';
    const state = { profile: { idleSubstate: 'idle' }, substate: 'idle', actionSettled: true };
    const button = { __nekoIdleCat1Journey: state, querySelector: () => ({}) };
    Object.assign(context, {
        _getActiveNekoIdleReturnTier: () => tier,
        _isNekoCatMindButtonContainerVisible: () => true,
        _isAnyNekoCatMindReturnPending: () => false,
        _isNekoCatMindTransitionActive: () => false,
        _isNekoIdleCompactSurfaceDragging: () => false,
        _isAnyNekoIdleCat1IndependentActionActive: () => false,
        _isNekoCatMindAudioActionActive: () => false,
        _isNekoIdleCat1EdgePeekActive: () => false,
        isNekoIdleCatAudioEnabled: () => true,
        _isNekoCatMindCat1NearChat: () => true,
        _isNekoIdleReturnDragActionBlocking: () => false,
        _isAnyNekoIdleReturnDragActionBlocking: () => false,
    });
    const evaluate = () => context._evaluateNekoCatMindActionProvider('cat1_eat_snack', { button });
    assert.equal(evaluate().allowed, true);
    for (const busy of [{ frame: 1 }, { paused: true }, { pendingWalkReady: true }, { pairMovePlan: {} }]) {
        Object.assign(state, busy);
        assert.equal(evaluate().allowed, false);
        assert.equal(evaluate().reason, 'cat1_position_presentation_busy');
        for (const key of Object.keys(busy)) delete state[key];
        assert.equal(evaluate().allowed, true);
    }
    tier = 'cat2';
    state.frame = 1;
    vm.runInContext("_nekoIdleSleepSoundState.tier = 'cat2';", context);
    assert.equal(context._evaluateNekoCatMindActionProvider('cat2_nap_feedback', { button }).allowed, true);
});

test('avatar button parts install the unchanged method contract for every backend', () => {
    const discoveredParts = fs.readdirSync(PARTS_DIR)
        .filter((name) => name.endsWith('.js'))
        .sort();
    assert.deepEqual(discoveredParts, [...PART_NAMES, ...STANDALONE_PART_NAMES].sort());

    const { mixin } = loadMixin();
    for (const prefix of ['live2d', 'vrm', 'mmd']) {
        const prototype = {};
        mixin.apply(prototype, prefix, {});
        const methodNames = Object.keys(prototype)
            .filter((name) => typeof prototype[name] === 'function')
            .sort();
        assert.deepEqual(methodNames, EXPECTED_METHOD_NAMES, prefix);
    }
});

test('cleanup still cancels and clears the active floating-button animation frame', () => {
    const { mixin, cancelledAnimationFrames } = loadMixin();
    const prototype = {};
    mixin.apply(prototype, 'live2d', {});
    const manager = Object.create(prototype);
    manager._uiUpdateLoopId = 73;
    manager._uiWindowHandlers = [];

    manager.cleanupFloatingButtons();

    assert.deepEqual(cancelledAnimationFrames, [73]);
    assert.equal(manager._uiUpdateLoopId, null);
    assert.equal(manager._updateFloatingButtonsPositionNow, null);
});

test('Cat Mind dry-run rejects missing action resources before runtime execution gates', () => {
    const { window, listeners } = loadMixin();
    const requests = [];
    const acknowledgements = [];
    window.NekoCatResourceRegistry = {
        getActionCapabilities(actionId) {
            requests.push(actionId);
            return { available: false, reason: 'voice_unavailable' };
        },
    };

    const decision = window.NekoCatMindActionProviders.dryRun('cat1_eat_snack');
    assert.equal(decision.allowed, false);
    assert.equal(decision.reason, 'voice_unavailable');
    assert.equal(decision.detail.resourceCapability.reason, 'voice_unavailable');
    assert.deepEqual(requests, ['cat1_eat_snack']);

    window.nekoCatMind = {
        acknowledgeActionRequest(payload) {
            acknowledgements.push(payload);
            return true;
        },
    };
    const requestListener = listeners.get('neko:cat-mind:action-request');
    assert.equal(typeof requestListener, 'function');
    requestListener({ detail: {
        source: 'cat_mind', requestId: 'missing-resource-request',
        actionId: 'cat1_eat_snack', tier: 'cat1',
    }});
    assert.deepEqual(acknowledgements.map(({ status, reason }) => ({ status, reason })), [
        { status: 'rejected', reason: 'voice_unavailable' },
    ]);
});

test('Cat Mind dry-run applies the resource preflight to every registered action', () => {
    const { window } = loadMixin();
    const actionIds = [
        'cat1_social_ping',
        'cat1_eat_snack',
        'cat1_small_move',
        'cat1_play_yarn',
        'cat1_idle_random',
        'cat2_idle_random',
        'cat3_idle_random',
        'cat1_inactive_sad',
        'cat1_harass_hiss',
        'cat2_nap_feedback',
        'cat3_sleep_feedback',
        'cat1_happy',
        'cat1_touch',
        'cat1_cosplay_1',
        'cat1_change',
        'cat1_cosplay_2',
        'cat1_eat_2',
        'cat1_eat_3',
        'cat1_laugh',
        'cat1_lion_dance',
        'cat1_love_1',
        'cat1_mouse',
        'cat1_wave',
        'cat1_sad',
        'cat1_scared',
        'cat1_stroke',
        'cat1_wagging',
        'cat1_hiss_stretch',
    ];
    const requests = [];
    window.NekoCatResourceRegistry = {
        getActionCapabilities(actionId) {
            requests.push(actionId);
            return { available: false, reason: 'appearance_unavailable' };
        },
    };

    for (const actionId of actionIds) {
        const decision = window.NekoCatMindActionProviders.dryRun(actionId);
        assert.equal(decision.allowed, false, actionId);
        assert.equal(decision.reason, 'appearance_unavailable', actionId);
    }
    assert.deepEqual(requests, actionIds);
});

test('idle-random missing-art diagnostics match the provider rejection', () => {
    const { window, context } = loadMixin();
    const container = { style: { display: 'block' }, getAttribute: () => '' };
    const button = {
        __nekoIdleCat1Journey: { profile: { idleSubstate: 'idle' }, substate: 'idle', actionSettled: true },
        querySelector: () => null,
    };
    window.NekoCatResourceRegistry = {
        getActionCapabilities: () => ({ available: true, reason: 'allowed' }),
    };
    Object.assign(context, {
        _findNekoCatMindVisibleButtonForTier: () => button,
        _getNekoIdleReturnContainerFromButton: () => container,
        _getActiveNekoIdleReturnTier: () => 'cat1',
        _isNekoCatMindButtonContainerVisible: () => true,
        _isAnyNekoCatMindReturnPending: () => false,
        _isNekoCatMindTransitionActive: () => false,
        _isNekoIdleCompactSurfaceDragging: () => false,
        _isAnyNekoIdleCat1IndependentActionActive: () => false,
        _isNekoCatMindAudioActionActive: () => false,
        _isNekoIdleCat1EdgePeekActive: () => false,
        _isNekoIdleReturnDragActionBlocking: () => false,
        _isAnyNekoIdleReturnDragActionBlocking: () => false,
    });

    const decision = window.NekoCatMindActionProviders.dryRun('cat1_idle_random');
    assert.equal(decision.allowed, false);
    assert.equal(decision.reason, 'missing_art');
    assert.deepEqual(
        Array.from(decision.detail.checks)
            .filter((check) => check.id === 'return_art_ready')
            .map((check) => ({ id: check.id, passed: check.passed })),
        [{ id: 'return_art_ready', passed: false }],
    );
});

test('visual-only actions stay callable presentations without becoming Cat Mind actions', () => {
    const { window, context } = loadMixin();
    const requests = [];
    const presentationCalls = [];
    context._requestNekoIdleCat1VisualActionPresentation = (key, options) => {
        presentationCalls.push([key, options && options.auditId]);
        return true;
    };
    window.NekoCatResourceRegistry = {
        getActionCapabilities(actionId) {
            requests.push(actionId);
            return { available: true, reason: '' };
        },
    };

    const visualActions = [
        ['happy', 'cat1_happy', 'requestCat1Happy'],
        ['touch', 'cat1_touch', 'requestCat1Touch'],
        ['cosplay1', 'cat1_cosplay_1', 'requestCat1Cosplay1'],
        ['change', 'cat1_change', 'requestCat1Change'],
        ['cosplay2', 'cat1_cosplay_2', 'requestCat1Cosplay2'],
        ['eat2', 'cat1_eat_2', 'requestCat1Eat2'],
        ['eat3', 'cat1_eat_3', 'requestCat1Eat3'],
        ['laugh', 'cat1_laugh', 'requestCat1Laugh'],
        ['lionDance', 'cat1_lion_dance', 'requestCat1LionDance'],
        ['love1', 'cat1_love_1', 'requestCat1Love1'],
        ['mouse', 'cat1_mouse', 'requestCat1Mouse'],
        ['wave', 'cat1_wave', 'requestCat1Wave'],
        ['sad', 'cat1_sad', 'requestCat1Sad'],
        ['sad2', 'cat1_sad_2', 'requestCat1Sad2'],
        ['scared', 'cat1_scared', 'requestCat1Scared'],
        ['stroke', 'cat1_stroke', 'requestCat1Stroke'],
        ['wagging', 'cat1_wagging', 'requestCat1Wagging'],
        ['banana', 'cat1_banana', 'requestCat1Banana'],
        ['catnip1', 'cat1_catnip_1', 'requestCat1Catnip1'],
        ['catnip2', 'cat1_catnip_2', 'requestCat1Catnip2'],
        ['cry', 'cat1_cry', 'requestCat1Cry'],
        ['ninjutsu', 'cat1_ninjutsu', 'requestCat1Ninjutsu'],
        ['wag1', 'cat1_wag_1', 'requestCat1Wag1'],
        ['wag2', 'cat1_wag_2', 'requestCat1Wag2'],
    ];
    for (const [key, actionId, requestName] of visualActions) {
        assert.equal(typeof window.NekoCatIdlePresentation[requestName], 'function', requestName);
        assert.equal(window.NekoCatIdlePresentation[requestName]({ auditId: actionId }), true, requestName);
        const decision = window.NekoCatMindActionProviders.dryRun(actionId);
        assert.equal(decision.allowed, false, actionId);
        assert.equal(decision.reason, 'unknown_action', actionId);
    }
    assert.deepEqual(presentationCalls, visualActions.map(([key, actionId]) => [key, actionId]));
    assert.deepEqual(requests, visualActions.map(([, actionId]) => actionId));
});

test('grouped CAT1 idle random request can select OIIA while muted and reports one lifecycle', () => {
    const { window, context, listeners } = loadMixin();
    const acknowledgements = [];
    const results = [];
    let selectedKey = '';
    let terminal = null;
    let picks = 0;
    const state = { profile: { idleSubstate: 'idle' }, substate: 'idle', actionSettled: true };
    const button = {
        __nekoIdleCat1Journey: state,
        querySelector: (selector) => selector === '.neko-idle-return-art' ? {} : null,
    };
    Object.assign(context, {
        CustomEvent: class {
            constructor(type, init = {}) { this.type = type; this.detail = init.detail || {}; }
        },
        _findNekoCatMindVisibleButtonForTier: () => button,
        _getActiveNekoIdleReturnTier: () => 'cat1',
        _isNekoCatMindButtonContainerVisible: () => true,
        _isAnyNekoCatMindReturnPending: () => false,
        _isNekoCatMindTransitionActive: () => false,
        _isNekoIdleCompactSurfaceDragging: () => false,
        _isAnyNekoIdleCat1IndependentActionActive: () => false,
        _isNekoIdleCat1IndependentActionActive: () => false,
        _isNekoCatMindAudioActionActive: () => false,
        _isNekoIdleCat1EdgePeekActive: () => false,
        _isNekoIdleReturnDragActionBlocking: () => false,
        _isAnyNekoIdleReturnDragActionBlocking: () => false,
        isNekoIdleCatAudioEnabled: () => false,
        rollForOiia: () => { picks += 1; return 0.9; },
        _playNekoIdleCat1VisualAction: (_button, actionKey, options) => {
            selectedKey = actionKey;
            terminal = options.onTerminal;
            return true;
        },
    });
    vm.runInContext('Math.random = rollForOiia;', context);
    window.nekoCatMind = {
        acknowledgeActionRequest(payload) {
            acknowledgements.push(payload);
            return true;
        },
    };
    window.addEventListener('neko:cat-mind:action-result', (event) => results.push(event.detail));

    const requestListener = listeners.get('neko:cat-mind:action-request');
    requestListener({ detail: {
        source: 'cat_mind',
        requestId: 'idle-random-request',
        actionId: 'cat1_idle_random',
        tier: 'cat1',
    }});

    assert.equal(picks, 1);
    assert.equal(selectedKey, 'oiia');
    assert.equal(typeof terminal, 'function');
    assert.deepEqual(acknowledgements.map(({ actionId, status }) => ({ actionId, status })), [
        { actionId: 'cat1_idle_random', status: 'accepted' },
        { actionId: 'cat1_idle_random', status: 'started' },
    ]);
    terminal('done', { reason: 'cat1-oiia-action-finished' });
    terminal('done', { reason: 'duplicate' });
    assert.equal(results.length, 1);
    assert.equal(results[0].actionId, 'cat1_idle_random');
    assert.equal(results[0].source, 'cat_mind');
    assert.equal(results[0].detail.actionKey, 'oiia');
});

test('CAT2 and CAT3 random requests use the matching provider, profile and Cat Mind lifecycle', () => {
    for (const [tier, actionId, actionKey] of [
        ['cat2', 'cat2_idle_random', 'cat2Turn1'],
        ['cat3', 'cat3_idle_random', 'cat3Back1_2'],
    ]) {
        const { window, context, listeners } = loadMixin();
        const acknowledgements = [];
        const results = [];
        let activeTier = tier;
        let terminal = null;
        let picked = 0;
        const button = { querySelector: (selector) => selector === '.neko-idle-return-art' ? {} : null };
        Object.assign(context, {
            CustomEvent: class {
                constructor(type, init = {}) { this.type = type; this.detail = init.detail || {}; }
            },
            _findNekoCatMindVisibleButtonForTier: (expectedTier) => expectedTier === tier ? button : null,
            _getNekoIdleReturnContainerFromButton: () => ({ style: { display: '' }, getAttribute: () => null }),
            _getActiveNekoIdleReturnTier: () => activeTier,
            _isNekoCatMindButtonContainerVisible: () => true,
            _isAnyNekoCatMindReturnPending: () => false,
            _isNekoCatMindTransitionActive: () => false,
            _isNekoIdleCompactSurfaceDragging: () => false,
            _isAnyNekoIdleCat1IndependentActionActive: () => false,
            _isNekoCatMindAudioActionActive: () => false,
            _isNekoIdleCat1EdgePeekActive: () => false,
            _isNekoIdleReturnDragActionBlocking: () => false,
            _isAnyNekoIdleReturnDragActionBlocking: () => false,
            isNekoIdleCatAudioEnabled: () => false,
            _pickNekoIdleRandomVisualActionKey: (selectedTier) => {
                assert.equal(selectedTier, tier);
                picked += 1;
                return actionKey;
            },
            _playNekoIdleCat1VisualAction: (_button, selectedKey, options) => {
                assert.equal(selectedKey, actionKey);
                terminal = options.onTerminal;
                return true;
            },
        });
        window.NekoCatResourceRegistry = {
            getActionCapabilities(id) { return { available: id === actionId, reason: '' }; },
        };
        window.nekoCatMind = {
            acknowledgeActionRequest(payload) { acknowledgements.push(payload); return true; },
        };
        window.addEventListener('neko:cat-mind:action-result', (event) => results.push(event.detail));
        assert.equal(window.NekoCatMindActionProviders.dryRun(actionId).allowed, true,
            `${tier} visual provider does not need audio`);
        activeTier = 'cat1';
        assert.equal(window.NekoCatMindActionProviders.dryRun(actionId).reason, 'tier_mismatch');
        activeTier = tier;

        listeners.get('neko:cat-mind:action-request')({ detail: {
            source: 'cat_mind', requestId: `${tier}-random-request`, actionId, tier,
        }});
        assert.equal(picked, 1);
        assert.deepEqual(acknowledgements.map(({ status }) => status), ['accepted', 'started']);
        terminal('done', { reason: `${tier}-visual-finished` });
        terminal('done', { reason: 'duplicate' });
        assert.equal(results.length, 1);
        assert.equal(results[0].actionId, actionId);
        assert.equal(results[0].tier, tier);
        assert.equal(results[0].detail.actionKey, actionKey);
    }
});

test('inactive sad request runs the fixed sad profile with one Cat Mind lifecycle', () => {
    const { window, context, listeners } = loadMixin();
    const acknowledgements = [];
    const results = [];
    let selectedKey = '';
    let terminal = null;
    const button = { querySelector: () => ({}) };
    Object.assign(context, {
        CustomEvent: class {
            constructor(type, init = {}) { this.type = type; this.detail = init.detail || {}; }
        },
        _findNekoCatMindVisibleButtonForTier: () => button,
        _getActiveNekoIdleReturnTier: () => 'cat1',
        _isNekoCatMindButtonContainerVisible: () => true,
        _isNekoCatMindCat1PositionBusy: () => false,
        _isAnyNekoCatMindReturnPending: () => false,
        _isNekoCatMindTransitionActive: () => false,
        _isNekoIdleCompactSurfaceDragging: () => false,
        _isAnyNekoIdleCat1IndependentActionActive: () => false,
        _isNekoIdleCat1IndependentActionActive: () => false,
        _isNekoCatMindAudioActionActive: () => false,
        _isNekoIdleCat1EdgePeekActive: () => false,
        _isNekoIdleReturnDragActionBlocking: () => false,
        _isAnyNekoIdleReturnDragActionBlocking: () => false,
        _playNekoIdleCat1VisualAction: (_button, actionKey, options) => {
            selectedKey = actionKey;
            terminal = options.onTerminal;
            return true;
        },
    });
    window.NekoCatResourceRegistry = {
        getActionCapabilities(actionId) {
            return { available: actionId === 'cat1_inactive_sad', reason: '' };
        },
    };
    window.nekoCatMind = {
        acknowledgeActionRequest(payload) {
            acknowledgements.push(payload);
            return true;
        },
    };
    window.addEventListener('neko:cat-mind:action-result', (event) => results.push(event.detail));

    listeners.get('neko:cat-mind:action-request')({ detail: {
        source: 'cat_mind',
        requestId: 'inactive-sad-request',
        actionId: 'cat1_inactive_sad',
        tier: 'cat1',
    }});

    assert.equal(selectedKey, 'sad');
    assert.equal(typeof terminal, 'function');
    assert.deepEqual(acknowledgements.map(({ actionId, status }) => ({ actionId, status })), [
        { actionId: 'cat1_inactive_sad', status: 'accepted' },
        { actionId: 'cat1_inactive_sad', status: 'started' },
    ]);
    terminal('done', { reason: 'cat1-sad-action-finished' });
    assert.equal(results.length, 1);
    assert.equal(results[0].actionId, 'cat1_inactive_sad');
    assert.equal(results[0].detail.actionKey, 'sad');
});

test('harassment hiss request runs the registry hiss profile with one Cat Mind lifecycle', () => {
    for (const available of [true, false]) {
        const { window, context, listeners } = loadMixin();
        const acknowledgements = [];
        const results = [];
        let selectedKey = '';
        let terminal = null;
        let playbackStarted = null;
        const button = { querySelector: () => ({}) };
        Object.assign(context, {
            CustomEvent: class {
                constructor(type, init = {}) { this.type = type; this.detail = init.detail || {}; }
            },
            _findNekoCatMindVisibleButtonForTier: () => button,
            _getActiveNekoIdleReturnTier: () => 'cat1',
            _isNekoCatMindButtonContainerVisible: () => true,
            _isNekoCatMindCat1PositionBusy: () => false,
            _isAnyNekoCatMindReturnPending: () => false,
            _isNekoCatMindTransitionActive: () => false,
            _isNekoIdleCompactSurfaceDragging: () => false,
            _isAnyNekoIdleCat1IndependentActionActive: () => false,
            _isNekoIdleCat1IndependentActionActive: () => false,
            _isNekoCatMindAudioActionActive: () => false,
            _isNekoIdleCat1EdgePeekActive: () => false,
            _isNekoIdleReturnDragActionBlocking: () => false,
            _isAnyNekoIdleReturnDragActionBlocking: () => false,
            _playNekoIdleCat1VisualAction: (_button, actionKey, options) => {
                selectedKey = actionKey;
                terminal = options.onTerminal;
                playbackStarted = options.onPlaybackStarted;
                return true;
            },
        });
        window.NekoCatResourceRegistry = {
            getActionCapabilities(actionId) {
                return available && actionId === 'cat1_harass_hiss'
                    ? { available: true, reason: '' }
                    : { available: false, reason: 'appearance_unavailable' };
            },
        };
        window.nekoCatMind = {
            acknowledgeActionRequest(payload) {
                acknowledgements.push(payload);
                return true;
            },
        };
        window.addEventListener('neko:cat-mind:action-result', (event) => results.push(event.detail));

        const decision = window.NekoCatMindActionProviders.dryRun('cat1_harass_hiss');
        assert.equal(decision.allowed, available);
        listeners.get('neko:cat-mind:action-request')({ detail: {
            source: 'cat_mind',
            requestId: 'harass-hiss-request',
            actionId: 'cat1_harass_hiss',
            tier: 'cat1',
        }});

        if (!available) {
            // Missing art or voice degrades to "no hiss": the request is
            // rejected before any runner touches the cat.
            assert.equal(selectedKey, '');
            assert.deepEqual(acknowledgements.map(({ status, reason }) => ({ status, reason })), [
                { status: 'rejected', reason: 'appearance_unavailable' },
            ]);
            assert.equal(results.length, 0);
            continue;
        }
        assert.equal(selectedKey, 'hiss');
        assert.deepEqual(acknowledgements.map(({ status }) => status), ['accepted'],
            'the hiss reports started only from real playback, not from acceptance');
        assert.equal(typeof playbackStarted, 'function');
        playbackStarted();
        assert.deepEqual(acknowledgements.map(({ actionId, status }) => ({ actionId, status })), [
            { actionId: 'cat1_harass_hiss', status: 'accepted' },
            { actionId: 'cat1_harass_hiss', status: 'started' },
        ]);
        terminal('done', { reason: 'cat1-hiss-action-finished' });
        assert.equal(results.length, 1);
        assert.equal(results[0].actionId, 'cat1_harass_hiss');
        assert.equal(results[0].detail.actionKey, 'hiss');
    }
});

test('a hiss whose art fails before playback never reports started', () => {
    const { window, context, listeners } = loadMixin();
    const acknowledgements = [];
    const results = [];
    let terminal = null;
    const button = { querySelector: () => ({}) };
    Object.assign(context, {
        CustomEvent: class {
            constructor(type, init = {}) { this.type = type; this.detail = init.detail || {}; }
        },
        _findNekoCatMindVisibleButtonForTier: () => button,
        _getActiveNekoIdleReturnTier: () => 'cat1',
        _isNekoCatMindButtonContainerVisible: () => true,
        _isNekoCatMindCat1PositionBusy: () => false,
        _isAnyNekoCatMindReturnPending: () => false,
        _isNekoCatMindTransitionActive: () => false,
        _isNekoIdleCompactSurfaceDragging: () => false,
        _isAnyNekoIdleCat1IndependentActionActive: () => false,
        _isNekoIdleCat1IndependentActionActive: () => false,
        _isNekoCatMindAudioActionActive: () => false,
        _isNekoIdleCat1EdgePeekActive: () => false,
        _isNekoIdleReturnDragActionBlocking: () => false,
        _isAnyNekoIdleReturnDragActionBlocking: () => false,
        _playNekoIdleCat1VisualAction: (_button, _actionKey, options) => {
            terminal = options.onTerminal;
            return true;
        },
    });
    window.NekoCatResourceRegistry = {
        getActionCapabilities: () => ({ available: true, reason: '' }),
    };
    window.nekoCatMind = {
        acknowledgeActionRequest(payload) {
            acknowledgements.push(payload);
            return true;
        },
    };
    window.addEventListener('neko:cat-mind:action-result', (event) => results.push(event.detail));
    listeners.get('neko:cat-mind:action-request')({ detail: {
        source: 'cat_mind', requestId: 'hiss-load-fail', actionId: 'cat1_harass_hiss', tier: 'cat1',
    }});
    // The GIF fails to load (or times out) and the kernel cancels the run.
    terminal('cancelled', { reason: 'cat1-hiss-action-cancelled' });
    assert.deepEqual(acknowledgements.map(({ status }) => status), ['accepted']);
    assert.equal(results.length, 1);
    assert.equal(results[0].result, 'cancelled');
});

test('hiss poke preflight ignores only this button\'s own visual action', () => {
    const { window, context } = loadMixin();
    const button = { querySelector: () => ({}) };
    const otherButton = { querySelector: () => ({}) };
    const state = {
        ownVisual: true, otherVisual: false, edgePeek: false, playground: false, desktop: false, eat: false,
    };
    const anyVisual = () => state.ownVisual || state.otherVisual;
    Object.assign(context, {
        _findNekoCatMindVisibleButtonForTier: () => button,
        _forEachNekoIdleReturnButton: (callback) => [button, otherButton].forEach(callback),
        _getActiveNekoIdleReturnTier: () => 'cat1',
        _isNekoCatMindButtonContainerVisible: () => true,
        _isNekoCatMindCat1PositionBusy: () => false,
        _isAnyNekoCatMindReturnPending: () => false,
        _isNekoCatMindReturnPending: () => false,
        _isNekoCatMindTransitionActive: () => false,
        _isNekoIdleCompactSurfaceDragging: () => false,
        _isNekoIdleReturnDragActionBlocking: () => false,
        _isAnyNekoIdleReturnDragActionBlocking: () => false,
        _isNekoCatMindAudioActionActive: () => false,
        _isNekoIdleCat1EdgePeekActive: () => state.edgePeek,
        _isNekoIdleCat1VisualActionActive: (target, key = '') => !key && (
            (target === button && state.ownVisual) || (target === otherButton && state.otherVisual)),
        _isAnyNekoIdleCat1EatActionActive: () => state.eat,
        _isAnyNekoIdleCat1StretchActionActive: () => false,
        _isAnyNekoIdleCat1PlayActionActive: () => false,
        _isNekoIdleCat1PlaygroundEntryOrDropActive: () => state.playground,
        _isAnyNekoIdleCat1PlaygroundDropActive: () => state.playground,
        _isNekoIdleDesktopWindowInteractionActionActive: () => state.desktop,
        // The ordinary (unflagged) composition, as in idle-actions-and-audio.js.
        _isNekoIdleCat1IndependentActionActive: () => anyVisual() || state.eat || state.playground || state.desktop,
        _isAnyNekoIdleCat1IndependentActionActive: () => anyVisual() || state.eat || state.playground || state.desktop,
    });
    window.NekoCatResourceRegistry = {
        getActionCapabilities: () => ({ available: true, reason: 'allowed' }),
    };
    const preflight = () => window.NekoCatMindActionProviders.dryRun('cat1_harass_hiss', {
        button, ignoreOwnVisualAction: true,
    });

    assert.equal(window.NekoCatMindActionProviders.dryRun('cat1_harass_hiss').reason, 'active_independent_action',
        'the selector itself still waits for the petting presentation');
    assert.equal(preflight().allowed, true, 'only the own petting presentation blocks: the poke may stop it');
    for (const blocker of ['edgePeek', 'playground', 'desktop', 'eat', 'otherVisual']) {
        state[blocker] = true;
        const decision = preflight();
        assert.equal(decision.allowed, false, blocker);
        state[blocker] = false;
    }
    state.edgePeek = true;
    assert.equal(preflight().reason, 'edge_peek_active', 'later checks still run after the skipped visual action');
});
