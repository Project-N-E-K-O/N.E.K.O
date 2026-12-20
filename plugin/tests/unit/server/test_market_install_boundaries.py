"""Keep Market task ownership on the application side of the HTTP boundary."""
from __future__ import annotations

import ast
import inspect
from importlib.util import resolve_name
from pathlib import Path

import pytest

from plugin.server.application.plugins import market_install

pytestmark = pytest.mark.plugin_unit

_APPLICATION = Path(market_install.__file__).parent
_ROUTES = Path(__file__).resolve().parents[3] / "server" / "routes"


def _imports(path: Path):
    package = ".".join((market_install.__name__, *path.parent.relative_to(_APPLICATION).parts))
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            # Includes imports inside functions and "from ... import routes".
            module = resolve_name("." * node.level + (node.module or ""), package)
            for alias in node.names:
                yield node.lineno, module + "." + alias.name


def test_market_application_cannot_reach_back_into_the_http_layer():
    forbidden = ("plugin.server.routes", "fastapi", "starlette")
    imports = [
        f"{path.name}:{line} imports {module}"
        for path in sorted(_APPLICATION.rglob("*.py"))
        for line, module in _imports(path)
        if any(module == root or module.startswith(root + ".") for root in forbidden)
    ]
    assert not imports, imports


def test_market_adapters_do_not_write_task_lifecycle_or_commit_packages():
    # HTTP transport may report bytes and sources, but only the queue/worker
    # may publish a stage, settle a decision or enter the replacement transaction.
    writes = {
        "status", "stage", "completed_at", "cancel_requested", "rollback",
        "_upgrade_decision", "_upgrade_deadline", "_upgrade_base_fingerprint",
    }
    application_calls = {
        "_set_task_stage", "set_stage",
        "upload_and_install", "install_or_replace", "build_installation_transaction",
        "_extract_single_plugin_into_dir_sync", "record_market_install", "record_market_upgrade",
    }
    violations = []
    for path in (_ROUTES / "market_bridge.py", *sorted(_ROUTES.glob("_market_bridge_*.py"))):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name in application_calls:
                    violations.append(f"{path.name}:{node.lineno} calls {name}")
                if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                    owner = func.value.id
                    if owner in {"_tasks", "_task_workers"} and name in {"update", "clear", "pop", "setdefault"}:
                        violations.append(f"{path.name}:{node.lineno} calls {owner}.{name}")
                    if owner == "task" and name == "update":
                        keys = {kw.arg for kw in node.keywords}
                        for arg in node.args:
                            if isinstance(arg, ast.Dict):
                                keys.update(key.value for key in arg.keys if isinstance(key, ast.Constant))
                        if keys & writes:
                            violations.append(f"{path.name}:{node.lineno} updates {sorted(keys & writes)}")
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)):
                base = node.value
                name = base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "")
                if name in {"_tasks", "_task_workers"} or (
                    name == "task" and isinstance(node.slice, ast.Constant) and node.slice.value in writes
                ):
                    violations.append(f"{path.name}:{node.lineno} writes {ast.unparse(node)}")
    assert not violations, violations


def test_market_bridge_uses_the_application_queue_and_transaction():
    from plugin.server.application.plugins.market_install import replacement
    from plugin.server.application.plugins.market_install.preview import MarketUpgradePreview
    from plugin.server.application.plugins.market_install.queue import MarketInstallQueue
    from plugin.server.application.plugins.market_install.source import MarketInstallRequest
    from plugin.server.routes import market_bridge

    queue = market_bridge._install_queue()
    assert isinstance(queue, MarketInstallQueue)
    assert queue.tasks is market_bridge._tasks
    assert queue.workers is market_bridge._task_workers
    assert queue.execute is market_bridge._execute_install
    assert market_bridge.MarketInstallRequest is MarketInstallRequest
    assert market_bridge.MarketUpgradePreview is MarketUpgradePreview
    transaction = inspect.unwrap(market_bridge._replace_market_plugin_transaction)
    assert inspect.getmodule(transaction) is replacement
