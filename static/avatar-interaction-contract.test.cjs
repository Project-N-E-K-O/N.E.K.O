const { readWebSocketSource } = require('../tests/support/websocket-source.cjs');
const { flatDomainScript } = require('../tests/helpers/flat-domain-source.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const test = require('node:test');
const vm = require('node:vm');

function loadAppButtons(options = {}) {
  const context = {
    console: {
      debug() {},
      error() {},
      log() {},
      warn() {},
    },
    window: {
      appConst: {},
      appState: {},
      appUtils: {},
      ...(options.window || {}),
    },
    ...(options.globals || {}),
  };
  vm.createContext(context);
  vm.runInContext(
    flatDomainScript('static/app/app-buttons.js'),
    context,
  );
  return context.window.appButtons;
}

function runPythonContractScript(script, args = []) {
  return JSON.parse(execFileSync(
    'uv',
    ['run', 'python', '-c', script, ...args],
    { cwd: path.resolve(__dirname, '..'), encoding: 'utf8' },
  ));
}

function createLifecycleHarness(windowOverrides = {}) {
  let now = 100_000;
  let nextTimerId = 0;
  const timers = new Map();
  const listeners = new Map();
  const sent = [];
  const socket = {
    readyState: 1,
    send(payload) {
      sent.push(JSON.parse(payload));
    },
  };
  class FakeDate extends Date {
    static now() {
      return now;
    }
  }
  class FakeCustomEvent {
    constructor(type, init = {}) {
      this.type = type;
      this.detail = init.detail;
    }
  }
  const window = {
    appConst: {},
    appState: { socket },
    appUtils: {},
    addEventListener(type, listener) {
      const current = listeners.get(type) || [];
      current.push(listener);
      listeners.set(type, current);
    },
    removeEventListener(type, listener) {
      listeners.set(type, (listeners.get(type) || []).filter(item => item !== listener));
    },
    dispatchEvent(event) {
      for (const listener of listeners.get(event.type) || []) listener(event);
      return true;
    },
    setTimeout(callback, delayMs) {
      const id = ++nextTimerId;
      timers.set(id, { callback, dueAt: now + Number(delayMs || 0) });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    ensureWebSocketOpen: async () => {},
    ...windowOverrides,
  };
  const appButtons = loadAppButtons({
    window,
    globals: {
      CustomEvent: FakeCustomEvent,
      Date: FakeDate,
      WebSocket: { OPEN: 1 },
    },
  });
  appButtons.ensureAvatarInteractionTextContinuationLifecycle();

  function dispatch(type, detail) {
    for (const listener of listeners.get(type) || []) listener({ detail });
  }

  function advance(ms) {
    now += ms;
    while (true) {
      const due = Array.from(timers.entries())
        .filter(([, timer]) => timer.dueAt <= now)
        .sort((left, right) => left[1].dueAt - right[1].dueAt)[0];
      if (!due) break;
      timers.delete(due[0]);
      due[1].callback();
    }
  }

  return { advance, appButtons, dispatch, sent };
}

function interactionPayload(interactionId) {
  return {
    interactionId,
    toolId: 'lollipop',
    actionId: 'offer',
    target: 'avatar',
    pointer: { clientX: 10, clientY: 20 },
    timestamp: 100,
    intensity: 'normal',
  };
}

function interactionTurnMeta(interactionId) {
  return {
    kind: 'avatar_interaction',
    interaction_id: interactionId,
  };
}

test('assistant lifecycle forwards legacy and mirror response metadata', () => {
  const websocketSource = readWebSocketSource();
  assert.match(
    websocketSource,
    /var assistantResponseMeta = response\.meta !== undefined\s*\? response\.meta\s*:\s*response\.metadata;/,
  );
  assert.match(
    websocketSource,
    /ensureAssistantTurnStarted\(\s*'assistant_response_first_chunk',\s*response\.turn_id,\s*assistantResponseMeta\s*,/,
  );
  assert.match(
    websocketSource,
    /emitAssistantLifecycleEvent\('neko-assistant-turn-end', \{[\s\S]*?meta: response\.meta[\s\S]*?\}\);/,
  );
});

test('avatar interaction host and backend contracts stay in parity', () => {
  const { avatarInteractionContract: hostContract } = loadAppButtons();
  const backendScript = String.raw`
import json
from config.prompts.avatar_interaction_contract import (
    AVATAR_INTERACTION_ALLOWED_TOUCH_ZONES,
    AVATAR_INTERACTION_TOOL_CONTRACT,
)

print(json.dumps({
    "touchZones": sorted(AVATAR_INTERACTION_ALLOWED_TOUCH_ZONES),
    "tools": {
        tool_id: {
            "actions": {
                action_id: sorted(intensities)
                for action_id, intensities in tool_contract["actions"].items()
            },
            "acceptsTouchZone": tool_contract["touch_zone"],
            "booleanField": tool_contract["boolean_field"],
            "roundChoice": tool_contract["round_choice"],
        }
        for tool_id, tool_contract in AVATAR_INTERACTION_TOOL_CONTRACT.items()
    },
}, sort_keys=True))
`;
  const backendContract = runPythonContractScript(backendScript);
  const normalizedHostContract = {
    touchZones: Array.from(hostContract.touchZones).sort(),
    tools: Object.fromEntries(Object.entries(hostContract.tools).map(([toolId, tool]) => [
      toolId,
      {
        actions: Object.fromEntries(Object.entries(tool.actions).map(([actionId, values]) => [
          actionId,
          Array.from(values).sort(),
        ])),
        acceptsTouchZone: tool.acceptsTouchZone,
        booleanField: tool.booleanField && tool.booleanField.output,
        roundChoice: tool.roundChoice,
      },
    ])),
  };

  assert.deepEqual(normalizedHostContract, backendContract);
  for (const tool of Object.values(hostContract.tools)) {
    if (!tool.booleanField) continue;
    const expectedInput = tool.booleanField.output.replace(/_([a-z])/g, (_, letter) => letter.toUpperCase());
    assert.equal(tool.booleanField.input, expectedInput);
  }
});

test('avatar interaction host normalizer isolates each tool special fields', () => {
  const { normalizeAvatarInteractionPayload: normalize } = loadAppButtons();
  const base = {
    interactionId: 'interaction-1',
    actionId: 'offer',
    target: 'avatar',
    pointer: { clientX: 12, clientY: 34 },
    timestamp: 1234,
    rewardDrop: true,
    easterEgg: true,
  };

  const lollipop = normalize({ ...base, toolId: 'lollipop', intensity: 'normal' });
  assert.equal(lollipop.intensity, 'normal');
  assert.equal(lollipop.touch_zone, undefined);
  assert.equal(lollipop.reward_drop, undefined);
  assert.equal(lollipop.easter_egg, undefined);

  const fist = normalize({
    ...base,
    toolId: 'fist',
    actionId: 'poke',
    intensity: 'rapid',
    touchZone: 'head',
  });
  assert.equal(fist.intensity, 'rapid');
  assert.equal(fist.touch_zone, 'head');
  assert.equal(fist.reward_drop, true);
  assert.equal(fist.easter_egg, undefined);

  const hammer = normalize({
    ...base,
    toolId: 'hammer',
    actionId: 'bonk',
    intensity: 'easter_egg',
    touchZone: 'head',
  });
  assert.equal(hammer.intensity, 'easter_egg');
  assert.equal(hammer.touch_zone, 'head');
  assert.equal(hammer.reward_drop, undefined);
  assert.equal(hammer.easter_egg, true);
});

test('avatar interaction host normalizer accepts exactly the nine canonical rps rounds', () => {
  const { normalizeAvatarInteractionPayload: normalize } = loadAppButtons();
  const rounds = [
    ['rock', 'rock', 'draw'],
    ['rock', 'scissors', 'user_win'],
    ['rock', 'paper', 'avatar_win'],
    ['scissors', 'rock', 'avatar_win'],
    ['scissors', 'scissors', 'draw'],
    ['scissors', 'paper', 'user_win'],
    ['paper', 'rock', 'user_win'],
    ['paper', 'scissors', 'avatar_win'],
    ['paper', 'paper', 'draw'],
  ];
  for (const [userGesture, avatarGesture, roundResult] of rounds) {
    const normalized = normalize({
      interactionId: `rps-${userGesture}-${avatarGesture}`,
      toolId: 'rps',
      target: 'avatar',
      pointer: { clientX: 12, clientY: 34 },
      timestamp: 1234,
      userGesture,
      avatarGesture,
      roundResult,
    });
    assert.deepEqual(
      [normalized.user_gesture, normalized.avatar_gesture, normalized.round_result],
      [userGesture, avatarGesture, roundResult],
    );
    assert.equal(normalized.action_id, undefined);
    assert.equal(normalized.intensity, undefined);
    assert.equal(normalized.touch_zone, undefined);
  }
});

test('avatar interaction host normalizer rejects incomplete, contradictory, and extra rps facts', () => {
  const { normalizeAvatarInteractionPayload: normalize } = loadAppButtons();
  const valid = {
    interactionId: 'rps-strict',
    toolId: 'rps',
    target: 'avatar',
    timestamp: 1,
    userGesture: 'rock',
    avatarGesture: 'scissors',
    roundResult: 'user_win',
  };
  for (const payload of [
    { ...valid, roundResult: 'avatar_win' },
    { ...valid, userGesture: 'unknown' },
    { ...valid, userGesture: 'unknown', avatarGesture: 'unknown', roundResult: 'draw' },
    { ...valid, avatarGesture: undefined },
    { ...valid, actionId: 'play' },
    { ...valid, intensity: 'normal' },
    { ...valid, touchZone: 'head' },
    { ...valid, userVariant: 'primary' },
  ]) {
    assert.equal(normalize(payload), null);
  }
});

test('avatar interaction host normalizer rejects unsupported tools and preserves wire facts', () => {
  const { normalizeAvatarInteractionPayload: normalize } = loadAppButtons();
  assert.equal(normalize({
    interactionId: 'unsupported-1',
    toolId: 'unsupported-tool',
    actionId: 'unknown-action',
    target: 'avatar',
    timestamp: 1,
  }), null);

  const normalized = normalize({
    interactionId: 'hammer-1',
    toolId: 'hammer',
    actionId: 'bonk',
    target: 'avatar',
    pointer: { clientX: 8.5, clientY: 9.25 },
    timestamp: 99,
    intensity: 'easter_egg',
    touchZone: 'head',
    easterEgg: true,
    textContext: ` ${'x'.repeat(90)} `,
  });
  assert.equal(normalized.action, 'avatar_interaction');
  assert.equal(normalized.interaction_id, 'hammer-1');
  assert.equal(normalized.intensity, 'easter_egg');
  assert.equal(normalized.easter_egg, true);
  assert.equal(normalized.text_context.length, 80);
  assert.equal(normalized.pointer.clientX, 8.5);
  assert.equal(normalized.pointer.clientY, 9.25);
});

test('avatar interaction host normalizer accepts the strict local base contract', () => {
  const { normalizeAvatarInteractionPayload: normalize } = loadAppButtons();
  const base = {
    interactionId: 'local-interaction-1',
    toolId: 'local-12345678-1234-4123-8123-123456789abc',
    actionId: 'interact',
    target: 'avatar',
    pointer: { clientX: 12, clientY: 34 },
    timestamp: 1234,
    intensity: 'normal',
    touchZone: 'head',
    toolRevision: '2-123',
    changeIndex: 1,
  };
  const minimal = normalize(base);
  assert.equal(minimal.tool_id, base.toolId);
  assert.equal(minimal.action_id, 'interact');
  assert.equal(minimal.tool_revision, '2-123');
  assert.equal(minimal.change_index, 1);
  assert.equal(normalize({ ...base, toolRevision: 'stale' }), null);
  const { toolRevision: _toolRevision, ...withoutToolRevision } = base;
  assert.equal(normalize(withoutToolRevision), null);
  assert.equal(normalize({ ...base, changeIndex: -1 }), null);
  assert.equal(normalize({ ...base, changeIndex: 1.5 }), null);
  assert.equal(normalize({ ...base, changeIndex: Number.MAX_SAFE_INTEGER + 1 }), null);
  const { changeIndex: _changeIndex, ...withoutChangeIndex } = base;
  assert.equal(normalize(withoutChangeIndex), null);
  assert.equal(normalize({ ...base, specialTriggered: false }).special_triggered, false);
  assert.equal(normalize({ ...base, unexpected: true }), null);
  assert.equal(normalize({ ...base, actionId: 'poke' }), null);
  assert.equal(normalize({ ...base, intensity: 'burst' }), null);
  assert.equal(normalize({ ...base, toolId: 'local-not-a-uuid' }), null);
});

test('avatar interaction host normalizer rejects invalid identity fields', () => {
  const { normalizeAvatarInteractionPayload: normalize } = loadAppButtons();
  assert.equal(normalize({
    interactionId: 'invalid-action',
    toolId: 'fist',
    actionId: 'bonk',
    target: 'avatar',
  }), null);
  assert.equal(normalize({
    interactionId: 'invalid-target',
    toolId: 'fist',
    actionId: 'poke',
    target: 'canvas',
  }), null);
  assert.equal(normalize({
    interactionId: '   ',
    toolId: 'fist',
    actionId: 'poke',
    target: 'avatar',
  }), null);
});

test('avatar interaction host normalizer rejects every action missing or invalid intensity', () => {
  const {
    avatarInteractionContract: contract,
    normalizeAvatarInteractionPayload: normalize,
  } = loadAppButtons();
  for (const [toolId, tool] of Object.entries(contract.tools)) {
    for (const actionId of Object.keys(tool.actions)) {
      for (const intensity of [undefined, 'unsupported-intensity']) {
        const normalized = normalize({
          interactionId: `${toolId}-${actionId}`,
          toolId,
          actionId,
          target: 'avatar',
          timestamp: 1,
          ...(tool.acceptsTouchZone ? { touchZone: 'head' } : {}),
          ...(intensity === undefined ? {} : { intensity }),
        });
        assert.equal(normalized, null, `${toolId}/${actionId}/${intensity}`);
      }
    }
  }
});

test('avatar interaction host normalizer enforces touch zones and protects other boundaries', () => {
  const { normalizeAvatarInteractionPayload: normalize } = loadAppButtons();
  const lollipop = normalize({
    interactionId: 'lollipop-boundaries',
    toolId: 'lollipop',
    actionId: 'offer',
    target: 'avatar',
    timestamp: 0,
    intensity: 'normal',
    pointer: { clientX: 1, clientY: Number.POSITIVE_INFINITY },
    text_context: 'snake text',
    rewardDrop: true,
    easterEgg: true,
  });
  assert.ok(lollipop.timestamp > 0);
  assert.equal(lollipop.touch_zone, undefined);
  assert.equal(lollipop.pointer, undefined);
  assert.equal(lollipop.text_context, 'snake text');

  assert.equal(normalize({
    interactionId: 'lollipop-with-touch-zone',
    toolId: 'lollipop',
    actionId: 'offer',
    target: 'avatar',
    timestamp: 1,
    intensity: 'normal',
    touchZone: 'head',
  }), null);
  assert.equal(normalize({
    interactionId: 'lollipop-with-null-touch-zone',
    toolId: 'lollipop',
    actionId: 'offer',
    target: 'avatar',
    timestamp: 1,
    intensity: 'normal',
    touchZone: null,
  }), null);

  const fist = normalize({
    interactionId: 'fist-boundaries',
    toolId: 'fist',
    actionId: 'poke',
    target: 'avatar',
    timestamp: 1,
    intensity: 'normal',
    touch_zone: ' FACE ',
    rewardDrop: false,
  });
  assert.equal(fist.touch_zone, 'face');
  assert.equal(fist.reward_drop, undefined);

  assert.equal(normalize({
    interactionId: 'fist-without-touch-zone',
    toolId: 'fist',
    actionId: 'poke',
    target: 'avatar',
    timestamp: 1,
    intensity: 'normal',
  }), null);

  const hammer = {
    interactionId: 'hammer-contradiction', toolId: 'hammer', actionId: 'bonk',
    target: 'avatar', timestamp: 1, touchZone: 'head',
  };
  assert.equal(normalize({ ...hammer, intensity: 'normal', easterEgg: true }), null);
  assert.equal(normalize({ ...hammer, intensity: 'easter_egg' }), null);

  for (const rewardDrop of [null, 2, 'yes']) {
    assert.equal(normalize({
      interactionId: 'fist-invalid-bool',
      toolId: 'fist',
      actionId: 'poke',
      target: 'avatar',
      timestamp: 1,
      intensity: 'normal',
      touchZone: 'head',
      rewardDrop,
    }), null);
  }
});

test('avatar interaction host and backend normalizers preserve the same alias facts', () => {
  const { normalizeAvatarInteractionPayload: normalize } = loadAppButtons();
  const cases = [
    {
      interactionId: 'camel-fist',
      toolId: ' FIST ',
      actionId: ' POKE ',
      target: 'avatar',
      pointer: { clientX: 12.5, clientY: 34 },
      timestamp: 11,
      intensity: ' RAPID ',
      touchZone: ' FACE ',
      rewardDrop: true,
      textContext: 'camel text',
    },
    {
      interaction_id: 'snake-fist',
      tool_id: 'fist',
      action_id: 'poke',
      target: 'avatar',
      pointer: { client_x: '8.5', client_y: 9.25 },
      timestamp: 12.9,
      intensity: 'rapid',
      touch_zone: 'ear',
      reward_drop: 'TRUE',
      text_context: 'snake text',
    },
    {
      interaction_id: 'snake-hammer',
      interactionId: 'camel-hammer',
      tool_id: 'hammer',
      toolId: 'fist',
      action_id: 'bonk',
      actionId: 'poke',
      target: 'avatar',
      pointer: { client_x: null, clientX: 4, client_y: null, clientY: 5 },
      timestamp: 13,
      intensity: 'easter_egg',
      touch_zone: 'body',
      touchZone: 'head',
      easter_egg: '1',
      easterEgg: false,
      text_context: '',
      textContext: 'camel text must not win',
    },
    {
      interactionId: 'lollipop-isolation',
      toolId: 'lollipop',
      actionId: 'offer',
      target: 'avatar',
      pointer: { clientX: 1, clientY: 2 },
      timestamp: 14,
      intensity: 'burst',
      touch_zone: 'head',
      reward_drop: true,
      easter_egg: true,
    },
  ];
  const backendScript = String.raw`
import json
import sys
from config.prompts.avatar_interaction_contract import normalize_avatar_interaction_payload

def sanitize(value):
    text = str(value or '').strip()
    return text[:80].rstrip()

print(json.dumps([
    normalize_avatar_interaction_payload(payload, sanitize_text_context=sanitize)
    for payload in json.loads(sys.argv[1])
], sort_keys=True))
`;
  const backend = runPythonContractScript(backendScript, [JSON.stringify(cases)]);

  function canonicalHost(payload) {
    const result = normalize(payload);
    return result && {
      interaction_id: result.interaction_id,
      tool_id: result.tool_id,
      action_id: result.action_id,
      target: result.target,
      timestamp: result.timestamp,
      intensity: result.intensity,
      reward_drop: result.reward_drop === true,
      easter_egg: result.easter_egg === true,
      touch_zone: result.touch_zone || '',
      text_context: result.text_context || '',
      pointer: result.pointer
        ? { client_x: result.pointer.clientX, client_y: result.pointer.clientY }
        : null,
    };
  }

  assert.deepEqual(cases.map(canonicalHost), backend);
});

test('the host rps payload is accepted unchanged as one backend round', () => {
  const { normalizeAvatarInteractionPayload: normalize } = loadAppButtons();
  const hostPayload = normalize({
    interactionId: 'rps-host-backend',
    toolId: 'rps',
    target: 'avatar',
    pointer: { clientX: 10, clientY: 20 },
    timestamp: 100,
    userGesture: 'scissors',
    avatarGesture: 'paper',
    roundResult: 'user_win',
  });
  const backendScript = String.raw`
import json
import sys
from config.prompts.avatar_interaction_contract import normalize_avatar_interaction_payload

print(json.dumps(normalize_avatar_interaction_payload(json.loads(sys.argv[1])), sort_keys=True))
`;
  const backend = runPythonContractScript(backendScript, [JSON.stringify(hostPayload)]);

  assert.equal(backend.interaction_id, hostPayload.interaction_id);
  assert.equal(backend.tool_id, 'rps');
  assert.equal(backend.user_gesture, hostPayload.user_gesture);
  assert.equal(backend.avatar_gesture, hostPayload.avatar_gesture);
  assert.equal(backend.round_result, hostPayload.round_result);
  assert.equal(backend.action_id, undefined);
  assert.equal(backend.intensity, undefined);
});

test('avatar interaction host sends without owning model emotion state', async () => {
  const appliedEmotions = [];
  const harness = createLifecycleHarness({
    LanLan1: {
      setEmotion(emotion) {
        appliedEmotions.push(emotion);
      },
    },
    live2dManager: { currentEmotion: 'neutral' },
  });

  assert.equal(
    await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('no-host-emotion')),
    true,
  );
  assert.equal(harness.sent.length, 1);
  assert.deepEqual(appliedEmotions, []);

  harness.dispatch('neko-assistant-emotion-ready', {
    turnId: 'assistant-turn',
    emotion: 'happy',
  });
  harness.advance(2200);
  assert.deepEqual(appliedEmotions, []);
});

test('avatar interaction host re-checks validity after the reconnect wait and frees the gate when stale', async () => {
  let valid = true;
  const harness = createLifecycleHarness({
    ensureWebSocketOpen: async () => {
      valid = false;
    },
  });

  assert.equal(
    await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('stale-1'), {
      isStillValid: () => valid,
    }),
    false,
  );
  assert.equal(harness.sent.length, 0, 'a stale interaction must not reach the socket');

  // 被丢弃的那条不占发送闸门，也不挂着延迟文本：下一条立刻能发
  assert.equal(
    await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('stale-2')),
    true,
  );
  assert.deepEqual(harness.sent.map(item => item.interaction_id), ['stale-2']);
});

test('rps reuses the established pending-turn and ack gate', async () => {
  const harness = createLifecycleHarness();
  const round = interactionId => ({
    interactionId,
    toolId: 'rps',
    target: 'avatar',
    pointer: { clientX: 10, clientY: 20 },
    timestamp: 100,
    userGesture: 'rock',
    avatarGesture: 'scissors',
    roundResult: 'user_win',
  });

  assert.equal(await harness.appButtons.sendAvatarInteractionPayload(round('rps-ack-1')), true);
  assert.equal(await harness.appButtons.sendAvatarInteractionPayload(round('rps-ack-2')), false);
  assert.deepEqual(
    [harness.sent[0].user_gesture, harness.sent[0].avatar_gesture, harness.sent[0].round_result],
    ['rock', 'scissors', 'user_win'],
  );
  assert.equal(harness.sent[0].action_id, undefined);
  assert.equal(harness.sent[0].intensity, undefined);

  harness.dispatch('neko-avatar-interaction-ack', {
    interactionId: 'rps-ack-1',
    accepted: false,
  });
  harness.advance(600);
  assert.equal(await harness.appButtons.sendAvatarInteractionPayload(round('rps-ack-2')), true);
});

test('avatar interaction continuation keeps slow replies pending until a late ack', async () => {
  const harness = createLifecycleHarness();
  assert.equal(await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('slow-1')), true);
  assert.equal(harness.sent.length, 1);

  harness.advance(9000);
  assert.equal(await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('slow-2')), false);
  assert.equal(harness.sent.length, 1);

  harness.dispatch('neko-avatar-interaction-ack', {
    interaction_id: 'slow-1',
    accepted: true,
    reason: 'delivered',
  });
  assert.equal(await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('slow-2')), true);
  assert.equal(harness.sent.length, 2);
});

test('avatar interaction continuation waits briefly for final ack after the matching turn ends', async () => {
  const harness = createLifecycleHarness();
  assert.equal(await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('turn-1')), true);
  harness.dispatch('neko-assistant-turn-start', {
    turn_id: 'assistant-turn-1',
    meta: interactionTurnMeta('turn-1'),
  });
  harness.advance(60001);
  assert.equal(await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('turn-2')), false);

  harness.dispatch('neko-assistant-turn-end', {
    turn_id: 'unrelated-turn',
    meta: interactionTurnMeta('turn-1'),
  });
  harness.advance(2000);
  assert.equal(await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('turn-2')), false);

  harness.dispatch('neko-assistant-turn-end', {
    turn_id: 'assistant-turn-1',
    meta: interactionTurnMeta('turn-1'),
  });
  harness.advance(1999);
  assert.equal(await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('turn-2')), false);
  harness.dispatch('neko-avatar-interaction-ack', {
    interactionId: 'turn-1',
    accepted: true,
    reason: 'delivered',
  });
  assert.equal(await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('turn-2')), true);
});

test('avatar interaction continuation has a separate active-turn safety timeout', async () => {
  const harness = createLifecycleHarness();
  await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('active-timeout-1'));
  harness.dispatch('neko-assistant-turn-start', {
    turnId: 'active-timeout-turn',
    meta: interactionTurnMeta('active-timeout-1'),
  });

  harness.advance(599999);
  assert.equal(
    await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('active-timeout-2')),
    false,
  );
  harness.advance(1);
  assert.equal(
    await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('active-timeout-2')),
    true,
  );
});

test('avatar interaction continuation releases after final-ack grace or no-signal timeout', async () => {
  const turnHarness = createLifecycleHarness();
  await turnHarness.appButtons.sendAvatarInteractionPayload(interactionPayload('grace-1'));
  turnHarness.dispatch('neko-assistant-turn-start', {
    turnId: 'turn-grace',
    meta: interactionTurnMeta('grace-1'),
  });
  turnHarness.dispatch('neko-assistant-turn-end', {
    turnId: 'turn-grace',
    meta: interactionTurnMeta('grace-1'),
  });
  turnHarness.advance(2000);
  assert.equal(await turnHarness.appButtons.sendAvatarInteractionPayload(interactionPayload('grace-2')), true);

  const timeoutHarness = createLifecycleHarness();
  await timeoutHarness.appButtons.sendAvatarInteractionPayload(interactionPayload('timeout-1'));
  timeoutHarness.advance(59999);
  assert.equal(await timeoutHarness.appButtons.sendAvatarInteractionPayload(interactionPayload('timeout-2')), false);
  timeoutHarness.advance(1);
  assert.equal(await timeoutHarness.appButtons.sendAvatarInteractionPayload(interactionPayload('timeout-2')), true);
});

test('unrelated assistant turns do not advance or release the pending interaction', async () => {
  const harness = createLifecycleHarness();
  await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('unrelated-1'));

  harness.dispatch('neko-assistant-turn-start', {
    turnId: 'ordinary-turn',
    meta: { kind: 'ordinary', interaction_id: 'unrelated-1' },
  });
  harness.dispatch('neko-assistant-turn-end', {
    turnId: 'ordinary-turn',
    meta: { kind: 'ordinary', interaction_id: 'unrelated-1' },
  });
  harness.dispatch('neko-assistant-turn-start', {
    turnId: 'other-avatar-turn',
    meta: interactionTurnMeta('some-other-interaction'),
  });
  harness.dispatch('neko-assistant-turn-end', {
    turnId: 'other-avatar-turn',
    meta: interactionTurnMeta('some-other-interaction'),
  });

  harness.advance(2000);
  assert.equal(
    await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('unrelated-2')),
    false,
  );
  harness.advance(57999);
  assert.equal(
    await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('unrelated-2')),
    false,
  );
  harness.advance(1);
  assert.equal(
    await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('unrelated-2')),
    true,
  );
});

test('matching turn end advances without tagged start and duplicate or late signals are idempotent', async () => {
  const harness = createLifecycleHarness();
  await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('idempotent-1'));

  harness.dispatch('neko-assistant-turn-start', { turnId: 'idempotent-turn' });
  harness.dispatch('neko-assistant-turn-end', {
    turnId: 'idempotent-turn',
    meta: interactionTurnMeta('idempotent-1'),
  });
  harness.advance(1000);
  harness.dispatch('neko-assistant-turn-start', {
    turnId: 'idempotent-turn',
    meta: interactionTurnMeta('idempotent-1'),
  });
  harness.dispatch('neko-assistant-turn-end', {
    turnId: 'idempotent-turn',
    meta: interactionTurnMeta('idempotent-1'),
  });
  harness.advance(1000);
  assert.equal(
    await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('idempotent-2')),
    true,
  );

  harness.dispatch('neko-assistant-turn-start', {
    turnId: 'idempotent-turn',
    meta: interactionTurnMeta('idempotent-1'),
  });
  harness.dispatch('neko-assistant-turn-end', {
    turnId: 'idempotent-turn',
    meta: interactionTurnMeta('idempotent-1'),
  });
  harness.dispatch('neko-avatar-interaction-ack', {
    interaction_id: 'idempotent-1',
    accepted: true,
    reason: 'delivered',
  });
  harness.advance(601);
  assert.equal(
    await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('idempotent-3')),
    false,
  );

  harness.dispatch('neko-avatar-interaction-ack', {
    interaction_id: 'idempotent-2',
    accepted: false,
    reason: 'busy',
  });
  assert.equal(
    await harness.appButtons.sendAvatarInteractionPayload(interactionPayload('idempotent-3')),
    true,
  );
});
