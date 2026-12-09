// The guide's "click the chat avatar tool button" step, on the externalized chat side.
//
// The pet window posts `yui_guide_click_avatar_tool_button` to the standalone
// chat window (interaction-takeover.js clickExternalizedChatAvatarToolButton).
// Its handler used to call a bare `clickYuiGuideAvatarToolButton`, which was
// never defined anywhere, so the step threw a ReferenceError every time.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.resolve(__dirname, '..', '..');
const bridgePath = path.join(repoRoot, 'static/app/app-interpage/cross-window-broadcast-and-bridge.js');
const targetsPath = path.join(repoRoot, 'static/app/app-interpage/guide-targets.js');
const registryApi = require(path.join(repoRoot, 'static/tutorial/core/target-geometry-registry.js'));

function sliceRelayHandler() {
    const source = fs.readFileSync(bridgePath, 'utf8');
    const start = source.indexOf('    function handleYuiGuideRelayedMessage(');
    const end = source.indexOf('    I.handleYuiGuideRelayedCustomEvent = function', start);
    assert.ok(start >= 0 && end > start, 'relay handler must exist');
    // Keep source offsets so stack traces point at the real lines.
    return source.slice(0, start).replace(/[^\r\n]/g, ' ') + source.slice(start, end);
}

test('the relay routes the avatar tool click to a defined interpage helper', () => {
    const calls = [];
    const I = {
        yuiGuidePcOverlayLifecycleClosed: false,
        isYuiGuideLifecycleStartAction: () => false,
        isYuiGuideLifecycleScopedAction: () => false,
        isYuiGuideMessageForCurrentLifecycle: () => true,
        isStandaloneChatPage: () => true,
        ensureYuiGuideExternalChatExpanded: () => calls.push('expand'),
        clickYuiGuideAvatarToolButton: () => calls.push('click'),
    };
    const context = { I };
    vm.createContext(context);
    vm.runInContext(`${sliceRelayHandler()}\nresult = handleYuiGuideRelayedMessage(message);`,
        Object.assign(context, { message: { action: 'yui_guide_click_avatar_tool_button', reason: 'day2' } }),
        { filename: bridgePath });

    assert.equal(context.result, true);
    assert.deepEqual(calls, ['expand', 'click']);
});

function loadGuideTargets(elementsBySelector) {
    const document = {
        querySelectorAll: (selector) => elementsBySelector[selector] || [],
        querySelector: (selector) => (elementsBySelector[selector] || [])[0] || null,
        getElementById: () => null,
    };
    const window = {
        YuiGuideCommon: {
            createTutorialTargetGeometryRegistry: registryApi.createTutorialTargetGeometryRegistry,
        },
        __appInterpageParts: {
            yuiGuideInterpageResources: { addEventListener() {} },
        },
    };
    const context = { window, document, console };
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(targetsPath, 'utf8'), context, { filename: targetsPath });
    return window.__appInterpageParts;
}

function fakeButton(width) {
    return {
        clicks: 0,
        getBoundingClientRect: () => ({ left: 10, top: 10, width, height: width }),
        click() { this.clicks += 1; },
    };
}

const AVATAR_TOOL_BUTTON = '#react-chat-window-root .compact-input-tool-item-avatar > .composer-emoji-btn';

test('the helper clicks the visible chat avatar tool button', () => {
    const button = fakeButton(32);
    const I = loadGuideTargets({ [AVATAR_TOOL_BUTTON]: [button] });

    assert.equal(I.clickYuiGuideAvatarToolButton(), true);
    assert.equal(button.clicks, 1);
});

test('the helper leaves a hidden button alone', () => {
    const button = fakeButton(0);
    const I = loadGuideTargets({ [AVATAR_TOOL_BUTTON]: [button] });

    assert.equal(I.clickYuiGuideAvatarToolButton(), false);
    assert.equal(button.clicks, 0);
});
