const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');

const { stripTypeScriptTypes } = require('node:module');
const path = require('node:path');

function loadButtons(options = {}) {
    const window = {};
    const script = flatDomainScript('static/app/app-buttons.js', options);
    vm.runInNewContext(script, { window, console: { warn() {} }, Date });
    return window.appButtons;
}

const host = loadButtons();
const TOOL_ID = 'local-12345678-1234-4123-8123-123456789abc';
const base = {
  interactionId: 'host-v3-1',
  toolId: TOOL_ID,
  target: 'avatar',
  actionId: 'interact',
  intensity: 'normal',
  touchZone: 'head',
  timestamp: 1,
};
const normalize = payload => {
  const result = host.normalizeAvatarInteractionPayload(payload);
  return result ? JSON.parse(JSON.stringify(result)) : null;
};

test('Host keeps v2 changeIndex and accepts only a v3 stable image fact', () => {
  assert.equal(normalize({ ...base, toolRevision: '2-1', changeIndex: 0 }).change_index, 0);
  const v3 = normalize({ ...base, toolRevision: '3-1', imageId: 'img-a' });
  assert.equal(v3.image_id, 'img-a');
  assert.equal(v3.tool_revision, '3-1');
  assert.equal(Object.hasOwn(v3, 'change_index'), false);
  assert.equal(normalize({ ...base, toolRevision: '3-1', imageId: 'img-a', changeIndex: 0 }), null);
  assert.equal(normalize({ ...base, toolRevision: '2-1', changeIndex: 0, imageId: 'img-a' }), null);
  assert.equal(normalize({ ...base, toolRevision: '3-1', imageId: 'img-INVALID' }), null);
  assert.equal(normalize({ ...base, toolRevision: '4-1', imageId: 'img-a' }), null);
});

test('Host preserves an explicit v3 special miss and refuses ambiguous or coerced facts', () => {
  const v3 = { ...base, toolRevision: '3-1', imageId: 'img-a' };
  assert.equal(normalize({ ...v3, specialTriggered: false }).special_triggered, false);
  assert.equal(normalize({ ...v3, specialTriggered: 'false' }), null);
  assert.equal(normalize({ ...v3, specialTriggered: true, special_triggered: false }), null);
  assert.equal(normalize({ ...v3, image_id: 'img-b' }), null);
});

test('the complete avatar tool validator can run with only Node type stripping', {
    skip: typeof stripTypeScriptTypes !== 'function',
}, () => {
    // Keep the other app-shell fixtures on their regular compiler path.
    const absent = path.resolve(__dirname, 'missing-package/package.json');
    let nativeCalls = 0;
    const buttons = loadButtons({
        appShellPackageJson: absent,
        reactChatPackageJson: absent,
        nodePath: '',
        stripTypeScriptTypes(source, options) {
            nativeCalls++;
            return stripTypeScriptTypes(source, options);
        },
    });
    assert.equal(nativeCalls, 1);
    const rps = {
        interactionId: 'round', target: 'avatar', toolId: 'rps', timestamp: 123,
        userGesture: 'rock', avatarGesture: 'scissors', roundResult: 'user_win',
    };
    const result = buttons.normalizeAvatarInteractionPayload(rps);
    assert.equal(result.round_result, 'user_win');
    assert.equal(result.interaction_id, 'round');
    assert.equal(buttons.normalizeAvatarInteractionPayload({ ...rps, roundResult: 'avatar_win' }), null);
    assert.equal(buttons.normalizeAvatarInteractionPayload({ ...base, toolRevision: '2-5', changeIndex: '3' }), null);
    assert.equal(buttons.normalizeAvatarInteractionPayload({ ...base, toolRevision: '2-5', changeIndex: 3 }).change_index, 3);
});
