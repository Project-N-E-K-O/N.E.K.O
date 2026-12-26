import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.node_harness import run_node_stdin


COMMON_DIALOGS_PATH = Path(__file__).resolve().parents[2] / "static" / "common_dialogs.js"


@pytest.fixture(scope="session", autouse=True)
def mock_memory_server():
    yield


def _run_common_dialogs_node_scenario(script_body: str) -> dict:
    node_executable = shutil.which("node")
    if node_executable is None:
        pytest.skip("node not found")

    node_harness = f"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

class FakeClassList {{
  constructor(element) {{
    this.element = element;
    this._classes = new Set();
  }}

  add(...names) {{
    for (const existingName of String(this.element.className || '').split(/\\s+/).filter(Boolean)) {{
      this._classes.add(existingName);
    }}
    for (const name of names) {{
      if (!name) continue;
      this._classes.add(String(name));
    }}
    this.element.className = Array.from(this._classes).join(' ');
  }}

  contains(name) {{
    return this._classes.has(String(name));
  }}

  remove(...names) {{
    for (const existingName of String(this.element.className || '').split(/\\s+/).filter(Boolean)) {{
      this._classes.add(existingName);
    }}
    for (const name of names) {{
      this._classes.delete(String(name));
    }}
    this.element.className = Array.from(this._classes).join(' ');
  }}
}}

function walk(node, visit) {{
  for (const child of node.children) {{
    visit(child);
    walk(child, visit);
  }}
}}

function matchesClassSelector(element, selector) {{
  if (!selector.startsWith('.')) {{
    return false;
  }}
  const className = selector.slice(1);
  return String(element.className || '')
    .split(/\\s+/)
    .filter(Boolean)
    .includes(className);
}}

function querySelectorAllFrom(root, selector) {{
  const selectors = String(selector)
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean);

  const results = [];
  walk(root, (element) => {{
    if (selectors.some((part) => matchesClassSelector(element, part))) {{
      results.push(element);
    }}
  }});
  return results;
}}

class FakeElement {{
  constructor(tagName) {{
    this.tagName = String(tagName || '').toUpperCase();
    this.children = [];
    this.parentNode = null;
    this.style = {{}};
    this.attributes = {{}};
    this.textContent = '';
    this.innerHTML = '';
    this.className = '';
    this.classList = new FakeClassList(this);
    this.value = '';
    this.type = '';
    this.placeholder = '';
    this.onclick = null;
    this._listeners = new Map();
  }}

  appendChild(child) {{
    child.parentNode = this;
    this.children.push(child);
    return child;
  }}

  removeChild(child) {{
    const index = this.children.indexOf(child);
    if (index >= 0) {{
      this.children.splice(index, 1);
      child.parentNode = null;
    }}
    return child;
  }}

  setAttribute(name, value) {{
    this.attributes[name] = String(value);
    if (name === 'class') {{
      this.className = String(value);
      this.classList = new FakeClassList(this);
      for (const part of this.className.split(/\\s+/).filter(Boolean)) {{
        this.classList.add(part);
      }}
    }}
  }}

  addEventListener(type, handler) {{
    const handlers = this._listeners.get(type) || [];
    handlers.push(handler);
    this._listeners.set(type, handlers);
  }}

  removeEventListener(type, handler) {{
    const handlers = this._listeners.get(type) || [];
    const index = handlers.indexOf(handler);
    if (index >= 0) {{
      handlers.splice(index, 1);
    }}
  }}

  dispatchEvent(event) {{
    const handlers = this._listeners.get(event.type) || [];
    for (const handler of [...handlers]) {{
      handler.call(this, event);
    }}
  }}

  closest(selector) {{
    let current = this;
    while (current) {{
      if (matchesClassSelector(current, selector)) {{
        return current;
      }}
      current = current.parentNode;
    }}
    return null;
  }}

  querySelectorAll(selector) {{
    return querySelectorAllFrom(this, selector);
  }}

  querySelector(selector) {{
    const results = this.querySelectorAll(selector);
    return results.length > 0 ? results[0] : null;
  }}

  contains(element) {{
    let current = element;
    while (current) {{
      if (current === this) return true;
      current = current.parentNode;
    }}
    return false;
  }}

  get isConnected() {{
    return document.body.contains(this) || document.head.contains(this);
  }}

  focus() {{ document.activeElement = this; }}

  select() {{}}
}}

const document = {{
  head: new FakeElement('head'),
  body: new FakeElement('body'),
  _listeners: new Map(),
  activeElement: null,
  createElement(tagName) {{
    return new FakeElement(tagName);
  }},
  addEventListener(type, handler) {{
    const handlers = this._listeners.get(type) || [];
    handlers.push(handler);
    this._listeners.set(type, handlers);
  }},
  removeEventListener(type, handler) {{
    const handlers = this._listeners.get(type) || [];
    const index = handlers.indexOf(handler);
    if (index >= 0) {{
      handlers.splice(index, 1);
    }}
  }},
  dispatchEvent(event) {{
    const handlers = this._listeners.get(event.type) || [];
    for (const handler of [...handlers]) {{
      handler.call(this, event);
    }}
  }},
  querySelectorAll(selector) {{
    const root = {{
      children: [this.head, this.body],
    }};
    return querySelectorAllFrom(root, selector);
  }},
  querySelector(selector) {{
    const results = this.querySelectorAll(selector);
    return results.length > 0 ? results[0] : null;
  }},
  getElementById(_id) {{
    return null;
  }},
}};
document.activeElement = document.body;

const silentConsole = {{
  log() {{}},
  warn() {{}},
  error(...args) {{
    process.stderr.write(args.join(' ') + '\\n');
  }},
}};

global.window = global;
global.document = document;
global.navigator = {{}};
global.console = silentConsole;
global.location = {{ origin: 'http://localhost' }};
global.CustomEvent = class FakeCustomEvent {{
  constructor(type, init) {{
    this.type = type;
    this.detail = init && init.detail ? init.detail : {{}};
  }}
}};
global._listeners = new Map();
global.addEventListener = function (type, handler) {{
  const handlers = this._listeners.get(type) || [];
  handlers.push(handler);
  this._listeners.set(type, handlers);
}};
global.removeEventListener = function (type, handler) {{
  const handlers = this._listeners.get(type) || [];
  const index = handlers.indexOf(handler);
  if (index >= 0) {{
    handlers.splice(index, 1);
  }}
}};
global.dispatchEvent = function (event) {{
  const handlers = this._listeners.get(event.type) || [];
  for (const handler of [...handlers]) {{
    handler.call(this, event);
  }}
}};
global.Blob = class FakeBlob {{
  constructor(parts, options) {{
    this.parts = parts;
    this.type = options && options.type ? options.type : '';
  }}
}};
global.requestAnimationFrame = function (callback) {{
  return setTimeout(() => callback(Date.now()), 0);
}};
global.cancelAnimationFrame = function (id) {{
  clearTimeout(id);
}};
global.safeT = function (_key, fallback) {{
  return fallback || _key;
}};

const source = fs.readFileSync({json.dumps(str(COMMON_DIALOGS_PATH))}, 'utf8');
vm.runInThisContext(source, {{ filename: {json.dumps(str(COMMON_DIALOGS_PATH))} }});

function wait(ms) {{
  return new Promise((resolve) => setTimeout(resolve, ms));
}}

function overlayCount() {{
  return document.querySelectorAll('.modal-overlay').length;
}}

function modalButtonTexts() {{
  const overlays = document.querySelectorAll('.modal-overlay');
  if (overlays.length !== 1) {{
    return [];
  }}
  return overlays[0].querySelectorAll('.modal-btn').map((button) => button.textContent);
}}

async function runScenario() {{
{script_body}
}}

runScenario()
  .then((result) => {{
    process.stdout.write(JSON.stringify(result));
  }})
  .catch((error) => {{
    process.stderr.write(String(error && error.stack ? error.stack : error));
    process.exit(1);
  }});
"""

    result = run_node_stdin(
        node_executable,
        node_harness,
        capture_output=True,
        check=False,
        timeout=10,
    )
    if result.returncode != 0:
        raise AssertionError(
            "Node common_dialogs scenario failed:\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )

    return json.loads(result.stdout)


@pytest.mark.unit
def test_autostart_retention_overlay_does_not_blur_page_background():
    source = COMMON_DIALOGS_PATH.read_text(encoding="utf-8")
    match = re.search(r"\.modal-overlay-autostart-retention\s*\{(?P<body>[^}]*)\}", source)
    assert match is not None
    assert "backdrop-filter" not in match.group("body")
    assert "filter:" not in match.group("body")


@pytest.mark.unit
def test_autostart_retention_prompt_temporarily_hides_react_chat_overlay_without_resetting_state():
    result = _run_common_dialogs_node_scenario(
        """
    const state = {
      calls: [],
      resolved: [],
    };

    const chatOverlay = { hidden: false };
    document.getElementById = function (id) {
      return id === 'react-chat-window-overlay' ? chatOverlay : null;
    };
    window.reactChatWindowHost = {
      closeWindow() {
        state.calls.push('close');
        chatOverlay.hidden = true;
      },
      openWindow() {
        state.calls.push('open');
        chatOverlay.hidden = false;
      },
    };
    document.body.classList.add('react-chat-window-open');

    window.showDecisionPrompt({
      skin: 'autostart-retention',
      title: 'Autostart',
      message: 'Enable autostart?',
      buttons: [
        { value: 'later', text: 'Later', variant: 'secondary' },
      ],
    }).then((value) => {
      state.resolved.push(value);
    });

    await wait(10);
    assert.deepStrictEqual(state.calls, []);
    assert.strictEqual(chatOverlay.hidden, true);
    assert.strictEqual(document.body.classList.contains('react-chat-window-open'), false);

    document.querySelectorAll('.modal-overlay')[0].querySelectorAll('.modal-btn')[0].onclick();
    await wait(250);

    assert.deepStrictEqual(state.calls, []);
    assert.strictEqual(chatOverlay.hidden, false);
    assert.strictEqual(document.body.classList.contains('react-chat-window-open'), true);
    assert.deepStrictEqual(state.resolved, ['later']);

    return state;
        """
    )

    assert result == {
        "calls": [],
        "resolved": ["later"],
    }


@pytest.mark.unit
def test_decision_prompt_lifecycle_events_do_not_fire_for_alerts():
    result = _run_common_dialogs_node_scenario(
        """
    const state = {
      events: [],
      resolved: [],
    };
    window.addEventListener('neko:decision-prompt-opened', (event) => {
      state.events.push({ type: event.type, skin: event.detail.skin || '', promptType: event.detail.type || '' });
    });
    window.addEventListener('neko:decision-prompt-closed', (event) => {
      state.events.push({ type: event.type, skin: event.detail.skin || '', promptType: event.detail.type || '' });
    });

    window.showAlert('alert body', 'Alert').then((value) => {
      state.resolved.push({ name: 'alert', value });
    });
    await wait(10);
    document.querySelectorAll('.modal-overlay')[0].querySelectorAll('.modal-btn')[0].onclick();
    await wait(250);

    window.showDecisionPrompt({
      skin: 'autostart-retention',
      title: 'Decision',
      message: 'pick one',
      buttons: [
        { value: 'accept', text: 'Accept', variant: 'primary' },
      ],
    }).then((value) => {
      state.resolved.push({ name: 'decision', value });
    });
    await wait(10);
    document.querySelectorAll('.modal-overlay')[0].querySelectorAll('.modal-btn')[0].onclick();
    await wait(250);

    assert.deepStrictEqual(state.resolved, [
      { name: 'alert', value: true },
      { name: 'decision', value: 'accept' },
    ]);
    assert.deepStrictEqual(state.events, [
      { type: 'neko:decision-prompt-opened', skin: 'autostart-retention', promptType: 'decision' },
      { type: 'neko:decision-prompt-closed', skin: 'autostart-retention', promptType: 'decision' },
    ]);

    return state;
        """
    )

    assert result == {
        "events": [
            {
                "type": "neko:decision-prompt-opened",
                "skin": "autostart-retention",
                "promptType": "decision",
            },
            {
                "type": "neko:decision-prompt-closed",
                "skin": "autostart-retention",
                "promptType": "decision",
            },
        ],
        "resolved": [
            {"name": "alert", "value": True},
            {"name": "decision", "value": "accept"},
        ],
    }


@pytest.mark.unit
def test_page_shortcut_block_still_allows_escape_cancellation():
    result = _run_common_dialogs_node_scenario(
        """
    let prevented = 0;
    const shortcut = { type: 'keydown', key: 'w', metaKey: true,
      preventDefault() { prevented++; } };
    document.dispatchEvent(shortcut);
    assert.strictEqual(prevented, 1, 'Pages retain their close-tab shortcut block');
    const pending = window.showConfirm('Delete across devices?', 'Delete', { danger: true });
    document.dispatchEvent({ type: 'keydown', key: 'Escape' });
    const cancelled = await pending;
    assert.strictEqual(cancelled, false);
    assert.strictEqual(overlayCount(), 0);
    return { prevented, cancelled };
        """
    )
    assert result == {'prevented': 1, 'cancelled': False}


def test_show_confirm_implicit_dismiss_returns_false():
    result = _run_common_dialogs_node_scenario(
        """
    const state = {
      resolved: [],
      overlayCountAfterOutside: null,
      overlayCountAfterEscape: null,
    };

    window.showConfirm('Dismiss by outside click', 'Confirm').then((value) => {
      state.resolved.push({ name: 'outside', value });
    });

    await wait(10);
    const firstOverlay = document.querySelectorAll('.modal-overlay')[0];
    firstOverlay.dispatchEvent({ type: 'click', target: firstOverlay });
    await wait(250);
    state.overlayCountAfterOutside = overlayCount();

    window.showConfirm('Dismiss by escape', 'Confirm').then((value) => {
      state.resolved.push({ name: 'escape', value });
    });

    await wait(10);
    document.dispatchEvent({ type: 'keydown', key: 'Escape' });
    await wait(250);
    state.overlayCountAfterEscape = overlayCount();

    assert.deepStrictEqual(state.resolved, [
      { name: 'outside', value: false },
      { name: 'escape', value: false },
    ]);
    assert.strictEqual(state.overlayCountAfterOutside, 0);
    assert.strictEqual(state.overlayCountAfterEscape, 0);

    return state;
        """
    )

    assert result == {
        "resolved": [
            {"name": "outside", "value": False},
            {"name": "escape", "value": False},
        ],
        "overlayCountAfterOutside": 0,
        "overlayCountAfterEscape": 0,
    }


def test_titleless_confirm_uses_message_as_accessible_name_and_common_buttons():
    result = _run_common_dialogs_node_scenario(
        """
    const pending = window.showConfirm('是否退出猫猫串门', '', {
      danger: true,
      ariaLabel: '是否退出猫猫串门',
    });
    await wait(10);
    const overlay = document.querySelectorAll('.modal-overlay')[0];
    const dialog = overlay.querySelector('.modal-dialog');
    const state = {
      titleCount: overlay.querySelectorAll('.modal-title').length,
      ariaLabel: dialog.attributes['aria-label'],
      buttons: modalButtonTexts(),
    };
    overlay.querySelectorAll('.modal-btn')[1].onclick();
    state.confirmed = await pending;
    return state;
        """
    )

    assert result == {
        "titleCount": 0,
        "ariaLabel": "是否退出猫猫串门",
        "buttons": ["取消", "确定"],
        "confirmed": True,
    }


def test_confirm_traps_tab_and_restores_the_opening_control():
    result = _run_common_dialogs_node_scenario(
        """
    const opener = document.createElement('button');
    document.body.appendChild(opener);
    opener.focus();
    const pending = window.showConfirm('是否退出猫猫串门', '', {
      danger: true,
      ariaLabel: '是否退出猫猫串门',
    });
    await wait(120);
    const overlay = document.querySelectorAll('.modal-overlay')[0];
    const buttons = overlay.querySelectorAll('.modal-btn');
    const cancel = buttons[0];
    const confirm = buttons[1];
    const initialFocusIsCancel = document.activeElement === cancel;
    confirm.focus();
    let forwardPrevented = false;
    document.dispatchEvent({ type: 'keydown', key: 'Tab', shiftKey: false,
      preventDefault() { forwardPrevented = true; } });
    const forwardWrappedToCancel = document.activeElement === cancel;
    let reversePrevented = false;
    document.dispatchEvent({ type: 'keydown', key: 'Tab', shiftKey: true,
      preventDefault() { reversePrevented = true; } });
    const reverseWrappedToConfirm = document.activeElement === confirm;
    cancel.onclick();
    const confirmed = await pending;
    return {
      initialFocusIsCancel, forwardPrevented, forwardWrappedToCancel,
      reversePrevented, reverseWrappedToConfirm,
      restoredToOpener: document.activeElement === opener,
      confirmed,
    };
        """
    )

    assert result == {
        "initialFocusIsCancel": True,
        "forwardPrevented": True,
        "forwardWrappedToCancel": True,
        "reversePrevented": True,
        "reverseWrappedToConfirm": True,
        "restoredToOpener": True,
        "confirmed": False,
    }


@pytest.mark.unit
def test_theater_confirm_registers_compact_hit_island_and_refreshes_geometry():
    result = _run_common_dialogs_node_scenario(
        """
    // Keep the 320ms fallback separate from the 200ms close animation even
    // when a busy runner cannot resume a real 10ms wait before that fallback.
    let clock = 0;
    let nextTimerId = 1;
    const timers = new Map();
    global.setTimeout = function (callback, delay = 0, ...args) {
      const id = nextTimerId++;
      timers.set(id, { at: clock + Number(delay), callback, args });
      return id;
    };
    global.clearTimeout = function (id) { timers.delete(id); };
    function advanceTime(milliseconds) {
      const end = clock + milliseconds;
      while (true) {
        const due = [...timers.entries()]
          .filter(([, timer]) => timer.at <= end)
          .sort(([leftId, left], [rightId, right]) => left.at - right.at || leftId - rightId)[0];
        if (!due) break;
        const [id, timer] = due;
        timers.delete(id);
        clock = timer.at;
        timer.callback(...timer.args);
      }
      clock = end;
    }
    const state = {
      geometryRefreshes: 0,
      resolved: [],
      overlayClasses: '',
      dialogClasses: '',
      geometryOwner: '',
      geometryItem: '',
      dialogTabIndex: null,
      resolveCallbacks: [],
    };
    window.addEventListener('neko:compact-interaction-geometry-refresh', () => {
      state.geometryRefreshes += 1;
    });

    window.showConfirm('End the current performance?', 'End performance', {
      okText: 'Confirm',
      cancelText: 'Cancel',
      danger: true,
      skin: 'theater',
      onResolve(value) {
        state.resolveCallbacks.push(value);
      },
    }).then((value) => {
      state.resolved.push(value);
    });

    advanceTime(10);
    const overlay = document.querySelectorAll('.modal-overlay')[0];
    const dialog = overlay.querySelector('.modal-dialog');
    state.overlayClasses = overlay.className;
    state.dialogClasses = dialog.className;
    state.geometryOwner = dialog.attributes['data-compact-geometry-owner'];
    state.geometryItem = dialog.attributes['data-compact-geometry-item'];
    state.dialogTabIndex = dialog.tabIndex;

    const buttons = overlay.querySelectorAll('.modal-btn');
    buttons[0].onclick();
    advanceTime(250);
    await Promise.resolve();

    assert.strictEqual(overlayCount(), 0);
    assert.deepStrictEqual(state.resolved, [false]);
    assert.strictEqual(state.geometryRefreshes, 2);
    assert.deepStrictEqual(state.resolveCallbacks, [false]);
    state.geometryRefreshesAfterClose = state.geometryRefreshes;
    advanceTime(60);
    assert.strictEqual(state.geometryRefreshes, 3);
    return state;
        """
    )

    assert "modal-overlay-theater" in result["overlayClasses"].split()
    assert "modal-dialog-theater" in result["dialogClasses"].split()
    assert result["geometryOwner"] == "surface"
    assert result["geometryItem"] == "theaterModal"
    assert result["dialogTabIndex"] == -1
    assert result["geometryRefreshesAfterClose"] == 2
    assert result["geometryRefreshes"] == 3
    assert result["resolveCallbacks"] == [False]
    assert result["resolved"] == [False]


@pytest.mark.unit
def test_show_decision_prompt_blocks_implicit_dismiss_by_default():
    result = _run_common_dialogs_node_scenario(
        """
    const state = {
      resolved: [],
      overlayCountAfterOutside: null,
      overlayCountAfterEscape: null,
    };

    window.showDecisionPrompt({
      title: 'Implicit Dismiss Guard',
      message: 'pick one',
      buttons: [
        { value: 'start-now', text: 'Start', variant: 'primary' },
        { value: 'later', text: 'Later', variant: 'secondary' },
      ],
    }).then((value) => {
      state.resolved.push(value);
    });

    await wait(10);
    const overlay = document.querySelectorAll('.modal-overlay')[0];

    overlay.dispatchEvent({ type: 'click', target: overlay });
    await wait(10);
    state.overlayCountAfterOutside = overlayCount();

    document.dispatchEvent({ type: 'keydown', key: 'Escape' });
    await wait(10);
    state.overlayCountAfterEscape = overlayCount();

    assert.strictEqual(overlayCount(), 1);
    assert.deepStrictEqual(state.resolved, []);

    overlay.querySelectorAll('.modal-btn')[0].onclick();
    await wait(250);

    assert.strictEqual(overlayCount(), 0);
    assert.deepStrictEqual(state.resolved, ['start-now']);

    return state;
        """
    )

    assert result == {
        "resolved": ["start-now"],
        "overlayCountAfterOutside": 1,
        "overlayCountAfterEscape": 1,
    }


@pytest.mark.unit
def test_show_decision_prompt_serializes_concurrent_prompts():
    result = _run_common_dialogs_node_scenario(
        """
    const state = {
      shown: [],
      resolved: [],
    };

    window.showDecisionPrompt({
      title: 'Queue Test First',
      message: 'first message',
      closeOnClickOutside: false,
      closeOnEscape: false,
      buttons: [
        { value: 'first-ok', text: 'First OK', variant: 'primary' },
      ],
      onShown: function () {
        state.shown.push('first');
      },
    }).then((value) => {
      state.resolved.push({ name: 'first', value });
    });

    window.showDecisionPrompt({
      title: 'Queue Test Second',
      message: 'second message',
      closeOnClickOutside: false,
      closeOnEscape: false,
      buttons: [
        { value: 'second-ok', text: 'Second OK', variant: 'primary' },
      ],
      onShown: function () {
        state.shown.push('second');
      },
    }).then((value) => {
      state.resolved.push({ name: 'second', value });
    });

    await wait(10);
    assert.deepStrictEqual(state.shown, ['first']);
    assert.deepStrictEqual(state.resolved, []);
    assert.strictEqual(overlayCount(), 1);
    assert.deepStrictEqual(modalButtonTexts(), ['First OK']);

    document.querySelectorAll('.modal-overlay')[0].querySelectorAll('.modal-btn')[0].onclick();

    await wait(250);
    assert.deepStrictEqual(state.shown, ['first', 'second']);
    assert.deepStrictEqual(state.resolved, [
      { name: 'first', value: 'first-ok' },
    ]);
    assert.strictEqual(overlayCount(), 1);
    assert.deepStrictEqual(modalButtonTexts(), ['Second OK']);

    document.querySelectorAll('.modal-overlay')[0].querySelectorAll('.modal-btn')[0].onclick();

    await wait(250);
    assert.strictEqual(overlayCount(), 0);
    assert.deepStrictEqual(state.shown, ['first', 'second']);
    assert.deepStrictEqual(state.resolved, [
      { name: 'first', value: 'first-ok' },
      { name: 'second', value: 'second-ok' },
    ]);

    return state;
        """
    )

    assert result == {
        "shown": ["first", "second"],
        "resolved": [
            {"name": "first", "value": "first-ok"},
            {"name": "second", "value": "second-ok"},
        ],
    }


@pytest.mark.unit
def test_autostart_retention_prompt_supports_link_button_variant():
    result = _run_common_dialogs_node_scenario(
        """
    window.showDecisionPrompt({
      skin: 'autostart-retention',
      title: 'Autostart',
      message: 'message',
      buttons: [
        { value: 'later', text: 'Later', variant: 'secondary' },
        { value: 'accept', text: 'Start', variant: 'primary' },
        { value: 'never', text: 'Never', variant: 'link' },
      ],
    });

    await wait(10);
    const overlay = document.querySelectorAll('.modal-overlay')[0];
    const buttons = overlay.querySelectorAll('.modal-btn').map((button) => ({
      text: button.textContent,
      className: button.className,
    }));

    return { buttons };
        """
    )

    assert result == {
        "buttons": [
            {"text": "Later", "className": "modal-btn modal-btn-secondary"},
            {"text": "Start", "className": "modal-btn modal-btn-primary"},
            {"text": "Never", "className": "modal-btn modal-btn-link"},
        ]
    }


@pytest.mark.unit
def test_autostart_retention_prompt_shows_the_yui_sticker_and_no_cat_state_script():
    result = _run_common_dialogs_node_scenario(
        """
    window.showDecisionPrompt({
      skin: 'autostart-retention',
      title: 'Autostart',
      message: 'message',
      note: 'note',
      buttons: [
        { value: 'later', text: 'Later', variant: 'secondary' },
        { value: 'accept', text: 'Start', variant: 'primary' },
        { value: 'never', text: 'Never', variant: 'link' },
      ],
    });
    await wait(10);
    const overlay = document.querySelectorAll('.modal-overlay')[0];
    const dialog = overlay.querySelector('.modal-dialog');
    const peeks = dialog.querySelectorAll('.autostart-retention-peek');
    const art = peeks.length ? peeks[0].children : [];
    const classes = [];
    walk(dialog, (node) => classes.push(String(node.className || '')));
    // hovering or focusing anything used to switch the cat's mood classes on the dialog
    const watched = ['mouseenter', 'mouseleave', 'focus', 'blur'];
    let moodListeners = 0;
    const countMood = (node) => watched.forEach((type) => { moodListeners += (node._listeners.get(type) || []).length; });
    countMood(dialog);
    walk(dialog, countMood);
    for (const node of [dialog, dialog.querySelector('.modal-header'), dialog.querySelector('.modal-body'),
                        ...dialog.querySelectorAll('.modal-btn')]) {
      watched.forEach((type) => node.dispatchEvent({ type }));
    }
    const result = {
      peekCount: peeks.length,
      peekHidden: peeks.length ? peeks[0].attributes['aria-hidden'] : null,
      art: art.map((node) => ({ tag: node.tagName, className: node.className, src: node.src, alt: node.alt, draggable: node.draggable })),
      catNodes: classes.filter((name) => /exit-retention-cat|autostart-retention-bunny/.test(name)).length,
      moodListeners,
      dialogClass: dialog.className,
    };
    // the picture fails to load (say the file went missing from a package): the whole sticker goes,
    // so the room the card makes for it (tied to its presence in the stylesheet) goes too
    art[0].dispatchEvent({ type: 'error' });
    result.peekCountAfterError = dialog.querySelectorAll('.autostart-retention-peek').length;
    overlay.querySelectorAll('.modal-btn')[0].onclick();
    await wait(250);

    // other prompts get no sticker
    window.showDecisionPrompt({ title: 'Plain', message: 'm', buttons: [{ value: 'ok', text: 'OK', variant: 'primary' }] });
    await wait(10);
    result.plainPeekCount = document.querySelectorAll('.modal-overlay')[0].querySelectorAll('.autostart-retention-peek').length;
    return result;
        """
    )

    assert result == {
        "peekCount": 1,
        "peekHidden": "true",
        "art": [{
            "tag": "IMG",
            "className": "autostart-retention-peek-art",
            "src": "/static/assets/ui/yui-lean.png",
            "alt": "",
            "draggable": False,
        }],
        "catNodes": 0,
        "moodListeners": 0,
        "dialogClass": "modal-dialog modal-dialog-autostart-retention",
        "peekCountAfterError": 0,
        "plainPeekCount": 0,
    }
    # the sticker the prompt points at is a real file under static/
    static_root = COMMON_DIALOGS_PATH.parent
    assert (static_root / result["art"][0]["src"].removeprefix("/static/")).is_file()


@pytest.mark.unit
def test_autostart_retention_old_cat_styles_and_script_are_gone():
    source = COMMON_DIALOGS_PATH.read_text(encoding="utf-8")
    for leftover in (
        "exit-retention-cat",
        "autostart-retention-bunny",
        "state-curious",
        "state-happy",
        "state-sad",
        "AutostartRetentionState",
        "exitRetentionCatBreathe",
        "exitRetentionSadTremble",
        "autostartRetentionBreathe",
        "autostartRetentionSadTremble",
        "--exit-cat-",
    ):
        assert leftover not in source, leftover
    # the sticker's frame: stands on the card, cuts the art at the card border's outer edge, never takes the pointer
    # exactly the frame's own rule (the shared helper would also match the art's `-peek-art` rule)
    peek_sel = ".modal-dialog-autostart-retention .autostart-retention-peek"
    peek = re.findall(re.escape(peek_sel) + r"\s*\{([^}]*)\}", source)
    assert len(peek) == 1, peek
    for prop in (
        "position: absolute;",
        "bottom: 100%;",
        "box-sizing: content-box;",
        "border-bottom-width: inherit;",
        "overflow: hidden;",
        "pointer-events: none !important;",
    ):
        _assert_in_any(peek, prop, peek_sel)
    # the card makes room above itself only while the sticker is there
    skin = re.findall(r"\.modal-dialog-autostart-retention\s*\{([^}]*)\}", source)
    assert any("margin-top: 0;" in body for body in skin), skin
    room = re.findall(r"\.modal-dialog-autostart-retention:has\(> \.autostart-retention-peek\)\s*\{([^}]*)\}", source)
    assert len(room) == 1, room
    assert "margin-top: calc(var(--autostart-peek-art) - var(--autostart-peek-tuck));" in room[0]


def _rule_bodies(source: str, selector: str) -> list[str]:
    pattern = re.compile(re.escape(selector) + r"[^{]*\{(?P<body>[^}]*)\}", re.S)
    bodies = [m.group("body") for m in pattern.finditer(source)]
    assert bodies, f"selector not found in common_dialogs.js: {selector}"
    return bodies


def _assert_in_any(bodies: list[str], prop: str, selector: str) -> None:
    assert any(prop in b for b in bodies), (
        f"property `{prop}` not declared under `{selector}`"
    )


@pytest.mark.unit
def test_autostart_retention_button_style_contract_is_scoped():
    source = COMMON_DIALOGS_PATH.read_text(encoding="utf-8")

    header_sel = ".modal-dialog-autostart-retention .modal-header"
    header = _rule_bodies(source, header_sel)
    # the card's own top padding (40px) is the whole gap above the title now
    _assert_in_any(header, "padding: 0;", header_sel)

    footer_sel = ".modal-dialog-autostart-retention .modal-footer"
    footer = _rule_bodies(source, footer_sel)
    _assert_in_any(footer, "display: grid;", footer_sel)
    _assert_in_any(footer, "grid-template-columns: auto auto;", footer_sel)
    _assert_in_any(footer, "padding: 30px 0 0;", footer_sel)

    link_sel = ".modal-dialog-autostart-retention .modal-btn-link"
    link = _rule_bodies(source, link_sel)
    # its own centred row under the two buttons, in the flow: pinned to a corner it needs a band of empty space there
    _assert_in_any(link, "grid-column: 1 / -1;", link_sel)
    _assert_in_any(link, "justify-self: center;", link_sel)
    assert not any("absolute" in body for body in link), link

    hover_sel = (
        ".modal-dialog-autostart-retention .modal-btn:not(.modal-btn-link):hover"
    )
    hover = _rule_bodies(source, hover_sel)
    _assert_in_any(hover, "translateY(-2px)", hover_sel)


_OPEN_OR_FOCUS_WINDOW_SETUP = """
    const state = { opened: [], broadcasts: [], geometry: [] };
    const storage = new Map();
    global.localStorage = {
      getItem(key) { return storage.has(key) ? storage.get(key) : null; },
      setItem(key, value) { storage.set(key, String(value)); },
      removeItem(key) { storage.delete(key); },
    };
    global.BroadcastChannel = class FakeBroadcastChannel {
      postMessage(message) { state.broadcasts.push(message); }
      close() {}
    };
    // A null handle keeps openOrFocusWindow from starting its close-poll interval.
    window.open = function (url, name) {
      state.opened.push({ url, name });
      return null;
    };
    const editorName = 'neko_avatar_tool_editor_singleton';
    const targetUrl = 'http://localhost/avatar_tool_editor?mode=edit&toolId=local-b';
    function markSharedWindowActive() {
      localStorage.setItem('neko:named-window:' + editorName, JSON.stringify({ timestamp: Date.now() }));
    }
    function fakeLiveWindow() {
      return {
        closed: false,
        location: { href: 'http://localhost/avatar_tool_editor?mode=edit&toolId=local-a', replace(url) { this.href = url; } },
        resizeTo(width, height) { state.geometry.push(['resize', width, height]); },
        moveTo(left, top) { state.geometry.push(['move', left, top]); },
        postMessage() {},
        focus() {},
      };
    }
    const features = 'width=1280,height=900,left=40,top=30';
"""


@pytest.mark.unit
def test_open_or_focus_window_preserves_reused_geometry_only_when_opted_in():
    result = _run_common_dialogs_node_scenario(
        _OPEN_OR_FOCUS_WINDOW_SETUP
        + """
    window._openedWindows[editorName] = fakeLiveWindow();
    window.openOrFocusWindow(targetUrl, editorName, features, {
      navigateOnReuse: true,
      preserveGeometryOnReuse: true,
    });
    const preserved = state.geometry.slice();

    window.openOrFocusWindow(targetUrl, editorName, features, { navigateOnReuse: true });
    return { preserved, defaultGeometry: state.geometry, opened: state.opened.length };
        """
    )

    assert result == {
        "preserved": [],
        "defaultGeometry": [["resize", 1280, 900], ["move", 40, 30]],
        "opened": 0,
    }


@pytest.mark.unit
def test_open_or_focus_window_asks_a_reused_window_of_another_origin_to_come_to_the_front():
    # The console is served from the plugin server's port: a message limited to this page's origin never reaches it,
    # and in the desktop app window.focus() alone does not raise another window.
    result = _run_common_dialogs_node_scenario(
        _OPEN_OR_FOCUS_WINDOW_SETUP
        + """
    const told = [];
    const receiver = 'http://localhost:48916';
    window._openedWindows.neko_plugin_dashboard = {
      ...fakeLiveWindow(),
      postMessage: (message, target) => { if (target === '*' || target === receiver) told.push(message); },
    };
    window.openOrFocusWindow('/api/agent/user_plugin/dashboard', 'neko_plugin_dashboard', features, {
      navigateOnReuse: false,
      preserveGeometryOnReuse: true,
    });
    return { told, opened: state.opened.length };
        """
    )

    assert result == {"told": [{"type": "neko:restore-window"}], "opened": 0}


@pytest.mark.unit
def test_open_or_focus_window_delegates_navigation_to_active_shared_window_when_opted_in():
    result = _run_common_dialogs_node_scenario(
        _OPEN_OR_FOCUS_WINDOW_SETUP
        + """
    markSharedWindowActive();
    const proxy = window.openOrFocusWindow(targetUrl, editorName, features, {
      navigateOnReuse: true,
      delegateNavigationToSharedWindow: true,
    });
    const delegated = {
      opened: state.opened.slice(),
      broadcasts: state.broadcasts.map((message) => ({
        type: message.type,
        windowName: message.windowName,
        payload: message.payload,
      })),
      proxyClosed: proxy.closed,
      stored: JSON.parse(localStorage.getItem('neko:named-window-focus:' + editorName)).payload,
    };

    // Callers that did not opt in keep the old "navigate through window.open" behavior.
    window.openOrFocusWindow(targetUrl, editorName, features, { navigateOnReuse: true });
    return { delegated, legacyOpened: state.opened };
        """
    )

    payload = {"type": "neko:navigate-on-reuse", "url": "http://localhost/avatar_tool_editor?mode=edit&toolId=local-b"}
    assert result["delegated"] == {
        "opened": [],
        "broadcasts": [{
            "type": "neko:named-window-message",
            "windowName": "neko_avatar_tool_editor_singleton",
            "payload": payload,
        }],
        "proxyClosed": False,
        "stored": payload,
    }
    assert result["legacyOpened"] == [{"url": payload["url"], "name": "neko_avatar_tool_editor_singleton"}]


@pytest.mark.unit
def test_show_confirm_does_not_emit_console_log():
    result = _run_common_dialogs_node_scenario(
        """
    const logged = [];
    console.log = (...args) => {
      logged.push(args);
    };
    let resolved = null;
    const promise = window.showConfirm('Sensitive delete message', 'Secret title', { okText: 'Yes' });
    promise.then((val) => {
      resolved = val;
    });
    await wait(10);
    const overlays = document.querySelectorAll('.modal-overlay');
    assert.strictEqual(overlays.length, 1);
    overlays[0].querySelectorAll('.modal-btn')[1].onclick();
    await wait(250);
    return { logged, resolved };
        """
    )

    assert result["logged"] == []
    assert result["resolved"] is True
