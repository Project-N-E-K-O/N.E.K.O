'use strict';
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const APP_AGENT_PATH = path.resolve(__dirname, '../../static/app/app-agent.js');

function loadAppAgent() {
  const statusEl = {
    textContent: '',
    attributes: new Map([['data-i18n', 'agent.idle']]),
    style: { color: '' },
    removeAttribute(name) {
      this.attributes.delete(name);
    },
  };
  const alerts = [];
  const listeners = new Map();

  const windowObj = {
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener() {},
    showAlert(msg, title) {
      alerts.push({ msg, title });
      return Promise.resolve();
    },
    t(key) {
      return `t:${key}`;
    },
  };

  const documentObj = {
    getElementById(id) {
      return id === 'live2d-agent-status' ? statusEl : null;
    },
    addEventListener() {},
    removeEventListener() {},
  };

  const timers = [];
  const storage = new Map();
  const context = {
    localStorage: { getItem: (key) => storage.get(key), setItem: (key, value) => storage.set(key, value) },
    window: windowObj,
    document: documentObj,
    console: { log() {}, warn() {}, error() {} },
    fetch: async () => ({ ok: true, json: async () => ({}) }),
    setTimeout(fn, delay) {
      const id = timers.length + 1;
      timers.push({ id, fn, delay });
      return id;
    },
    clearTimeout() {},
    setInterval() { return 1; },
    clearInterval() {},
    Date,
    Promise,
    Map,
    Set,
    Array,
    String,
    Object,
  };
  windowObj.window = windowObj;
  windowObj.document = documentObj;

  const source = flatDomainScript(APP_AGENT_PATH);
  vm.runInNewContext(source, context, { filename: APP_AGENT_PATH });
  return { windowObj, statusEl, alerts };
}

test('F0587: exposes setFloatingAgentStatus and maybeShowContentFilterModal on window', async () => {
  const { windowObj, statusEl, alerts } = loadAppAgent();

  assert.equal(typeof windowObj.setFloatingAgentStatus, 'function');
  assert.equal(typeof windowObj.maybeShowContentFilterModal, 'function');
  assert.equal(windowObj.appAgent.setFloatingAgentStatus, windowObj.setFloatingAgentStatus);
  assert.equal(windowObj.appAgent.maybeShowContentFilterModal, windowObj.maybeShowContentFilterModal);

  windowObj.setFloatingAgentStatus('Agent failed', 'failed');
  assert.equal(statusEl.textContent, 'Agent failed');
  assert.equal(statusEl.attributes.has('data-i18n'), false);
  assert.equal(statusEl.style.color, '#ff4d4f');

  windowObj.maybeShowContentFilterModal('data_inspection_failed');
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(alerts.length, 1);
  assert.equal(alerts[0].title, 't:common.alert');
  assert.equal(alerts[0].msg, 't:agent.contentFilterError');
});

test('Agent popup keeps pending operations while closing and ignores superseded checks', () => {
  const { windowObj } = loadAppAgent();
  const machine = windowObj.agentStateMachine;
  const states = windowObj.appAgent.AgentPopupState;
  const master = { checked: false, disabled: false, title: '' };
  windowObj.document.getElementById = (id) => id === 'pngtuber-agent-master' ? master : null;
  assert.equal(machine.getState(), states.IDLE);
  machine.openPopup();
  assert.equal(machine.getState(), states.CHECKING);
  assert.equal(master.disabled, true);
  const earlier = machine.nextCheckSeq();
  machine.nextCheckSeq();
  assert.equal(machine.isCheckSeqExpired(earlier), true);
  const operation = machine.startOperation();
  machine.closePopup();
  assert.equal(machine.getState(), states.PROCESSING);
  assert.equal(machine.isSeqExpired(operation), false);
  machine.endOperation(true);
  assert.equal(master.disabled, false);
  machine.updateCache(true, { agent_enabled: true });
  assert.equal(machine.isAgentActive(), true);
  machine.closePopup();
  assert.equal(machine.getState(), states.IDLE);
  assert.equal(master.disabled, true);
});

test('Task HUD honors user changes before optimistic master and cached flags', () => {
  const { windowObj } = loadAppAgent();
  const calls = [];
  const hud = { id: 'mmd-agent-taskhud', checked: false };
  const master = { checked: false, disabled: true };
  windowObj.document.getElementById = (id) => {
    if (id === hud.id) return hud;
    return id === 'mmd-agent-master' ? master : null;
  };
  windowObj.startAgentTaskPolling = () => calls.push('show');
  windowObj.stopAgentTaskPolling = () => calls.push('hide');
  windowObj.agentStateMachine.updateCache(true, { agent_enabled: false });
  windowObj.agent_ui_v2_state = { optimistic: { agent_enabled: true } };
  windowObj.checkAndToggleTaskHUD({ target: hud });
  windowObj.checkAndToggleTaskHUD();
  assert.equal(hud.checked, false);
  hud.checked = true;
  windowObj.checkAndToggleTaskHUD({ target: hud });
  windowObj.agent_ui_v2_state.optimistic = {};
  windowObj.checkAndToggleTaskHUD();
  windowObj._agentStatusSnapshot = { flags: { agent_enabled: true } };
  windowObj.checkAndToggleTaskHUD();
  master.disabled = false;
  windowObj.checkAndToggleTaskHUD();
  assert.deepEqual(calls, ['hide', 'hide', 'show', 'hide', 'show', 'hide']);
});
