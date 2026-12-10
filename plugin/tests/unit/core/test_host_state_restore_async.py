from __future__ import annotations

from pathlib import Path


def test_host_uses_async_state_restore_calls() -> None:
    core_dir = Path(__file__).resolve().parent.parent.parent.parent / "core"
    kernel_text = (core_dir / "tenant_kernel.py").read_text(encoding="utf-8")
    runner_text = (core_dir / "child_runner.py").read_text(encoding="utf-8")
    worker_text = (core_dir / "shared_worker.py").read_text(encoding="utf-8")

    assert "await state_persistence.has_saved_state()" in kernel_text
    assert "await state_persistence.load(instance)" in kernel_text
    assert "await state_persistence.clear()" in kernel_text
    assert "asyncio.run(\n                restore_frozen_plugin_state(" in runner_text or "restore_frozen_plugin_state(" in runner_text
    assert "await restore_frozen_plugin_state(" in worker_text
