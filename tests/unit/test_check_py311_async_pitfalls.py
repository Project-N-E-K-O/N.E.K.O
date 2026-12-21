# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for ``scripts/check_py311_async_pitfalls.py``.

Covers true positives and true negatives for both rules
(``ASYNC_WAIT_FOR_LOOP`` and ``ASYNC_FIRE_AND_FORGET``), noqa suppression,
path exclusions and explicit-path opt-in, UTF-8 BOM / SyntaxError / null-byte
resilience, diff-only enforcement in a temporary git repository (including
renames, promotions from excluded directories, deletions, missing base refs,
and unrelated histories / shallow clones), and CLI smoke checks.
"""
from __future__ import annotations

import ast
import importlib.util
import io
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = PROJECT_ROOT / "scripts" / "check_py311_async_pitfalls.py"


def _load_script_module():
    spec = importlib.util.spec_from_file_location(
        "check_py311_async_pitfalls",
        SCRIPT_PATH,
    )
    assert spec and spec.loader, f"failed to load spec for {SCRIPT_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_py311_async_pitfalls"] = module
    spec.loader.exec_module(module)
    return module


MOD = _load_script_module()


def _violations(source: str, changed_lines: set[int] | None = None):
    dedented = textwrap.dedent(source).lstrip("\n")
    tree = ast.parse(dedented)
    return MOD.find_violations(tree, dedented.splitlines(), changed_lines)


def _init_git_repo(repo: Path, monkeypatch) -> None:
    for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(var, raising=False)
    subprocess.run(
        ["git", "init", "-q", "-b", "main"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo,
        check=True,
    )
    subprocess.run(
        ["git", "config", "commit.gpgsign", "false"],
        cwd=repo,
        check=True,
    )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


# ---------------------------------------------------------------------------
# Rule 1: ASYNC_WAIT_FOR_LOOP — true positives
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("call_expr", "expected_method"),
    [
        ("await asyncio.wait_for(ev.wait(), timeout=1.0)", "wait"),
        ("item = await asyncio.wait_for(self._queue.get(), timeout=2.0)", "get"),
        ("msg = await asyncio.wait_for(ws.recv(), 5.0)", "recv"),
        ("await asyncio.wait_for(fut=ev.wait(), timeout=1.0)", "wait"),
        ("coro = asyncio.wait_for(ev.wait(), timeout=1.0)", "wait"),
    ],
)
def test_flags_wait_for_in_while_loop(call_expr: str, expected_method: str):
    src = f"""
    import asyncio

    async def pump(ev, ws):
        while True:
            {call_expr}
    """
    out = _violations(src)
    assert len(out) == 1
    lineno, _col, code, msg = out[0]
    assert lineno == 5
    assert code == MOD.CODE_WAIT_FOR_LOOP
    assert f"...{expected_method}()" in msg


def test_flags_wait_for_in_nested_while_and_condition_and_aliases():
    src = """
    import asyncio as aio
    from asyncio import wait_for as wf

    async def runner(ev, q, facade):
        while await aio.wait_for(ev.wait(), timeout=0.5):
            try:
                if True:
                    await wf(q.get(), timeout=1.0)
                    await facade.asyncio.wait_for(ev.wait(), timeout=1.0)
            except TimeoutError:
                pass
    """
    out = _violations(src)
    assert [(ln, code) for ln, _col, code, _msg in out] == [
        (5, MOD.CODE_WAIT_FOR_LOOP),
        (8, MOD.CODE_WAIT_FOR_LOOP),
        (9, MOD.CODE_WAIT_FOR_LOOP),
    ]


def test_flags_wait_for_in_inner_while_else_when_enclosed_by_outer_while():
    src = """
    import asyncio

    async def loop_outer(ev):
        while True:
            while False:
                pass
            else:
                await asyncio.wait_for(ev.wait(), timeout=1.0)
    """
    out = _violations(src)
    assert len(out) == 1
    assert out[0][0] == 8
    assert out[0][2] == MOD.CODE_WAIT_FOR_LOOP


# ---------------------------------------------------------------------------
# Rule 1: ASYNC_WAIT_FOR_LOOP — true negatives
# ---------------------------------------------------------------------------


def test_allows_asyncio_timeout_in_while_loop():
    src = """
    import asyncio

    async def pump(ev, q, ws):
        while True:
            async with asyncio.timeout(1.0):
                await ev.wait()
                await q.get()
                await ws.recv()
    """
    assert _violations(src) == []


def test_allows_wait_for_outside_while_loop():
    src = """
    import asyncio

    async def once(ev, q, ws):
        await asyncio.wait_for(ev.wait(), timeout=1.0)
        for _ in range(3):
            await asyncio.wait_for(q.get(), timeout=1.0)
        while False:
            pass
        else:
            await asyncio.wait_for(ws.recv(), timeout=1.0)
    """
    assert _violations(src) == []


def test_allows_wait_for_on_unrelated_coroutine_in_while_loop():
    src = """
    import asyncio

    async def pump(client):
        while True:
            await asyncio.wait_for(fetch_items(), timeout=1.0)
            await asyncio.wait_for(client.fetch(), timeout=1.0)
            await asyncio.wait_for(client.send(b"hi"), timeout=1.0)
    """
    assert _violations(src) == []


def test_does_not_cross_nested_def_async_def_class_or_lambda_boundaries():
    src = """
    import asyncio

    async def outer(ev):
        while True:
            def sync_helper():
                return asyncio.wait_for(ev.wait(), timeout=1.0)

            async def async_helper():
                await asyncio.wait_for(ev.wait(), timeout=1.0)

            class Local:
                async def method(self):
                    await asyncio.wait_for(ev.wait(), timeout=1.0)

            fn = lambda: asyncio.wait_for(ev.wait(), timeout=1.0)
            # Outer while context must still be active after nested scopes.
            await asyncio.wait_for(ev.wait(), timeout=1.0)
    """
    out = _violations(src)
    assert [(ln, code) for ln, _col, code, _msg in out] == [
        (17, MOD.CODE_WAIT_FOR_LOOP),
    ]


def test_nested_def_with_its_own_while_loop_is_still_flagged():
    src = """
    import asyncio

    async def outer(ev):
        while True:
            async def inner():
                while True:
                    await asyncio.wait_for(ev.wait(), timeout=1.0)
            break
    """
    out = _violations(src)
    assert [(ln, code) for ln, _col, code, _msg in out] == [
        (7, MOD.CODE_WAIT_FOR_LOOP),
    ]


def test_local_from_asyncio_import_does_not_leak_to_sibling_function():
    src = """
    async def first(ev):
        from asyncio import wait_for
        while True:
            await wait_for(ev.wait(), timeout=1.0)

    async def second(ev, wait_for):
        while True:
            await wait_for(ev.wait(), timeout=1.0)
    """
    out = _violations(src)
    assert [(ln, code) for ln, _col, code, _msg in out] == [
        (4, MOD.CODE_WAIT_FOR_LOOP),
    ]


# ---------------------------------------------------------------------------
# Scope shadowing (parameters, local bindings, re-imports, global/nonlocal)
# ---------------------------------------------------------------------------


def test_parameter_shadowing_suppresses_inherited_asyncio_aliases():
    src = """
    import asyncio
    import asyncio as aio
    from asyncio import create_task, ensure_future, wait_for

    async def shadowed_params(
        create_task,
        /,
        ensure_future,
        *aio,
        wait_for=None,
        **asyncio,
    ):
        create_task(work())
        ensure_future(work())
        while True:
            await wait_for(ev.wait(), timeout=1.0)
            await asyncio.wait_for(ev.wait(), timeout=1.0)
            await aio.wait_for(ev.wait(), timeout=1.0)

    async def shadowed_module_param(asyncio, aio, ev):
        asyncio.create_task(work())
        aio.ensure_future(work())
        while True:
            await asyncio.wait_for(ev.wait(), timeout=1.0)

    async def unshadowed_sibling(ev):
        create_task(work())
        while True:
            await wait_for(ev.wait(), timeout=1.0)
    """
    out = _violations(src)
    assert [(ln, code) for ln, _col, code, _msg in out] == [
        (27, MOD.CODE_FIRE_AND_FORGET),
        (29, MOD.CODE_WAIT_FOR_LOOP),
    ]


def test_local_bindings_shadow_imported_aliases_across_statement_forms():
    src = """
    import asyncio
    from asyncio import create_task, ensure_future, wait_for

    def assign_shadow():
        create_task = custom_submit
        create_task(work())

    def annassign_shadow():
        ensure_future: object = custom_submit
        ensure_future(work())

    def nested_def_shadow():
        def create_task(coro):
            return track(coro)
        create_task(work())

    def closure_sees_later_local():
        def inner():
            create_task(work())
        create_task = custom_submit
        return inner

    def for_shadow(handlers):
        for create_task in handlers:
            create_task(work())

    def with_shadow(ctx):
        with ctx() as asyncio:
            asyncio.create_task(work())

    async def except_shadow(ev):
        try:
            pass
        except RuntimeError as wait_for:
            while True:
                await wait_for(ev.wait(), timeout=1.0)

    def walrus_shadow():
        if (create_task := custom_submit):
            create_task(work())

    def comp_walrus_shadow(handlers):
        _ = [(create_task := fn) for fn in handlers]
        create_task(work())

    def match_shadow(payload):
        match payload:
            case create_task:
                create_task(work())

    def import_shadow():
        import fake_lib as asyncio
        from custom_mod import create_task
        asyncio.create_task(work())
        create_task(work())

    async def comp_shadow(ev, handlers):
        while True:
            _ = [await wait_for(ev.wait(), timeout=1.0) for wait_for in handlers]
            await wait_for(ev.wait(), timeout=1.0)

    def sibling_still_checked():
        create_task(work())
    """
    out = _violations(src)
    assert [(ln, code) for ln, _col, code, _msg in out] == [
        (60, MOD.CODE_WAIT_FOR_LOOP),
        (63, MOD.CODE_FIRE_AND_FORGET),
    ]


def test_reimport_from_asyncio_and_global_nonlocal_behave_accurately():
    src = """
    import asyncio
    from asyncio import create_task

    def reimport_inside_function():
        from asyncio import create_task
        create_task(work())

    def shadow_then_reimport():
        create_task = custom_submit
        create_task(work())
        from asyncio import create_task
        create_task(work())

    def reimport_asyncio_module():
        import asyncio
        asyncio.create_task(work())

    def global_without_rebind():
        global create_task
        create_task(work())

    def global_with_rebind():
        global create_task
        create_task = custom_submit
        create_task(work())

    def global_call_before_rebind(reset):
        global create_task
        create_task(work())
        if reset:
            create_task = custom_submit
            create_task(work())

    def sibling_after_global_rebind():
        create_task(work())

    def outer_shadowed_nonlocal():
        create_task = custom_submit
        def inner():
            nonlocal create_task
            create_task(work())

    def outer_imported_nonlocal():
        from asyncio import create_task
        def inner():
            nonlocal create_task
            create_task(work())
    """
    out = _violations(src)
    assert [(ln, code) for ln, _col, code, _msg in out] == [
        (6, MOD.CODE_FIRE_AND_FORGET),
        (12, MOD.CODE_FIRE_AND_FORGET),
        (16, MOD.CODE_FIRE_AND_FORGET),
        (20, MOD.CODE_FIRE_AND_FORGET),
        (29, MOD.CODE_FIRE_AND_FORGET),
        (35, MOD.CODE_FIRE_AND_FORGET),
        (47, MOD.CODE_FIRE_AND_FORGET),
    ]


def test_class_method_does_not_shadow_module_import_while_class_name_does():
    src = """
    from asyncio import create_task

    class Runner:
        def create_task(self, coro):
            create_task(coro)

        def launch(self, coro):
            create_task(coro)

    class create_task:
        pass

    def after_class_shadow(coro):
        create_task(coro)
    """
    out = _violations(src)
    assert [(ln, code) for ln, _col, code, _msg in out] == [
        (5, MOD.CODE_FIRE_AND_FORGET),
        (8, MOD.CODE_FIRE_AND_FORGET),
    ]


def test_taskgroup_as_binding_exempts_loop_like_names_until_exit_or_rebind():
    src = """
    import asyncio
    import asyncio as aio
    from asyncio import TaskGroup as TG

    async def safe_taskgroups():
        async with asyncio.TaskGroup() as running_loop:
            running_loop.create_task(work())
            async def nested_spawn():
                running_loop.create_task(work())
        async with aio.TaskGroup() as event_loop:
            event_loop.create_task(work())
        async with TG() as my_loop:
            my_loop.create_task(work())

    async def flagged_after_exit_or_rebind(loop):
        async with asyncio.TaskGroup() as running_loop:
            running_loop.create_task(work())
            running_loop = loop
            running_loop.create_task(work())
        running_loop.create_task(work())

    async def flagged_when_taskgroup_ctor_shadowed(TG):
        async with TG() as running_loop:
            running_loop.create_task(work())

    def plain_loop_still_flagged(running_loop):
        running_loop.create_task(work())
    """
    out = _violations(src)
    assert [(ln, code) for ln, _col, code, _msg in out] == [
        (19, MOD.CODE_FIRE_AND_FORGET),
        (20, MOD.CODE_FIRE_AND_FORGET),
        (24, MOD.CODE_FIRE_AND_FORGET),
        (27, MOD.CODE_FIRE_AND_FORGET),
    ]


def test_eager_annotations_in_while_loop_flagged_unless_future_annotations():
    eager_src = """
    import asyncio

    async def outer(q, ev, ws):
        while True:
            def helper(
                x: await asyncio.wait_for(q.get(), 1),
                *a: await asyncio.wait_for(ev.wait(), 1),
                **kw: await asyncio.wait_for(ws.recv(), 1),
            ) -> await asyncio.wait_for(q.get(), 1):
                pass

            async def body_isolated():
                await asyncio.wait_for(q.get(), 1)
    """
    eager_out = _violations(eager_src)
    assert [(ln, code) for ln, _col, code, _msg in eager_out] == [
        (6, MOD.CODE_WAIT_FOR_LOOP),
        (7, MOD.CODE_WAIT_FOR_LOOP),
        (8, MOD.CODE_WAIT_FOR_LOOP),
        (9, MOD.CODE_WAIT_FOR_LOOP),
    ]

    postponed_src = """
    from __future__ import annotations
    import asyncio

    async def outer(q, ev):
        while True:
            def helper(
                x: await asyncio.wait_for(q.get(), 1) = await asyncio.wait_for(ev.wait(), 1),
            ) -> await asyncio.wait_for(q.get(), 1):
                pass
    """
    postponed_out = _violations(postponed_src)
    assert [(ln, code) for ln, _col, code, _msg in postponed_out] == [
        (7, MOD.CODE_WAIT_FOR_LOOP),
    ]
    # Confirm the flagged call on line 7 is the eager default (ev.wait), not the annotation (q.get).
    assert "...wait()" in postponed_out[0][3]


def test_if_else_branches_isolate_alias_mutations_and_merge_reachable_aliases():
    src = """
    import asyncio as aio

    if use_alt:
        import math as aio
    elif use_other:
        import json as aio
    else:
        async def worker_else(q):
            while True:
                await aio.wait_for(q.get(), 1)

    async def worker_after_partial_shadow(q):
        while True:
            await aio.wait_for(q.get(), 1)

    if use_alt:
        import math as aio
    else:
        import json as aio

    async def worker_after_full_shadow(q):
        while True:
            await aio.wait_for(q.get(), 1)

    async def branch_taskgroup_rebind(flag, loop):
        import asyncio
        async with asyncio.TaskGroup() as running_loop:
            if flag:
                running_loop = loop
            running_loop.create_task(work())
    """
    out = _violations(src)
    assert [(ln, code) for ln, _col, code, _msg in out] == [
        (10, MOD.CODE_WAIT_FOR_LOOP),
        (14, MOD.CODE_WAIT_FOR_LOOP),
        (30, MOD.CODE_FIRE_AND_FORGET),
    ]


# ---------------------------------------------------------------------------
# Rule 2: ASYNC_FIRE_AND_FORGET — true positives
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stmt", "expected_label"),
    [
        ("asyncio.create_task(work())", "asyncio.create_task()"),
        ("loop.create_task(work())", "loop.create_task()"),
        ("self._loop.create_task(work())", "loop.create_task()"),
        ("running_loop.create_task(work())", "loop.create_task()"),
        ("asyncio.get_running_loop().create_task(work())", "loop.create_task()"),
        ("asyncio.get_event_loop().create_task(work())", "loop.create_task()"),
        ("asyncio.ensure_future(work())", "asyncio.ensure_future()"),
        ("_rt.asyncio.create_task(work())", "asyncio.create_task()"),
        ("_mb.asyncio.ensure_future(work())", "asyncio.ensure_future()"),
    ],
)
def test_flags_bare_fire_and_forget_task_calls(stmt: str, expected_label: str):
    src = f"""
    import asyncio

    def trigger(self, loop, running_loop, _rt, _mb):
        {stmt}
    """
    out = _violations(src)
    assert len(out) == 1
    lineno, _col, code, msg = out[0]
    assert lineno == 4
    assert code == MOD.CODE_FIRE_AND_FORGET
    assert expected_label in msg


def test_flags_direct_import_aliases_for_fire_and_forget():
    src = """
    import asyncio as aio
    from asyncio import create_task, ensure_future as ef

    def trigger():
        aio.create_task(work())
        create_task(work())
        ef(work())
    """
    out = _violations(src)
    assert [(ln, code) for ln, _col, code, _msg in out] == [
        (5, MOD.CODE_FIRE_AND_FORGET),
        (6, MOD.CODE_FIRE_AND_FORGET),
        (7, MOD.CODE_FIRE_AND_FORGET),
    ]


# ---------------------------------------------------------------------------
# Rule 2: ASYNC_FIRE_AND_FORGET — true negatives
# ---------------------------------------------------------------------------


def test_allows_retained_returned_awaited_passed_yielded_and_taskgroup_tasks():
    src = """
    import asyncio

    async def safe_patterns(loop, tasks, sink, tg, group, scheduler):
        task = asyncio.create_task(work())
        typed_task: asyncio.Task = asyncio.create_task(work())
        tasks.add(asyncio.create_task(work()))
        tasks.append(loop.create_task(work()))
        sink(asyncio.ensure_future(work()))
        await asyncio.ensure_future(work())
        await asyncio.create_task(work())
        async with asyncio.TaskGroup() as local_tg:
            local_tg.create_task(work())
        tg.create_task(work())
        group.create_task(work())
        scheduler.create_task(work())
        return asyncio.create_task(work())

    def gen():
        yield asyncio.create_task(work())
        yield asyncio.ensure_future(work())

    def custom_helper(create_task):
        create_task(work())
    """
    assert _violations(src) == []


# ---------------------------------------------------------------------------
# noqa suppression (both rules)
# ---------------------------------------------------------------------------


def test_noqa_suppression_variants_and_strict_code_matching():
    src = """
    import asyncio

    async def suppressed(ev):
        while True:
            await asyncio.wait_for(ev.wait(), timeout=1.0)  # noqa: ASYNC_WAIT_FOR_LOOP  # legacy
            await asyncio.wait_for(ev.wait(), timeout=1.0)  # noqa: ASYNC_WAIT_FOR_LOOP - reason
            await asyncio.wait_for(
                ev.wait(),
                timeout=1.0,
            )  # noqa: F401, ASYNC_WAIT_FOR_LOOP
            await asyncio.wait_for(ev.wait(), timeout=1.0)  # noqa
        asyncio.create_task(work())  # noqa: ASYNC_FIRE_AND_FORGET  # tracked externally
        asyncio.ensure_future(work())  # noqa: ASYNC_FIRE_AND_FORGET -- rationale
        asyncio.create_task(
            work(),
        )  # noqa: ASYNC_FIRE_AND_FORGET

    async def not_suppressed(ev):
        while True:
            await asyncio.wait_for(ev.wait(), timeout=1.0)  # noqa: ASYNC_FIRE_AND_FORGET
        asyncio.create_task(work())  # noqa: ASYNC_WAIT_FOR_LOOP
        asyncio.create_task(log("# noqa: ASYNC_FIRE_AND_FORGET"))
    """
    out = _violations(src)
    assert [(ln, code) for ln, _col, code, _msg in out] == [
        (20, MOD.CODE_WAIT_FOR_LOOP),
        (21, MOD.CODE_FIRE_AND_FORGET),
        (22, MOD.CODE_FIRE_AND_FORGET),
    ]


# ---------------------------------------------------------------------------
# Diff gate (in-memory)
# ---------------------------------------------------------------------------


def test_changed_lines_gate_flags_only_overlapping_spans():
    src = """
    import asyncio

    async def handler(ev):
        while True:
            await asyncio.wait_for(ev.wait(), timeout=1.0)
            await asyncio.wait_for(
                ev.wait(),
                timeout=2.0,
            )
        asyncio.create_task(old_bg())
        asyncio.create_task(new_bg())
    """
    # Touch line 8 (middle of multiline wait_for) and line 11 (new_bg).
    out = _violations(src, changed_lines={8, 11})
    assert [(ln, code) for ln, _col, code, _msg in out] == [
        (6, MOD.CODE_WAIT_FOR_LOOP),
        (11, MOD.CODE_FIRE_AND_FORGET),
    ]


# ---------------------------------------------------------------------------
# Path exclusions & explicit paths mode
# ---------------------------------------------------------------------------


def test_default_exclusions_skip_tests_and_plugin_payloads_but_cover_core_packages():
    assert MOD._is_excluded(MOD.REPO_ROOT / "tests" / "unit" / "test_x.py")
    assert MOD._is_excluded(MOD.REPO_ROOT / "plugin" / "tests" / "test_y.py")
    assert MOD._is_excluded(MOD.REPO_ROOT / "plugin" / "plugins" / "demo" / "main.py")
    assert MOD._is_excluded(MOD.REPO_ROOT / "deps" / "vendor" / "mod.py")

    for covered in (
        "app/main_server/web_app.py",
        "main_logic/core/lifecycle.py",
        "main_routers/system_router.py",
        "memory/store.py",
        "nekopower/runtime/session.py",
        "services/chat_sync/runtime.py",
        "utils/event_loop_watchdog.py",
        "plugin/core/host.py",
        "plugin/server/app.py",
        "plugin/sdk/client.py",
        "utils/tests.py",
    ):
        assert not MOD._is_excluded(MOD.REPO_ROOT / covered), covered


def test_explicit_directory_skips_tests_and_plugin_plugins_unless_explicitly_passed(
    tmp_path: Path, monkeypatch, capsys
):
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "plugin" / "tests").mkdir(parents=True)
    (repo / "plugin" / "plugins" / "demo").mkdir(parents=True)
    (repo / "nekopower" / "runtime").mkdir(parents=True)

    bad_src = "import asyncio\n\ndef f():\n    asyncio.create_task(work())\n"
    (repo / "tests" / "test_fixture.py").write_text(bad_src, encoding="utf-8")
    (repo / "plugin" / "tests" / "test_plugin.py").write_text(bad_src, encoding="utf-8")
    plugin_file = repo / "plugin" / "plugins" / "demo" / "main.py"
    plugin_file.write_text(bad_src, encoding="utf-8")
    runtime_file = repo / "nekopower" / "runtime" / "worker.py"
    runtime_file.write_text(bad_src, encoding="utf-8")

    monkeypatch.setattr(MOD, "REPO_ROOT", repo)

    # Full scan of repo root only flags nekopower/runtime/worker.py.
    assert MOD.main(["--full"]) == 1
    out = capsys.readouterr().out
    assert "nekopower/runtime/worker.py:4:5  ASYNC_FIRE_AND_FORGET" in out
    assert "test_fixture.py" not in out
    assert "test_plugin.py" not in out
    assert "plugin/plugins/demo/main.py" not in out

    # Explicitly passing the plugin directory or file opts in to scanning it.
    assert MOD.main([str(repo / "plugin" / "plugins" / "demo")]) == 1
    out2 = capsys.readouterr().out
    assert "plugin/plugins/demo/main.py:4:5  ASYNC_FIRE_AND_FORGET" in out2

    assert MOD.main([str(plugin_file)]) == 1
    out3 = capsys.readouterr().out
    assert "plugin/plugins/demo/main.py:4:5  ASYNC_FIRE_AND_FORGET" in out3


def test_repo_under_excluded_parent_name_still_scans_files(
    tmp_path: Path, monkeypatch, capsys
):
    """Checkout placed under a parent named ``.claude`` or ``tests`` must not scan 0 files."""
    repo = tmp_path / ".claude" / "tests" / "worktree"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "bad.py").write_text(
        "import asyncio\nasyncio.create_task(work())\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(MOD, "REPO_ROOT", repo)
    assert MOD.main(["--full"]) == 1
    assert "app/bad.py:2:1  ASYNC_FIRE_AND_FORGET" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# BOM, SyntaxError, and null-byte resilience
# ---------------------------------------------------------------------------


def test_handles_utf8_bom_syntax_error_and_null_bytes_gracefully(
    tmp_path: Path, monkeypatch, capsys
):
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)

    # UTF-8 BOM file with a real violation on line 1.
    bom_bad = repo / "pkg" / "bom_bad.py"
    bom_bad.write_bytes(b"\xef\xbb\xbfasyncio.create_task(work())\n")

    # UTF-8 BOM file suppressed by noqa on line 1.
    bom_ok = repo / "pkg" / "bom_ok.py"
    bom_ok.write_bytes(
        b"\xef\xbb\xbfasyncio.create_task(work())  # noqa: ASYNC_FIRE_AND_FORGET\n"
    )

    # Invalid syntax file.
    syntax_err = repo / "pkg" / "broken.py"
    syntax_err.write_bytes(b"def broken(:\n    pass\n")

    # Null-byte file triggers ValueError in ast.parse().
    null_bytes = repo / "pkg" / "nulls.py"
    null_bytes.write_bytes(b"x = 1\x00\n")

    # Non-Python file is ignored.
    (repo / "pkg" / "notes.md").write_text("asyncio.create_task(x())\n", encoding="utf-8")

    monkeypatch.setattr(MOD, "REPO_ROOT", repo)
    assert MOD.main([str(bom_ok), str(syntax_err), str(null_bytes)]) == 0
    err = capsys.readouterr().err
    assert "broken.py" in err
    assert "nulls.py" in err

    assert MOD.main([str(bom_bad)]) == 1
    out = capsys.readouterr().out
    assert "pkg/bom_bad.py:1:1  ASYNC_FIRE_AND_FORGET" in out


# ---------------------------------------------------------------------------
# Diff-only mode (--base) with a temporary git repository
# ---------------------------------------------------------------------------


def test_diff_mode_ignores_preexisting_violation_and_flags_newly_added(
    tmp_path: Path, monkeypatch, capsys
):
    _init_git_repo(tmp_path, monkeypatch)
    mod_file = tmp_path / "pkg" / "worker.py"
    mod_file.parent.mkdir(parents=True)
    mod_file.write_text(
        "import asyncio\n\n"
        "async def legacy(ev):\n"
        "    while True:\n"
        "        await asyncio.wait_for(ev.wait(), timeout=1.0)\n"
        "    asyncio.create_task(old_job())\n\n"
        "def keep_me():\n"
        "    return 1\n",
        encoding="utf-8",
    )
    deleted_file = tmp_path / "pkg" / "to_delete.py"
    deleted_file.write_text(
        "import asyncio\nasyncio.create_task(gone())\n",
        encoding="utf-8",
    )
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "checkout", "-q", "-b", "feat")

    # First commit: edit only unrelated lines, delete a file, add a markdown file.
    mod_file.write_text(
        "import asyncio\n\n"
        "async def legacy(ev):\n"
        "    while True:\n"
        "        await asyncio.wait_for(ev.wait(), timeout=1.0)\n"
        "    asyncio.create_task(old_job())\n\n"
        "def keep_me():\n"
        "    return 2\n",
        encoding="utf-8",
    )
    deleted_file.unlink()
    (tmp_path / "README.md").write_text("docs update\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "unrelated edit and deletion")

    monkeypatch.setattr(MOD, "REPO_ROOT", tmp_path)
    assert MOD.main(["--base", "main"]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""

    # Second commit: add one violation of each rule + one violation under tests/.
    mod_file.write_text(
        "import asyncio\n\n"
        "async def legacy(ev):\n"
        "    while True:\n"
        "        await asyncio.wait_for(ev.wait(), timeout=1.0)\n"
        "    asyncio.create_task(old_job())\n\n"
        "async def fresh(q):\n"
        "    while True:\n"
        "        await asyncio.wait_for(q.get(), timeout=1.0)\n"
        "    asyncio.create_task(new_job())\n",
        encoding="utf-8",
    )
    test_file = tmp_path / "tests" / "test_worker.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text(
        "import asyncio\nasyncio.create_task(test_only())\n",
        encoding="utf-8",
    )
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "add new pitfalls")

    assert MOD.main(["--base", "main"]) == 1
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 2
    assert "pkg/worker.py:10:15  ASYNC_WAIT_FOR_LOOP" in lines[0]
    assert "pkg/worker.py:11:5  ASYNC_FIRE_AND_FORGET" in lines[1]
    assert "test_worker.py" not in out


def test_diff_mode_rename_preserves_exemption_and_promotion_from_tests_checks_all(
    tmp_path: Path, monkeypatch, capsys
):
    _init_git_repo(tmp_path, monkeypatch)
    old_mod = tmp_path / "pkg" / "old_name.py"
    old_mod.parent.mkdir(parents=True)
    old_mod.write_text(
        "import asyncio\n\ndef f():\n    asyncio.create_task(legacy())\n",
        encoding="utf-8",
    )
    test_mod = tmp_path / "tests" / "helper.py"
    test_mod.parent.mkdir(parents=True)
    test_mod.write_text(
        "import asyncio\n\ndef g():\n    asyncio.create_task(promoted())\n",
        encoding="utf-8",
    )
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "checkout", "-q", "-b", "feat")

    # Pure rename within enforced code: should pass.
    new_mod = tmp_path / "pkg" / "new_name.py"
    old_mod.rename(new_mod)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "pure rename")

    monkeypatch.setattr(MOD, "REPO_ROOT", tmp_path)
    assert MOD.main(["--base", "main"]) == 0

    # Promote a file from tests/ into utils/: must be checked.
    promoted = tmp_path / "utils" / "helper.py"
    promoted.parent.mkdir(parents=True)
    test_mod.rename(promoted)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "promote helper")

    assert MOD.main(["--base", "main"]) == 1
    out = capsys.readouterr().out
    assert "utils/helper.py:4:5  ASYNC_FIRE_AND_FORGET" in out
    assert "new_name.py" not in out


def test_diff_mode_handles_unrelated_history_like_shallow_clone(
    tmp_path: Path, monkeypatch, capsys
):
    _init_git_repo(tmp_path, monkeypatch)
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "main commit")

    # Orphan branch has no common ancestor with main (mirrors a shallow clone).
    _git(tmp_path, "checkout", "-q", "--orphan", "shallow-head")
    (tmp_path / "b.py").write_text(
        "import asyncio\nasyncio.create_task(work())\n",
        encoding="utf-8",
    )
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "orphan commit")

    monkeypatch.setattr(MOD, "REPO_ROOT", tmp_path)
    # Explicit --base must fail non-zero rather than silently passing.
    assert MOD.main(["--base", "main"]) == 2
    assert "no common ancestor" in capsys.readouterr().err

    # Omitted --base (default local invocation) still skips cleanly with exit 0.
    monkeypatch.setenv("PY311_ASYNC_PITFALLS_BASE", "main")
    assert MOD.main([]) == 0
    assert "skipping" in capsys.readouterr().err


def test_diff_mode_allows_explicit_excluded_paths_without_widening_repo_root(
    tmp_path: Path, monkeypatch, capsys
):
    _init_git_repo(tmp_path, monkeypatch)
    (tmp_path / "app").mkdir(parents=True)
    (tmp_path / "app" / "ok.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "checkout", "-q", "-b", "feat")

    bad_src = "import asyncio\nasyncio.create_task(work())\n"
    (tmp_path / "tests").mkdir(parents=True)
    (tmp_path / "tests" / "test_worker.py").write_text(bad_src, encoding="utf-8")
    (tmp_path / "plugin" / "plugins" / "demo").mkdir(parents=True)
    (tmp_path / "plugin" / "plugins" / "demo" / "main.py").write_text(
        bad_src, encoding="utf-8"
    )
    (tmp_path / "app" / "ok.py").write_text("x = 2\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "add violations in excluded trees")

    monkeypatch.setattr(MOD, "REPO_ROOT", tmp_path)

    # Default diff mode, repo root '.', and non-excluded parent 'plugin' keep exclusions.
    assert MOD.main(["--base", "main"]) == 0
    assert MOD.main(["--base", "main", "."]) == 0
    assert MOD.main(["--base", "main", "plugin"]) == 0
    capsys.readouterr()

    # Explicitly targeting an excluded file or subtree opts in to diff scanning.
    assert MOD.main(["--base", "main", "tests/test_worker.py"]) == 1
    assert "tests/test_worker.py:2:1  ASYNC_FIRE_AND_FORGET" in capsys.readouterr().out

    assert MOD.main(["--base", "main", "tests"]) == 1
    assert "tests/test_worker.py:2:1  ASYNC_FIRE_AND_FORGET" in capsys.readouterr().out

    assert MOD.main(["--base", "main", "plugin/plugins/demo"]) == 1
    assert (
        "plugin/plugins/demo/main.py:2:1  ASYNC_FIRE_AND_FORGET"
        in capsys.readouterr().out
    )


def test_diff_mode_reads_head_snapshot_despite_unstaged_edits_or_deletion(
    tmp_path: Path, monkeypatch, capsys
):
    _init_git_repo(tmp_path, monkeypatch)
    (tmp_path / "pkg").mkdir(parents=True)
    (tmp_path / "pkg" / "init.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "checkout", "-q", "-b", "feat")

    worker = tmp_path / "pkg" / "worker.py"
    worker.write_text(
        "import asyncio\nasyncio.create_task(work())\n",
        encoding="utf-8",
    )
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "add worker violation on line 2")

    monkeypatch.setattr(MOD, "REPO_ROOT", tmp_path)

    # Insert an unstaged comment shifting the working-tree call to line 3.
    worker.write_text(
        "# unstaged working-tree comment\nimport asyncio\nasyncio.create_task(work())\n",
        encoding="utf-8",
    )
    assert MOD.main(["--base", "main"]) == 1
    out = capsys.readouterr().out
    assert "pkg/worker.py:2:1  ASYNC_FIRE_AND_FORGET" in out

    # Explicit non-diff scan still reads the working tree (line 3).
    assert MOD.main([str(worker)]) == 1
    wt_out = capsys.readouterr().out
    assert "pkg/worker.py:3:1  ASYNC_FIRE_AND_FORGET" in wt_out

    # Unstaged working-tree deletion still scans the committed HEAD snapshot.
    worker.unlink()
    assert MOD.main(["--base", "main"]) == 1
    del_out = capsys.readouterr().out
    assert "pkg/worker.py:2:1  ASYNC_FIRE_AND_FORGET" in del_out


# ---------------------------------------------------------------------------
# CLI smoke & strict stdout encoding
# ---------------------------------------------------------------------------


def test_cli_diff_mode_empty_diff_exits_zero_with_no_noise():
    result = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--base", "HEAD"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == ""
    assert result.stderr == ""


def test_cli_explicit_missing_base_ref_fails_nonzero_while_omitted_default_skips(
    tmp_path: Path, monkeypatch, capsys
):
    result = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--base", "no-such-ref-xyz"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "not found" in result.stderr

    # Omitted --base falls back to env/default and skips cleanly when absent.
    _init_git_repo(tmp_path, monkeypatch)
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    monkeypatch.setattr(MOD, "REPO_ROOT", tmp_path)
    monkeypatch.setenv("PY311_ASYNC_PITFALLS_BASE", "no-such-ref-xyz")
    assert MOD.main([]) == 0
    assert "skipping" in capsys.readouterr().err


def test_report_escapes_surrogate_paths_for_strict_stdout(monkeypatch):
    buf = io.BytesIO()
    strict_stdout = io.TextIOWrapper(buf, encoding="utf-8", errors="strict")
    monkeypatch.setattr(sys, "stdout", strict_stdout)

    surrogate_path = MOD.REPO_ROOT / "pkg" / "bad\udcff.py"
    assert (
        MOD._report(
            surrogate_path,
            [(3, 5, MOD.CODE_FIRE_AND_FORGET, "msg")],
        )
        == 1
    )
    strict_stdout.flush()

    rendered = buf.getvalue().decode("utf-8")
    assert "pkg/bad\\xff.py:3:5  ASYNC_FIRE_AND_FORGET  msg" in rendered
