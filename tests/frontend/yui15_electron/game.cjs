'use strict';

// Exercise the production split entry points. Use only the disposable local
// session created by run.cjs. No captures, personal accounts or real tasks.
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');

function observeSends() {
  const send = WebSocket.prototype.send;
  window.__yuiGameSends = 0;
  WebSocket.prototype.send = function (packet) {
    if (typeof packet === 'string') {
      let message;
      try { message = JSON.parse(packet); } catch {}
      if (message?.action === 'stream_data') window.__yuiGameSends++;
    }
    return send.apply(this, arguments);
  };
}

function observeGame() {
  const audit = window.__yuiGame = { devices: [], spoken: [], actions: [], steps: [], practice: [] };
  const release = window.nekoCrossWindowBus?.subscribe('interpage', event => {
    if (event.senderRole === 'compact-chat' && event.payload?.action === 'yui15_practice') {
      audit.practice.push([event.payload.kind, event.payload.result?.ok ?? null]);
    }
  });
  for (const name of ['getUserMedia', 'getDisplayMedia', 'enumerateDevices']) {
    if (!navigator.mediaDevices) continue;
    Object.defineProperty(navigator.mediaDevices, name, { configurable: true, value: async () => {
      audit.devices.push(name);
      throw new Error('Device request during tutorial');
    } });
  }
  const play = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function (...args) {
    const match = /\/yui15\/[^/]+\/1-([36]\d\d)\.mp3/.exec(this.src);
    if (match) this.addEventListener('playing', () => audit.spoken.push(Number(match[1])), { once: true });
    return play.apply(this, args);
  };
  const guide = document.querySelector('#yui15-guide');
  const steps = new MutationObserver(() => {
    const key = guide.dataset.step;
    if (key && key !== audit.steps.at(-1)) audit.steps.push(key);
  });
  steps.observe(guide, { attributes: true, attributeFilter: ['data-step'] });
  window.addEventListener('click', e => {
    if (e.target.closest('.nk-quick__power [role=switch]')) audit.actions.push('power');
    if (e.target.closest('#agent-task-hud .nkh-stop')) audit.actions.push('stop-live');
    if (e.target.closest('.neko-mic-popup-surface button')) audit.actions.push('audio');
  }, true);
  window.addEventListener('neko:tutorial-completed', e => {
    if (e.detail?.yui15) { audit.done = e.detail.day; release?.(); }
  });
}

function describeHit(selector) {
  const target = document.querySelector(selector);
  if (!target || target.closest('[hidden],[inert],[aria-disabled="true"]') || target.matches(':disabled')) return null;
  const r = target.getBoundingClientRect(), style = getComputedStyle(target);
  const x = Math.round(r.left + r.width / 2), y = Math.round(r.top + r.height / 2);
  if (style.visibility === 'hidden' || Number(style.opacity) < .1 || r.width < 1 || r.height < 1 ||
      x < 0 || x >= innerWidth || y < 0 || y >= innerHeight || !target.contains(document.elementFromPoint(x, y))) return null;
  return { x, y, width: Math.round(r.width), height: Math.round(r.height), viewport: [innerWidth,innerHeight] };
}

function snapshot() {
  return ['proactiveChatEnabled','proactiveChatInterval','proactiveVisionEnabled'].map(k => window.NekoSettingsStore.get(k));
}

module.exports = async function game({ pet, chat, out, evaluate, wait, click, delay, day, manual }) {
  day = Number(day);
  assert([3, 6].includes(day));
  const mark = '#yui15-guide[data-day="' + day + '"]';
  const action = id => mark + ' [data-yui15-action="' + id + '"]';
  const report = { day, positions: {} };
  const save = () => fs.writeFileSync(path.join(out,'game.json'), JSON.stringify(report, null, 2) + '\n');
  assert.notEqual(pet.id, chat.id);
  const step = async name => {
    report.pending = name;
    save();
    await wait(pet, 'day ' + day + ' step ' + name, key =>
      document.querySelector('#yui15-guide')?.dataset.step === key, name);
  };
  async function press(win, label, selector) {
    report.pending = label;
    save();
    await wait(win, label + ' clickable', describeHit, selector);
    await delay(180);
    const geometry = await evaluate(win, describeHit, selector);
    assert(geometry, label + ' target covered');
    const owner = win.getContentBounds();
    const other = win === pet ? chat : pet;
    const otherBounds = other.getContentBounds();
    const x = owner.x + geometry.x * owner.width / geometry.viewport[0];
    const y = owner.y + geometry.y * owner.height / geometry.viewport[1];
    const overlap = other.isVisible() ? x >= otherBounds.x && y >= otherBounds.y &&
      x < otherBounds.x + otherBounds.width && y < otherBounds.y + otherBounds.height : null;
    report.positions[label] = { owner:win===pet?'pet':'compact', ...geometry, overlap };
    save();
    await click(win, selector);
  }
  const act = async (name, selector) => {
    await step(name);
    await press(pet, name, selector);
  };
  const waitVisible = (win,selector) => wait(win,selector,s => {
    const el = document.querySelector(s);
    return el?.getClientRects().length > 0 && el.checkVisibility({checkVisibilityCSS:true});
  },selector);
  if (manual) {
    await wait(pet,'manual ready',()=>!!window.NekoYui15Schedule && !!window.live2dManager?.currentModel);
    await evaluate(pet,n=>{ void window.NekoYui15Schedule.replay(n); },day);
  }
  await waitVisible(pet, action('start'));
  await Promise.all([evaluate(pet, observeSends), evaluate(chat, observeSends)]);
  await evaluate(pet, observeGame);
  const inspect = () => ({
    pet: window.__NEKO_IS_ELECTRON_PET__ === true, compact: document.body.dataset.chatHostKind === 'compact',
    ipc: window.nekoCrossWindowBus?.getTransportMode?.(), path: location.pathname
  });
  report.roles = await Promise.all([evaluate(pet,inspect),evaluate(chat,inspect)]);
  save();
  assert.ok(report.roles[0].pet && report.roles[1].compact && report.roles.every(r=>r.ipc==='electron-ipc'));
  const settings = await evaluate(pet,snapshot);
  await press(pet, 'intro', action('start'));
  const star = '#live2d-btn-settings';
  if (day === 3) {
    const arrow = '.live2d-trigger-btn:has(.live2d-trigger-icon-mic)';
    await act('mic', arrow);
    const audio = '#live2d-popup-mic [data-neko-mic-main-action]';
    await waitVisible(pet,audio);
    const rows = await evaluate(pet, s => Array.from(document.querySelectorAll(s), el => [
      el.dataset.nekoMicMainAction, el.disabled]), audio);
    assert.deepEqual(rows, [['screen',true],['device',true],['speaker-device',true]]);
    await act('closeMic',arrow);
    await act('star',star);
    await waitVisible(pet,'.nk-quick [id$="-toggle-proactive-chat"]');
    await act('settings','.nk-quick [id$="-menu-all-settings"]');
    // Electron ordinarily opens /settings_window. During a tutorial the
    // active menu explicitly stays in the pet renderer.
    const panel = '#neko-settings-window ';
    await waitVisible(pet,panel+'[data-nk-nav="chat"][aria-current="page"]');
    await step('few');
    await waitVisible(pet,panel+'[role="radio"]:has([data-i18n="avatarMenu.settings.chat.freqLow"])');
    await step('topics');
    await waitVisible(pet,panel+'.nk-topics');
    await act('back',panel+'.nk-titlebar .nk-winbtn--close');
    await step('choice');
    const choice = '.compact-chat-choice-anchor .composer-galgame-option';
    await wait(chat,'compact choices', s => document.body.dataset.chatHostKind === 'compact' &&
      document.querySelector('#react-chat-window-root[data-yui15-practice] [data-yui15-step]') &&
      document.querySelectorAll(s).length === 2,choice);
    assert.equal(await evaluate(pet, () => !!document.querySelector('#react-chat-window-root[data-yui15-practice]')),false);
    await evaluate(chat, selector => {
      const events = window.__gameInput = [];
      for (const type of ['pointerdown','mousedown','pointerup','mouseup','click']) {
        window.addEventListener(type,event=>{
          events.push([type, event.isTrusted, !!event.target.closest(selector), event.defaultPrevented]);
        },true);
      }
    },choice);
    // Let the choices settle before moving the pointer. The same animation
    // guard protects ordinary replies from a click meant for a previous row.
    await delay(1000);
    await press(chat,'cheer',choice);
    await wait(chat,'release compact practice',()=>!document.querySelector('[data-yui15-practice]'));
    report.inputs = await evaluate(chat, s=>({
      events:window.__gameInput,
      choices:document.querySelectorAll(s).length,
      practice:!!document.querySelector('[data-yui15-practice]')
    }),choice);
    assert(report.inputs.events.some(([type,trusted,hit,prevented])=>type==='click' && trusted && hit && !prevented));
    assert.equal(report.inputs.practice,false);
  } else {
    await act('star',star);
    await act('power','.nk-quick .nk-quick__power-go');
    await act('fold',star);
    await act('plugins',action('next'));
    const practice = '.yui15-d06-practice ';
    await act('sill',practice+'.nkm-star');
    await waitVisible(pet,practice+'.nkm[data-state=open] .nkh-row');
    assert.equal(await evaluate(pet,s=>document.querySelectorAll(s).length,practice+'.nkh-row'),1);
    await act('stop',practice+'.nkh-stop');
    await step('choice');
    assert.equal(await evaluate(pet,s=>!!document.querySelector(s),practice.trim()),false);
    await press(pet,'water',mark+' [data-yui15-choice="report"]');
  }
  await press(pet,'finish',action('finish'));
  await wait(pet,'completed',n=>window.__yuiGame.done===n,day);
  assert.deepEqual(await evaluate(pet,snapshot),settings);
  report.audit = await evaluate(pet,()=>window.__yuiGame);
  report.sends = await Promise.all([pet,chat].map(win=>evaluate(win,()=>window.__yuiGameSends)));
  assert.deepEqual(report.sends,[0,0]);
  assert.deepEqual(report.audit.devices,[]);
  if (day === 3) assert.ok(report.audit.practice.some(([kind,ok])=>kind==='result'&&ok===true));
  assert.deepEqual(report.audit.actions,[]);
  assert.deepEqual(report.audit.spoken,day===3 ? [309,302,303,304,305,306,307,308] : [601,602,603,604,605,606,607,613,612]);
  delete report.pending;
  report.ok = true;
  save();
  return report;
};
