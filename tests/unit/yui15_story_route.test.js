'use strict';

// The actual story runner and free-text state store run in a fresh page.
// Simulate browser time, the receiving chat host and local HTTP replies only.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const base = path.resolve(__dirname, '../../static/tutorial');
const scripts = ['free-text-runtime.js', 'new-user-icebreaker.js'].map(name => {
  const filename = path.join(base, 'icebreaker', name);
  return new vm.Script(fs.readFileSync(filename, 'utf8'), {filename});
});
const oldKey = 'neko.new_user_icebreaker.v1';
const oldData = JSON.stringify({version: 1, days: {3: {started: true, completed: false, nodeId: '1A'}}});
const pump = () => new Promise(resolve => setImmediate(resolve));
const step = 'tutorial-chat/step';
const interpret = 'free-text/interpret';
const start = 'route/start', end = 'route/end';
const variants = {1: ['ear', 'cushion', 'other'], 7: ['photo', 'declined'], 13: ['both', 'one'], 15: ['A', 'B']};

function fixture({desktop = false, intercept} = {}) {
  let now = 1800000000000, seq = 0;
  const alarms = new Map(), store = new Map([[oldKey, oldData]]), writes = [];
  const calls = [], prompts = [], messages = [], clears = [], endings = [], voices = [], poses = [], bridge = [];
  const page = new EventTarget();
  const emit = (name, detail) => page.dispatchEvent(new CustomEvent(name, {detail}));
  const take = () => page.newUserIcebreaker.getActiveSession();
  const text = () => messages.map(m => m.blocks[0].text);
  const routes = () => calls.map(c => c.route);
  const finished = (speechId, extra = {}) => {
    page.NekoSpeechPlaybackState = {speechId, updatedAt: now, ended: true, active: false, ...extra};
    emit('neko-speech-playback-state', page.NekoSpeechPlaybackState);
  };
  async function advance(ms) {
    await pump();
    const target = now + ms;
    for (;;) {
      const timer = [...alarms].filter(([, t]) => t.due <= target).sort((a, b) => a[1].due - b[1].due)[0];
      if (!timer) break;
      alarms.delete(timer[0]);
      now = timer[1].due;
      timer[1].fn();
      await pump();
    }
    now = target;
  }
  Object.assign(page, {
    document: {visibilityState: 'visible', querySelector: () => null, getElementById: () => null,
      addEventListener() {}, removeEventListener() {}},
    location: {pathname: '/'}, lanlan_config: {lanlan_name: 'Test-Neko'}, i18n: {language: 'zh-CN'},
    localStorage: {
      getItem: key => store.get(key) ?? null,
      setItem(key, value) { writes.push(key); store.set(key, value); },
      removeItem(key) { writes.push(key); store.delete(key); },
    },
    nekoLocalMutationSecurity: {getMutationHeaders: async () => ({'X-CSRF-Token': 'fixture'})},
    reactChatWindowHost: {
      isMounted: () => true,
      appendMessage: async msg => { messages.push(msg); return true; },
      setIcebreakerChoicePrompt: prompt => prompts.push(prompt),
      clearIcebreakerChoicePrompt: (sid, options) => clears.push({sid, ...options}),
    },
    __NEKO_MULTI_WINDOW__: desktop,
    nekoElectronIcebreakerBridge: {send: message => bridge.push(message)},
    NekoFaceBridge: {playStoryReaction: (pose, valid, id) => poses.push({pose, valid, id})},
    setTimeout(fn, ms) {
      const id = ++seq;
      if (!ms) queueMicrotask(fn);
      else alarms.set(id, {fn, due: now + ms});
      return id;
    },
    clearTimeout(id) { alarms.delete(id); },
  });
  const context = vm.createContext({
    window: page, document: page.document, CustomEvent, AbortController,
    Date: class extends Date { static now() { return now; } },
    setTimeout: page.setTimeout, clearTimeout: page.clearTimeout,
    async fetch(url, options) {
      const route = url.replace('/api/icebreaker/', '');
      const body = JSON.parse(options.body);
      const request = {route, body, options, speechId: 'audio-' + calls.length};
      calls.push(request);
      const reply = await intercept?.(request) ?? {
        [start]: {ok: true, state: {icebreaker_active: true, session_id: body.session_id, lanlan_name: body.lanlan_name}},
        [end]: {ok: true, state: {icebreaker_active: false}},
        [step]: {ok: true, path: body.path, lanlan_name: body.lanlan_name, character_uid: body.character_uid},
        speak: {ok: true, speech_id: request.speechId, audio_sent: true, audio_queued: true},
      }[route];
      return {ok: !!reply, status: reply ? 200 : 404, json: async () => reply};
    },
  });
  for (const script of scripts) script.runInContext(context);

  function config(day = 14, branch = 'default', silent = true, lang = 'zh-CN') {
    const file = String(day).padStart(2, '0') + '.json';
    const open = require(path.join(base, 'yui15/after', file))[lang];
    const rows = require(path.join(base, 'icebreaker/episodes', file))[lang][branch];
    const controller = new AbortController();
    const fields = {
      lanlan_name: 'Test-Neko', character_uid: 'fixture-uid', tid: 'fixture-tab', pid: 'fixture-page',
      day, branch, session_id: 'icebreaker-yui15-' + day + '-' + branch + '-' + (++seq).toString(16).padStart(32, '0'),
    };
    page.i18n.language = lang;
    return {
      fields, controller, signal: controller.signal, mode: day <= 6 ? 'open' : day <= 9 ? 'one' : 'fold',
      rows: {root: {...(branch === 'default' ? open : open[branch]), pose: 'listen'}, ...rows},
      silent, alreadySaid: day === 13 || day === 15 || branch === 'other',
      current: () => !controller.signal.aborted, mounted: async () => true, ready() {},
      voicing: value => voices.push(value), end: reason => endings.push(reason),
    };
  }
  function answer(typed, value, extra) {
    const session = take();
    const prompt = desktop ? bridge.filter(m => m.prompt).at(-1)?.prompt : prompts.at(-1);
    const payload = typed ? {text: value, requestId: 'draft-' + ++seq} : {choice: value};
    emit('neko:icebreaker-' + (typed ? 'free-text-submitted' : 'choice-selected'),
      {sessionId: session?.sessionId, storyNode: prompt?.story.node, storyTurn: prompt?.story.turn, ...payload, ...extra});
    return pump();
  }
  function verify(fields, from = 0) {
    assert.equal(store.get(oldKey), oldData);
    assert.ok(!writes.includes(oldKey));
    // Include transient set/remove pairs: checking the final store alone
    // would miss a one-tick copy of the prompt or an interpreter reply.
    assert.equal(writes.length, 0, 'story wrote to ' + writes[0]);
    for (const {route, options, body} of calls.slice(from)) {
      assert.ok([start, end, step, 'speak', interpret].includes(route), route);
      assert.equal(options.method, 'POST');
      assert.equal(options.credentials, 'same-origin');
      assert.equal(options.headers['X-CSRF-Token'], 'fixture');
      for (const key of Object.keys(fields)) assert.equal(body[key], fields[key], route + '.' + key);
      if (route === step) assert.deepEqual(body, {...fields, path: body.path});
    }
  }
  return {page, config, run: c => page.newUserIcebreaker.startStory(c), choice: (v, d) => answer(false, v, d),
    type: (v, d) => answer(true, v, d), calls, routes, take, prompts, messages, text, clears, endings, voices,
    poses, finished, advance, verify, bridge};
}

for (const lang of ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'pt', 'es']) {
  test(lang + ' follows every shipped story to all eight endings, silently and without writing old progress', async () => {
    const f = fixture();
    for (let day = 1; day <= 15; day++) {
      for (const variant of variants[day] || ['default']) {
        for (const leaf of ['AAA','AAB','ABA','ABB','BAA','BAB','BBA','BBB']) {
          const c = f.config(day, variant, true, lang), {fields, rows} = c;
          const from = f.calls.length, first = f.messages.length;
          const expected = c.alreadySaid ? [] : [rows.root.line];
          assert.equal(await f.run(c), true);
          let path = '';
          for (const choice of leaf) {
            const row = rows[path || 'root'], prompt = f.prompts.at(-1);
            assert.equal(prompt.story.node, path || 'root');
            assert.equal(prompt.story.mode, path ? 'open' : c.mode);
            assert.equal(prompt.sessionId, fields.session_id);
            assert.deepEqual(Array.from(prompt.options, opt => opt.label), row.replies);
            expected.push(row.replies['AB'.indexOf(choice)]);
            path += choice;
            await f.choice(choice);
            expected.push(rows[path].line);
          }
          assert.equal(f.prompts.at(-1).story.node, leaf.slice(0, 2));
          assert.equal(f.prompts.at(-1).story.line, rows[leaf].line);
          assert.equal(f.prompts.at(-1).story.ending, true);
          assert.equal(f.prompts.at(-1).seatStage, 'waiting');
          assert.equal(f.prompts.at(-1).options.length, 0);
          await f.advance(3700);
          assert.deepEqual(f.text().slice(first), expected, day + '-' + variant + '-' + leaf);
          assert.deepEqual(f.routes().slice(from), [start, step, step, step, end]);
          assert.deepEqual(f.calls.slice(from + 1, from + 4).map(x => x.body.path), [leaf[0], leaf.slice(0, 2), leaf]);
          assert.equal(f.endings.at(-1), 'icebreaker_handoff');
          assert.equal(f.clears.at(-1).sid, fields.session_id);
          assert.equal(f.take(), null);
          f.verify(fields, from);
        }
      }
    }
    assert.ok(!f.voices.includes(true));
    assert.ok(f.messages.every(m => m.icebreaker?.seatLocal === true));
  });
}

for (const desktop of [false, true]) {
  const surface = desktop ? 'PC' : 'Web';
  for (const [action, reason] of [
    ['AAA', 'icebreaker_handoff'],
    ['release', 'icebreaker_free_text_release'],
    ['dismiss', 'icebreaker_story_dismissed'],
    ['timeout', 'icebreaker_story_dismissed'],
    ['abort', 'icebreaker_story_dismissed'],
  ]) {
    test(surface + ' retains the composer guard during route/end: ' + action, async () => {
      let acknowledge;
      const f = fixture({desktop, intercept({route}) {
        if (route === end) return new Promise(resolve => { acknowledge = resolve; });
        if (route === interpret) return {ok:true, action:'release', topic_state:'hard_exit', reply:'行，聊晚饭吧。'};
      }});
      const c = f.config();
      const clears = () => f.bridge.filter(m => m.action === 'icebreaker_clear_choice_prompt');
      assert.equal(await f.run(c), true);
      if (action === 'AAA') {
        for (const edge of action) await f.choice(edge);
        await f.advance(3700);
      } else if (action === 'release') {
        await f.choice('A');
        await f.type('换个话题，晚饭吃什么？');
        await f.advance(3700);
      } else {
        await f.choice('dismiss');
      }
      const requests = () => f.calls.filter(r => r.route === end);
      assert.equal(requests().length, 1);
      assert.equal(requests()[0].body.reason, reason);
      assert.equal(f.take(), null, 'the finished episode cannot receive more answers');
      assert.equal(clears().length, 0, 'the desktop composer must wait for route/end');
      assert.deepEqual(f.clears, []);
      assert.deepEqual(f.endings, []);

      if (action === 'timeout') {
        await f.advance(2499);
        assert.deepEqual(f.endings, []);
        assert.equal(clears().length, 0);
        assert.deepEqual(f.clears, []);
        await f.advance(1);
      } else if (action === 'abort') {
        c.controller.abort();
        await pump(); // no clock advance: closing the page must not wait
      } else {
        acknowledge({ok:true, state:{icebreaker_active:false}});
        await pump();
      }
      assert.equal(clears().length, 1);
      assert.equal(clears()[0].sessionId, c.fields.session_id);
      assert.equal(f.clears.length, desktop ? 0 : 1);
      if (!desktop) assert.equal(f.clears[0].sid, c.fields.session_id);
      assert.equal(f.endings.length, 1);
      if (action !== 'abort' && action !== 'timeout') assert.equal(f.endings[0], reason);

      // A late response cannot clear a successor or finish the old owner twice.
      const next = f.config();
      assert.equal(await f.run(next), true);
      acknowledge({ok:true, state:{icebreaker_active:false}});
      await f.advance(3000);
      assert.equal(f.take().sessionId, next.fields.session_id);
      assert.equal(requests().length, 1);
      assert.equal(f.endings.length, 1);
      assert.equal(clears().length, 1);
      assert.equal(f.clears.length, desktop ? 0 : 1);
      next.controller.abort();
    });
  }

  test(surface + ' a clarification at the same node rejects stale clicks, dismissal and typed answers', async () => {
    const f = fixture({desktop, intercept: ({route}) => route === interpret
      ? {ok:true, action:'respond_and_keep_options', reply:'听起来像小鱼尾巴。', topic_state:'soft_derail'}
      : undefined});
    const c = f.config();
    const question = () => desktop ? f.bridge.filter(m => m.prompt).at(-1).prompt : f.prompts.at(-1);
    await f.run(c);
    const before = question().story;
    await f.type('刚刚是什么声音？');
    const after = question().story;
    assert.equal(before.node, after.node);
    assert.notEqual(before.line, after.line);
    assert.ok(Number.isInteger(before.turn) && after.turn > before.turn);
    const stale = {storyTurn:before.turn};
    await f.choice('A', stale);
    await f.choice('dismiss', stale);
    await f.type('还在吗？', stale);
    assert.deepEqual(f.routes(), [start, interpret]);
    assert.equal(f.take().nodeId, 'root');
    assert.deepEqual(f.endings, []);
    await f.choice('B');
    assert.equal(f.take().nodeId, 'B');
    assert.deepEqual(f.routes(), [start, interpret, step]);
    c.controller.abort();
  });
}

test('typed conversation can detour, keep the choices and choose a matching edge in the user’s own words', async () => {
  const decisions = [
    {action: 'respond_and_keep_options', reply: '我听着像小鱼尾巴。', topic_state: 'soft_derail'},
    {action: 'choose', choice: 'B', topic_state: 'on_topic'},
    {action: 'release', reply: '行，聊晚饭吧。', topic_state: 'hard_exit'},
  ];
  const f = fixture({intercept: ({route}) => route === interpret ? {ok: true, ...decisions.shift()} : undefined});
  const c = f.config();
  await f.run(c);
  await f.type('听起来像什么？');
  assert.equal(f.take().nodeId, 'root');
  assert.deepEqual(Array.from(f.prompts.at(-1).options, o => o.label), c.rows.root.replies);
  await f.type('我给这张纸开一扇门。');
  assert.equal(f.take().nodeId, 'B');
  await f.type('不猜了，聊晚饭吧。');
  assert.equal(f.prompts.at(-1).story.node, 'B');
  assert.equal(f.prompts.at(-1).story.line, '行，聊晚饭吧。');
  assert.equal(f.prompts.at(-1).story.ending, true);
  await f.advance(3700);
  assert.deepEqual(f.routes(), [start, interpret, interpret, step, interpret, end]);
  const [first, second, last] = f.calls.filter(r => r.route === interpret).map(r => r.body);
  assert.equal(first.path, 'root');
  assert.equal(first.assistant_line, c.rows.root.line);
  assert.equal(second.assistant_line, '我听着像小鱼尾巴。');
  assert.equal(second.free_text_derail_streak, 1);
  assert.equal(second.recent_free_text_turns[0].user_text, first.user_text);
  assert.equal(last.path, 'B');
  assert.deepEqual(last.recent_free_text_turns, []);
  assert.deepEqual(f.text(), [c.rows.root.line, first.user_text, second.assistant_line, second.user_text,
    c.rows.B.line, last.user_text, '行，聊晚饭吧。']);
  assert.equal(f.endings.at(-1), 'icebreaker_free_text_release');
  assert.equal(f.take(), null);
  f.verify(c.fields);
});

test('a private detour stays on the live desktop bridge and never goes through localStorage', async () => {
  const user = '合成测试编号 QA-475，能把它当成门牌吗？';
  const reply = '门牌上写着 QA-475，敲敲看。';
  const f = fixture({desktop: true, intercept: ({route}) => route === interpret
    ? {ok: true, action: 'respond_and_keep_options', reply, topic_state: 'on_topic'} : undefined});
  const c = f.config();
  await f.run(c);
  await f.type(user);
  assert.equal(f.calls.at(-1).body.user_text, user);
  const sent = f.bridge.filter(m => m.message).map(m => m.message.blocks[0].text);
  assert.deepEqual(sent, [c.rows.root.line, user, reply]);
  assert.equal(f.bridge.filter(m => m.prompt).at(-1).prompt.story.line, reply);
  await f.choice('dismiss');
  assert.deepEqual(f.routes(), [start, interpret, end]);
  f.verify(c.fields);
});

for (const response of [{ok: false}, {ok: true, skipped: 'stale_session'}, {ok: true, action: 'choose', choice: 'H'}]) {
  test('interpretation failure returns the draft to its original owner: ' + JSON.stringify(response), async () => {
    const f = fixture({intercept: ({route}) => route === interpret ? response : undefined});
    const c = f.config(15, 'B');
    await f.run(c);
    await f.type('说好不发出去的草稿', {requestId: 'pending-draft'});
    assert.deepEqual(f.routes(), [start, interpret, end]);
    assert.equal(f.take(), null);
    assert.deepEqual(f.text(), []);
    assert.deepEqual(f.clears, [{sid: c.fields.session_id, retryRequestId: 'pending-draft'}]);
    assert.deepEqual(f.endings, ['icebreaker_story_unavailable']);
    f.verify(c.fields);
  });
}

test('stale ownership, a repeated click, stale labels and another page cannot advance this window', async () => {
  const f = fixture();
  const c = f.config();
  f.page.appState = {voiceChatActive: true};
  assert.equal(await f.run(c), false);
  f.page.appState.voiceChatActive = false;
  assert.equal(await f.run({...c, fields: {...c.fields, lanlan_name: 'Other'}}), false);
  await f.run(c);
  assert.equal(await f.run(f.config()), false);
  await f.choice('A', {label: 'old'});
  await f.type('stale', {sessionId: 'other'});
  await f.choice('B', {storyNode: 'B'});
  assert.deepEqual(f.routes(), [start]);
  await Promise.all([f.choice('A'), f.choice('B')]);
  await f.choice('A', {storyNode: 'root'});
  assert.deepEqual(f.routes(), [start, step]);
  await f.choice('dismiss');
  assert.equal(f.take(), null);
  assert.deepEqual(f.endings, ['icebreaker_story_dismissed']);
  f.verify(c.fields);
});

for (const bad of ['skipped', 'session_id', 'lanlan_name', 'inactive']) {
  test('an unrelated or inactive start receipt never displays the opening: ' + bad, async () => {
    const f = fixture({intercept({route, body}) {
      if (route !== start) return;
      const state = {icebreaker_active: true, session_id: body.session_id, lanlan_name: body.lanlan_name};
      if (bad === 'inactive') state.icebreaker_active = false;
      if (bad === 'session_id' || bad === 'lanlan_name') state[bad] = 'old-owner';
      return {ok: true, state, ...(bad === 'skipped' ? {skipped: 'stale_session'} : {})};
    }});
    const c = f.config(14, 'default', false);
    assert.equal(await f.run(c), false);
    assert.equal(f.take(), null);
    assert.deepEqual(f.prompts, []);
    assert.deepEqual(f.text(), []);
    assert.ok(!f.routes().includes('speak'));
    f.verify(c.fields);
  });
}

for (const node of ['root', 'A']) {
  for (const action of ['click', 'type', 'dismiss']) {
    test(node + ' accepts one ' + action + ' between rendering the prompt and the mount receipt', async () => {
      const f = fixture({intercept: ({route}) => route === interpret ?
        {ok: true, action: 'choose', choice: 'B'} : undefined});
      const c = f.config();
      let resume;
      c.mounted = path => path === node ? new Promise(resolve => { resume = resolve; }) : true;
      const opening = f.run(c);
      await pump();
      if (node !== 'root') await f.choice('A');
      assert.equal(f.prompts.at(-1).story.node, node);
      const before = f.calls.length;
      if (action === 'type') await f.type('先开扇门吧', {requestId: 'fast-draft'});
      else await f.choice(action === 'dismiss' ? 'dismiss' : 'B');
      if (action === 'dismiss') {
        assert.equal(f.take(), null);
      } else {
        await f.choice('A'); // The first input owns this prompt.
        assert.equal(f.calls.length, before);
      }
      resume(true);
      await opening;
      await pump();
      if (action === 'dismiss') {
        assert.deepEqual(f.endings, ['icebreaker_story_dismissed']);
        assert.deepEqual(f.routes().slice(before), [end]);
      } else {
        assert.equal(f.take().nodeId, node === 'root' ? 'B' : 'AB');
        assert.deepEqual(f.routes().slice(before), action === 'type' ? [interpret, step] : [step]);
        if (action === 'type') assert.equal(f.text().filter(line => line === '先开扇门吧').length, 1);
        c.controller.abort();
        await pump();
      }
      f.verify(c.fields);
    });
  }
}

for (const desktop of [false, true]) {
  test('a failed mount returns fast input to its original ' + (desktop ? 'desktop' : 'web') + ' draft only', async () => {
    const f = fixture({desktop});
    let settle;
    const c = f.config(15, 'A', false);
    c.mounted = () => new Promise(resolve => { settle = resolve; });
    const opening = f.run(c);
    await pump();
    await f.type('门在这边。', {requestId: 'first-draft'});
    await f.type('不要覆盖前一条。', {requestId: 'second-draft'});
    settle(false);
    assert.equal(await opening, false);
    await pump();
    assert.deepEqual(f.routes(), [start, end]);
    assert.equal(f.take(), null);
    assert.equal(f.messages.length, 0);
    const receipts = f.bridge.filter(m => m.action === 'icebreaker_clear_choice_prompt');
    assert.equal(receipts.length, 1);
    assert.equal(receipts[0].sessionId, c.fields.session_id);
    assert.equal(receipts[0].retryRequestId, 'first-draft');
    if (!desktop) assert.deepEqual(f.clears, [{sid: c.fields.session_id, retryRequestId: 'first-draft'}]);
    assert.equal(await f.run(f.config()), true);
    assert.equal(f.take().nodeId, 'root');
    assert.ok(!f.routes().includes(interpret));
    await f.choice('dismiss');
  });
}

for (const wrong of ['character_uid', 'lanlan_name', 'path']) {
  test('a step receipt with the wrong ' + wrong + ' cannot publish the next exchange', async () => {
    const f = fixture({intercept: ({route, body}) => route === step ?
      {...body, ok: true, [wrong]: 'other'} : undefined});
    const c = f.config();
    await f.run(c);
    await f.choice('A');
    assert.deepEqual(f.routes(), [start, step, end]);
    assert.deepEqual(f.text(), [c.rows.root.line]);
    assert.equal(f.take(), null);
    f.verify(c.fields);
  });
}

for (const waiting of [start, step, interpret]) {
  test('a late ' + waiting + ' receipt releases only its own interrupted session', async () => {
    let resume;
    const gate = new Promise(resolve => { resume = resolve; });
    let pending = true;
    const f = fixture({intercept: async ({route}) => {
      if (route !== waiting || !pending) return;
      pending = false;
      await gate;
      if (route === interpret) return {ok: true, action: 'choose', choice: 'B'};
    }});
    const old = f.config(), next = f.config(15, 'A');
    const opening = f.run(old);
    await pump();
    if (waiting === step) await f.choice('A');
    if (waiting === interpret) await f.type('开扇小门吧。');
    old.controller.abort();
    await pump();
    assert.equal(await f.run(next), true);
    resume();
    await opening;
    await pump();
    assert.equal(f.take().sessionId, next.fields.session_id);
    assert.equal(f.take().nodeId, 'root');
    const ends = f.calls.filter(c => c.route === end);
    assert.deepEqual(ends.map(c => c.body.session_id), [old.fields.session_id]);
    assert.deepEqual(f.text(), waiting === start ? [] : [old.rows.root.line]);
    assert.equal(f.prompts.at(-1).sessionId, next.fields.session_id);
    await f.advance(45001);
    assert.equal(f.take(), null);
    assert.equal(f.endings.at(-1), 'icebreaker_story_idle');
  });
}

test('ongoing edits cannot keep the story open past its server deadline', async () => {
  for (const desktop of [false, true]) {
    const f = fixture({desktop, intercept: ({route,body}) => route === start ? {
      ok:true, remaining_ms:90000,
      state:{icebreaker_active:true,session_id:body.session_id,lanlan_name:body.lanlan_name},
    } : undefined});
    const c = f.config();
    assert.ok(await f.run(c));
    for (let n=0; n<2; n++) {
      await f.advance(40000);
      f.page.dispatchEvent(new CustomEvent('neko:yui15-story-activity', {
        detail:{sessionId:c.fields.session_id,storyNode:'root',storyTurn:1},
      }));
    }
    await f.advance(9999);
    assert.equal(f.take()?.nodeId, 'root');
    await f.advance(1);
    assert.equal(f.take(), null);
    assert.deepEqual(f.endings, ['icebreaker_story_expired']);
    assert.equal(f.clears.length, desktop ? 0 : 1);
    if (desktop) assert.equal(f.bridge.at(-1).action, 'icebreaker_clear_choice_prompt');
    await f.choice('A');
    assert.deepEqual(f.routes(), [start, end]);
    f.verify(c.fields);
  }
});

test('a story start received after expiry never mounts its prompt', async () => {
  let acknowledge;
  const f = fixture({intercept: ({route,body}) => {
    if (route === start) return new Promise(resolve => {
      acknowledge = () => resolve({ok:true, remaining_ms:80,
        state:{icebreaker_active:true, session_id:body.session_id, lanlan_name:body.lanlan_name}});
    });
  }});
  const opening = f.run(f.config());
  await f.advance(100);
  acknowledge();
  assert.equal(await opening, false);
  await pump();
  assert.equal(f.take(), null);
  assert.deepEqual(f.prompts, []);
  assert.deepEqual(f.routes(), [start, end]);
});

test('a paused edit expires the options but marks this turn for a late ordinary reply', async () => {
  const f = fixture(), c = f.config();
  let closed;
  c.end = (reason, edited) => { closed = {reason, edited}; };
  await f.run(c);
  await f.advance(35000);
  f.page.dispatchEvent(new CustomEvent('neko:yui15-story-activity', {
    detail: {sessionId:c.fields.session_id, storyNode:'root', storyTurn:1},
  }));
  await f.advance(44999);
  assert.equal(f.take()?.nodeId, 'root');
  await f.advance(2);
  assert.deepEqual(closed, {reason:'icebreaker_story_idle', edited:true});
  assert.deepEqual(f.routes(), [start, end]);
});

test('only edits for the mounted story turn renew idle time, without submitting a draft', async () => {
  for (const desktop of [false, true]) {
    const f = fixture({desktop, intercept: ({route}) => route === interpret
      ? {ok:true, action:'choose', choice:'A'} : undefined});
    const c = f.config();
    c.end = (reason, edited) => f.endings.push([reason, edited]);
    await f.run(c);
    const edit = detail => f.page.dispatchEvent(new CustomEvent('neko:yui15-story-activity', {detail}));
    const first = {sessionId:c.fields.session_id, storyNode:'root', storyTurn:1};
    await f.advance(40000);
    edit(first);
    await f.advance(40000);
    assert.equal(f.take()?.sessionId, first.sessionId);
    assert.deepEqual(f.routes(), [start]);
    await f.type('我刚想好了。');
    assert.equal(f.take()?.nodeId, 'A');
    assert.deepEqual(f.routes(), [start, interpret, step]);
    await f.advance(44000);
    edit(first);
    edit({...first, storyNode:'A'});
    edit({...first, storyTurn:2});
    edit({sessionId:'another', storyNode:'A', storyTurn:2});
    await f.advance(1001);
    assert.equal(f.take(), null);
    assert.deepEqual(f.endings, [['icebreaker_story_idle', false]]);
    f.verify(c.fields);
  }
});

test('a desktop story goes to the independent chat bridge, with no local twin or stored classic turn', async () => {
  const f = fixture({desktop: true});
  const c = f.config(13, 'one');
  await f.run(c);
  await f.choice('B');
  await f.choice('dismiss');
  assert.deepEqual(f.text(), []);
  assert.deepEqual(f.bridge.filter(b => b.message).map(b => b.message.blocks[0].text),
    [c.rows.root.replies[1], c.rows.B.line]);
  assert.ok(f.bridge.filter(b => b.message).every(b => b.message.icebreaker.storySessionId === c.fields.session_id));
  assert.equal(f.bridge.at(-1).sessionId, c.fields.session_id);
  f.verify(c.fields);
});

test('mute and zero volume prevent synthesis on each turn without blocking the actor or the choices', async () => {
  for (const mute of [
    p => { p.appState = {speakerMuted:true}; },
    p => { p.appVolume = {voice: {isMuted: () => true}}; },
    p => { p.appVolume = {voice: {get: () => 0}}; },
    p => { p.NekoSettingsStore = {get: key => key === 'disableTts'}; },
  ]) {
    const f = fixture();
    const c = f.config(2, 'default', false);
    assert.equal(await f.run(c), true);
    await pump();
    mute(f.page);
    await f.choice('B');
    assert.equal(f.poses.length, 2);
    assert.deepEqual(f.routes(), [start, 'speak', step]);
    assert.equal(f.prompts.at(-1).story.node, 'B');
    await f.choice('dismiss');
    assert.equal(f.take(), null);
  }
});

test('only a verified live speech id can bind a mirror without a chat turn', async () => {
  for (const mode of ['fast', 'silent', 'stale', 'network']) {
    const bound = [];
    const f = fixture({intercept: req => {
      if (req.route !== 'speak') return;
      assert.equal(bound[0].id, req.body.request_id);
      assert.equal(bound[0].signal, req.options.signal);
      if (mode === 'silent') return {ok:true, audio_sent:false, speech_id:'unused'};
      if (mode === 'stale') return {ok:true, skipped:'stale_session'};
      if (mode === 'network') throw new DOMException('cancelled','AbortError');
    }});
    f.page.appAudioPlayback = {
      expectIcebreakerSpeech(signal, id) {
        bound.push({signal,id});
        return sid => {
          bound.push(sid);
          if (sid) f.finished(sid);
        };
      }
    };
    await f.run(f.config(2, 'default', false));
    await pump();
    assert.equal(bound.length,2);
    assert.equal(bound[1], mode === 'fast' ? f.calls[1].speechId : null);
    assert.equal(f.voices.at(-1),false);
    await f.choice('dismiss');
    assert.equal(bound[0].signal.aborted,true);
  }
});

test('speech matches the current scene, waits for actual playback and keeps a late terminal line on screen', async () => {
  const f = fixture();
  const c = f.config(14, 'default', false);
  await f.run(c);
  await pump();
  assert.deepEqual(f.routes(), [start, 'speak']);
  const root = f.calls[1];
  assert.equal(root.body.path, 'root');
  assert.equal(root.body.line, c.rows.root.line);
  assert.equal(root.body.request_id, f.poses[0].id);
  assert.equal(root.body.mirror_text, false);
  assert.equal(root.body.interrupt_audio, true);
  assert.equal(root.body.emit_turn_end, true);
  assert.match(root.body.request_id, /^icebreaker-tts-\d{13}-[a-z0-9]{6}$/);
  f.finished('another');
  f.finished(root.speechId, {active: true});
  f.finished(root.speechId, {ended: false});
  f.finished(root.speechId, {updatedAt: 1});
  await pump();
  assert.equal(f.voices.at(-1), true);
  f.finished(root.speechId);
  await pump();
  assert.equal(f.voices.at(-1), false);
  await f.choice('A');
  const previous = f.calls.at(-1);
  await f.choice('B');
  assert.equal(previous.options.signal.aborted, true);
  assert.equal(f.poses[1].valid(), false);
  f.finished(previous.speechId);
  await pump();
  assert.equal(f.voices.at(-1), true);
  await f.choice('A');
  const last = f.calls.at(-1);
  assert.equal(last.body.path, 'ABA');
  assert.equal(last.body.line, c.rows.ABA.line);
  await f.advance(3800);
  assert.deepEqual(f.endings, []);
  f.finished(last.speechId);
  await pump();
  assert.deepEqual(f.endings, ['icebreaker_handoff']);
  assert.deepEqual(f.routes(), [start, 'speak', step, 'speak', step, 'speak', step, 'speak', end]);
  f.verify(c.fields);
});

test('late audio from a cancelled scene cannot release the next voice', async () => {
  let resume;
  const gate = new Promise(resolve => { resume = resolve; });
  let first = true;
  const f = fixture({intercept: async ({route}) => {
    if (route !== 'speak' || !first) return;
    first = false;
    await gate;
  }});
  const old = f.config(14, 'default', false);
  await f.run(old);
  await pump();
  const sent = f.calls.at(-1);
  old.controller.abort();
  await pump();
  const next = f.config(7, 'declined', false);
  await f.run(next);
  await pump();
  const current = f.calls.at(-1);
  assert.equal(sent.options.signal.aborted, true);
  resume();
  f.finished(sent.speechId);
  await pump();
  assert.equal(f.voices.at(-1), true);
  assert.equal(f.take().sessionId, next.fields.session_id);
  f.finished(current.speechId);
  await pump();
  assert.equal(f.voices.at(-1), false);
  next.controller.abort();
  await pump();
});

for (const scenario of ['cancel', 'early', 'silent', 'timeout']) {
  test('playback ' + scenario + ' keeps the current question answerable', async () => {
    const f = fixture({intercept: r => {
      if (r.route !== 'speak') return;
      if (scenario === 'silent') return {ok: true, audio_sent: false};
      if (scenario === 'early') f.finished(r.speechId);
    }});
    const c = f.config(7, 'photo', false);
    await f.run(c);
    await pump();
    const call = f.calls.at(-1);
    assert.equal(call.route, 'speak');
    if (scenario === 'cancel') f.finished(call.speechId, {reason: 'speech_cancel'});
    if (scenario === 'timeout') {
      await f.advance(11999);
      assert.equal(f.voices.at(-1), true);
      await f.advance(1);
      assert.equal(call.options.signal.aborted, true);
    }
    await pump();
    assert.equal(f.voices.at(-1), false);
    assert.equal(f.take().nodeId, 'root');
    await f.choice('A');
    assert.equal(f.take().nodeId, 'A');
    c.controller.abort();
    await pump();
    assert.equal(f.take(), null);
    assert.equal(f.endings.length, 1);
    f.verify(c.fields);
  });
}

for (const phase of ['interpreting', 'committing', 'ending', 'released']) {
  test('X during ' + phase + ' releases once, late work cannot restart it', async () => {
    let resume;
    const gate = new Promise(resolve => { resume = resolve; });
    const f = fixture({intercept: async ({route}) => {
      if (route === interpret && phase === 'released') return {ok: true, action: 'release', reply: '走，吃饭。'};
      if (route === step && phase === 'committing') await gate;
      if (route === interpret) {
        await gate;
        return {ok: true, action: 'choose', choice: 'A'};
      }
    }});
    const c = f.config(14, 'default', false);
    await f.run(c);
    if (phase === 'ending') {
      await f.choice('A');
      await f.choice('B');
      const mounts = [];
      c.mounted = async node => { mounts.push(node); return true; };
      await f.choice('A');
      assert.deepEqual(mounts, []);
    } else if (phase === 'committing') {
      await f.choice('B');
    } else {
      await f.type('换个话题吧');
    }
    const last = f.calls.at(-1);
    if (phase === 'ending' || phase === 'released') {
      assert.equal(last.route, 'speak');
      assert.equal(f.prompts.at(-1).story.node, phase === 'ending' ? 'AB' : 'root');
      assert.equal(f.prompts.at(-1).story.ending, true);
      assert.equal(f.prompts.at(-1).options.length, 0);
      await f.type('不该发出');
      await f.choice('A');
      assert.equal(f.calls.at(-1), last);
    }
    const shown = f.text();
    await f.choice('dismiss');
    if (last.route === 'speak') assert.equal(last.options.signal.aborted, true);
    resume();
    await f.advance(46000);
    assert.equal(f.take(), null);
    assert.deepEqual(f.endings, ['icebreaker_story_dismissed']);
    assert.equal(f.routes().filter(route => route === end).length, 1);
    assert.deepEqual(f.text(), shown);
    f.verify(c.fields);
  });
}

for (const [day, branch] of [[13, 'both'], [13, 'one'], [15, 'A'], [15, 'B'], [1, 'other']]) {
  test('no repeated opening speech for day ' + day + ' ' + branch, async () => {
    const f = fixture();
    const c = f.config(day, branch, false);
    await f.run(c);
    await pump();
    assert.deepEqual(f.routes(), [start]);
    assert.deepEqual(f.text(), []);
    await f.choice('A');
    assert.deepEqual(f.routes(), [start, step, 'speak']);
    assert.equal(f.calls.at(-1).body.line, c.rows.A.line);
    c.controller.abort();
    await pump();
    assert.equal(f.calls.at(-2).options.signal.aborted, true);
    assert.equal(f.calls.at(-1).body.reason, 'icebreaker_story_interrupted');
    f.verify(c.fields);
  });
}
