import json
import shutil
from pathlib import Path

import pytest

from tests.node_harness import run_node_stdin


PROMPT_SHARED_PATH = Path(__file__).resolve().parents[2] / "static" / "app" / "app-prompt-shared.js"


def _run_prompt_shared_node_scenario(script_body: str) -> dict:
    node_executable = shutil.which("node")
    if node_executable is None:
        pytest.skip("node not found")

    node_harness = f"""
const assert = require('assert');
const vm = require('vm');

class FakeElement {{}}

global.window = global;
global.Element = FakeElement;
// app-prompt-shared.js 模块顶层会注册 beforeunload/pagehide listener，
// node 的 global 默认没有 addEventListener，这里 noop stub 即可。
global.addEventListener = function () {{}};
global.removeEventListener = function () {{}};
global.document = {{
  visibilityState: 'visible',
  hasFocus() {{
    return true;
  }},
}};
global.navigator = {{}};
global.console = {{
  log() {{}},
  warn() {{}},
  error(...args) {{
    process.stderr.write(args.join(' ') + '\\n');
  }},
}};
global.safeT = function (_key, fallback) {{
  return fallback || _key;
}};

const source = require(process.cwd() + "/tests/helpers/flat-domain-source.cjs").flatDomainScript({json.dumps(str(PROMPT_SHARED_PATH))});
vm.runInThisContext(source, {{ filename: {json.dumps(str(PROMPT_SHARED_PATH))} }});

function wait(ms) {{
  return new Promise((resolve) => setTimeout(resolve, ms));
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
            "Node prompt_shared scenario failed:\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )

    return json.loads(result.stdout)


@pytest.mark.unit
def test_request_prompt_display_prioritizes_higher_priority_requests():
    result = _run_prompt_shared_node_scenario(
        """
    const tools = window.nekoPromptShared.createPromptTools();
    const state = {
      shown: [],
      resolved: [],
    };

    const autostartPromise = tools.requestPromptDisplay({
      key: 'autostart',
      priority: 100,
      shouldDisplay: () => true,
      display: async () => {
        state.shown.push('autostart');
        await wait(10);
        return 'autostart';
      },
    }).then((value) => {
      state.resolved.push({ name: 'autostart', value });
    });

    const tutorialPromise = tools.requestPromptDisplay({
      key: 'tutorial',
      priority: 200,
      shouldDisplay: () => true,
      display: async () => {
        state.shown.push('tutorial');
        await wait(10);
        return 'tutorial';
      },
    }).then((value) => {
      state.resolved.push({ name: 'tutorial', value });
    });

    await Promise.all([autostartPromise, tutorialPromise]);
    return state;
        """
    )

    assert result == {
        "shown": ["tutorial", "autostart"],
        "resolved": [
            {"name": "tutorial", "value": "tutorial"},
            {"name": "autostart", "value": "autostart"},
        ],
    }


@pytest.mark.unit
def test_request_prompt_display_reuses_existing_keyed_request():
    result = _run_prompt_shared_node_scenario(
        """
    const tools = window.nekoPromptShared.createPromptTools();
    let shownCount = 0;

    const firstPromise = tools.requestPromptDisplay({
      key: 'tutorial',
      priority: 100,
      shouldDisplay: () => true,
      display: async () => {
        shownCount += 1;
        return 'first';
      },
    });

    const secondPromise = tools.requestPromptDisplay({
      key: 'tutorial',
      priority: 200,
      shouldDisplay: () => true,
      display: async () => {
        shownCount += 1;
        return 'second';
      },
    });

    const values = await Promise.all([firstPromise, secondPromise]);
    return {
      samePromise: firstPromise === secondPromise,
      shownCount,
      values,
    };
        """
    )

    assert result == {
        "samePromise": True,
        "shownCount": 1,
        "values": ["second", "second"],
    }


@pytest.mark.unit
def test_request_prompt_display_rechecks_priority_after_async_guard():
    result = _run_prompt_shared_node_scenario(
        """
    const tools = window.nekoPromptShared.createPromptTools();
    const state = {
      shown: [],
      resolved: [],
    };

    const lowPromise = tools.requestPromptDisplay({
      key: 'autostart',
      priority: 100,
      shouldDisplay: async () => {
        await wait(50);
        return true;
      },
      display: async () => {
        state.shown.push('autostart');
        return 'autostart';
      },
    }).then((value) => {
      state.resolved.push({ name: 'autostart', value });
    });

    await wait(10);

    const highPromise = tools.requestPromptDisplay({
      key: 'tutorial',
      priority: 200,
      shouldDisplay: () => true,
      display: async () => {
        state.shown.push('tutorial');
        return 'tutorial';
      },
    }).then((value) => {
      state.resolved.push({ name: 'tutorial', value });
    });

    await Promise.all([lowPromise, highPromise]);
    return state;
        """
    )

    assert result == {
        "shown": ["tutorial", "autostart"],
        "resolved": [
            {"name": "tutorial", "value": "tutorial"},
            {"name": "autostart", "value": "autostart"},
        ],
    }


@pytest.mark.unit
def test_request_prompt_display_invalidates_stale_same_key_guard_results():
    result = _run_prompt_shared_node_scenario(
        """
    const tools = window.nekoPromptShared.createPromptTools();
    const state = {
      shown: [],
      resolved: [],
    };

    const firstPromise = tools.requestPromptDisplay({
      key: 'tutorial',
      priority: 100,
      shouldDisplay: async () => {
        await wait(100);
        return true;
      },
      display: async () => {
        state.shown.push('stale-display');
        return 'stale-display';
      },
    }).then((value) => {
      state.resolved.push({ name: 'first', value });
    });

    await wait(90);

    const secondPromise = tools.requestPromptDisplay({
      key: 'tutorial',
      priority: 100,
      shouldDisplay: () => false,
      display: async () => {
        state.shown.push('fresh-display');
        return 'fresh-display';
      },
    }).then((value) => {
      state.resolved.push({ name: 'second', value });
    });

    await Promise.all([firstPromise, secondPromise]);
    return state;
        """
    )

    assert result == {
        "shown": [],
        "resolved": [
            {"name": "first", "value": None},
            {"name": "second", "value": None},
        ],
    }


@pytest.mark.unit
def test_token_refresh_request_that_hangs_is_cancelled_and_retried():
    result = _run_prompt_shared_node_scenario(
        """
  // 计时器换成手动触发：10 s 的取消上限不用真等
  const timers = [];
  const realSetTimeout = global.setTimeout;
  global.setTimeout = (fn, ms) => { timers.push({ fn, ms }); return timers.length; };
  global.clearTimeout = () => {};
  let calls = 0;
  global.fetch = (url, opts) => {
    calls += 1;
    if (calls === 1) {
      // 第一次一直挂着，只有被取消时才失败
      return new Promise((_, reject) => {
        if (opts && opts.signal) opts.signal.addEventListener('abort', () => reject(new Error('aborted')));
      });
    }
    return Promise.resolve({ ok: true, json: () => Promise.resolve({ autostart_csrf_token: 'fresh' }) });
  };
  const sec = window.nekoLocalMutationSecurity;
  const first = sec.refreshToken();
  sec.refreshToken();                                   // 还在路上：共用，不另发
  const whilePending = calls;
  const cancel = timers.find((t) => t.ms === 10000);
  if (cancel) cancel.fn();
  const firstResult = await first;
  const second = await sec.refreshToken();              // 上一次已被取消：另发新请求
  global.setTimeout = realSetTimeout;
  return { whilePending, hasCancel: !!cancel, firstResult, second, calls };
        """
    )
    assert result == {"whilePending": 1, "hasCancel": True, "firstResult": "", "second": "fresh", "calls": 2}
