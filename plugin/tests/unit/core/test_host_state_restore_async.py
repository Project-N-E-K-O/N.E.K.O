from __future__ import annotations

import ast
from pathlib import Path


def _is_restore_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (isinstance(func, ast.Name) and func.id == "restore_frozen_plugin_state") or (
        isinstance(func, ast.Attribute) and func.attr == "restore_frozen_plugin_state"
    )


def _is_asyncio_run_restore(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    is_asyncio_run = (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "asyncio"
        and func.attr == "run"
    )
    return is_asyncio_run and bool(node.args) and _is_restore_call(node.args[0])


def test_host_uses_async_state_restore_calls() -> None:
    core_dir = Path(__file__).resolve().parent.parent.parent.parent / "core"
    kernel_path = core_dir / "tenant_kernel.py"
    runner_path = core_dir / "child_runner.py"
    worker_path = core_dir / "shared_worker.py"

    kernel_text = kernel_path.read_text(encoding="utf-8")
    runner_tree = ast.parse(runner_path.read_text(encoding="utf-8"), filename=str(runner_path))
    worker_tree = ast.parse(worker_path.read_text(encoding="utf-8"), filename=str(worker_path))

    assert "await state_persistence.has_saved_state()" in kernel_text
    assert "await state_persistence.load(instance)" in kernel_text
    assert "await state_persistence.clear()" in kernel_text

    # child_runner.py must execute restore_frozen_plugin_state via asyncio.run(...),
    # never as an unawaited bare call.
    assert any(_is_asyncio_run_restore(node) for node in ast.walk(runner_tree)), (
        "child_runner.py must execute restore_frozen_plugin_state(...) via asyncio.run(...)"
    )

    # shared_worker.py must await restore_frozen_plugin_state(...).
    assert any(
        isinstance(node, ast.Await) and _is_restore_call(node.value)
        for node in ast.walk(worker_tree)
    ), "shared_worker.py must await restore_frozen_plugin_state(...)"
