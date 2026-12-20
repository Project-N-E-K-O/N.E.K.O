"""AST boundary guard for direct host imports inside ``plugin/sdk`` and reply-tail URL injection tests."""

from __future__ import annotations

import ast
import builtins
from dataclasses import dataclass
import inspect
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2 as httpx
import pytest

from plugin.sdk.plugin import activity as sdk_activity
from plugin.sdk.shared.core.context import SdkContext
from plugin.sdk.shared.core import reply_tail as sdk_reply_tail

pytestmark = pytest.mark.plugin_unit

REPO_ROOT = Path(__file__).resolve().parents[4]
SDK_ROOT = REPO_ROOT / "plugin" / "sdk"
SURFACE_MAP_PATH = (
    REPO_ROOT
    / ".agent"
    / "skills"
    / "neko-plugin"
    / "references"
    / "plugin-system-surface-map.md"
)

FORBIDDEN_HOST_TOP_MODULES = frozenset({
    "main_logic",
    "utils",
    "config",
    "app",
    "memory",
    "main_routers",
})

# Tightly scoped allowlist of pre-existing host imports inside ``plugin/sdk``.
# Keyed by (sdk-relative POSIX path, exact imported module) so any new host
# import — even inside an already-allowlisted file — fails immediately, and
# removing a legacy import forces this allowlist to shrink as well.
ALLOWED_HOST_IMPORTS: frozenset[tuple[str, str]] = frozenset({
    # Legacy host activity signal bridge
    ("plugin/activity.py", "main_logic.activity"),
    ("plugin/activity.py", "main_logic.activity.state_machine"),
    ("plugin/activity.py", "utils.preferences"),
    # Reply-tail lazy config fallback (when host_ctx omits injected base URLs)
    # and signed loopback HTTP client hooks
    ("shared/core/reply_tail.py", "config"),
    ("shared/core/reply_tail.py", "config.network"),
    ("shared/core/reply_tail.py", "utils.internal_http_client"),
    # Pre-existing shared helpers in utils/
    ("shared/core/cards.py", "utils.plugin_card_fields"),
    ("shared/core/models.py", "utils.internal_http_client"),
    ("shared/storage/state.py", "utils.file_utils"),
})

# Allowlisted imports that must remain lazy (inside function bodies) so merely
# importing SDK modules never eagerly pulls host/config modules.
LAZY_ONLY_HOST_IMPORTS: frozenset[tuple[str, str]] = frozenset({
    ("plugin/activity.py", "main_logic.activity"),
    ("plugin/activity.py", "main_logic.activity.state_machine"),
    ("plugin/activity.py", "utils.preferences"),
    ("shared/core/reply_tail.py", "config"),
    ("shared/core/reply_tail.py", "config.network"),
    ("shared/core/reply_tail.py", "utils.internal_http_client"),
    ("shared/core/models.py", "utils.internal_http_client"),
})


@dataclass(frozen=True, slots=True)
class _HostImportHit:
    rel_path: str
    lineno: int
    module: str
    top_module: str
    in_function: bool


class _HostImportVisitor(ast.NodeVisitor):
    def __init__(self, rel_path: str) -> None:
        self.rel_path = rel_path
        self.hits: list[_HostImportHit] = []
        self._function_depth = 0

    def _record_if_forbidden(self, module_name: str, lineno: int) -> None:
        top = module_name.split(".", 1)[0]
        if top in FORBIDDEN_HOST_TOP_MODULES:
            self.hits.append(
                _HostImportHit(
                    rel_path=self.rel_path,
                    lineno=lineno,
                    module=module_name,
                    top_module=top,
                    in_function=self._function_depth > 0,
                )
            )

    def _visit_function_def(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        # Decorators, type parameters, defaults, and annotations are evaluated
        # in the enclosing scope at definition time, not lazily inside the body.
        for decorator in node.decorator_list:
            self.visit(decorator)
        for type_param in getattr(node, "type_params", ()):
            self.visit(type_param)
        self.visit(node.args)
        if node.returns is not None:
            self.visit(node.returns)

        self._function_depth += 1
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self._function_depth -= 1

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function_def(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function_def(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        # Lambda defaults are evaluated in the enclosing scope; only the body is deferred.
        self.visit(node.args)
        self._function_depth += 1
        try:
            self.visit(node.body)
        finally:
            self._function_depth -= 1

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._record_if_forbidden(alias.name, node.lineno)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level == 0 and node.module:
            self._record_if_forbidden(node.module, node.lineno)

    def visit_Call(self, node: ast.Call) -> None:
        callee_name: str | None = None
        if isinstance(node.func, ast.Name):
            callee_name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            callee_name = node.func.attr

        if callee_name in {"import_module", "__import__"} and node.args:
            first_arg = node.args[0]
            if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str):
                self._record_if_forbidden(first_arg.value, node.lineno)
        self.generic_visit(node)


def _scan_host_imports(source: str, rel_path: str) -> list[_HostImportHit]:
    tree = ast.parse(source, filename=rel_path)
    visitor = _HostImportVisitor(rel_path)
    visitor.visit(tree)
    return visitor.hits


def _find_eager_lazy_only_violations(hits: list[_HostImportHit]) -> list[str]:
    return [
        f"{hit.rel_path}:{hit.lineno} ({hit.module})"
        for hit in hits
        if (hit.rel_path, hit.module) in LAZY_ONLY_HOST_IMPORTS and not hit.in_function
    ]


def _discover_sdk_python_files() -> list[Path]:
    assert SDK_ROOT.is_dir(), f"SDK root not found: {SDK_ROOT}"
    files = sorted(
        path
        for path in SDK_ROOT.rglob("*.py")
        if path.is_file() and "__pycache__" not in path.relative_to(SDK_ROOT).parts
    )
    assert len(files) >= 50, f"Expected >= 50 SDK python files, found only {len(files)}"
    return files


@pytest.mark.parametrize(
    ("snippet", "expected_module", "expected_in_function"),
    [
        ("import main_logic.activity\n", "main_logic.activity", False),
        ("from config import MAIN_SERVER_PORT\n", "config", False),
        ("from utils.preferences import load_global_conversation_settings\n", "utils.preferences", False),
        ("import app.main_server\n", "app.main_server", False),
        ("from memory.store import MemoryStore\n", "memory.store", False),
        ("from main_routers import tool_router\n", "main_routers", False),
        (
            "def helper():\n    from config.network import resolve_user_plugin_base\n",
            "config.network",
            True,
        ),
        (
            "async def handler():\n    import importlib\n    importlib.import_module('main_logic.core')\n",
            "main_logic.core",
            True,
        ),
        (
            "def loader():\n    __import__('memory.timeindex')\n",
            "memory.timeindex",
            True,
        ),
    ],
)
def test_ast_scanner_catches_forbidden_host_imports(
    snippet: str,
    expected_module: str,
    expected_in_function: bool,
) -> None:
    hits = _scan_host_imports(snippet, "synthetic.py")
    assert [(h.module, h.in_function) for h in hits] == [(expected_module, expected_in_function)]


@pytest.mark.parametrize(
    "snippet",
    [
        "from plugin.sdk.shared.core.types import Metadata\n",
        "from . import config\n",
        "from ..utils import helper\n",
        "import httpx\n",
        "config = {'port': 48911}\n",
        "import importlib\nimportlib.import_module('plugin.sdk.plugin')\n",
    ],
)
def test_ast_scanner_allows_non_host_imports(snippet: str) -> None:
    assert _scan_host_imports(snippet, "synthetic.py") == []


@pytest.mark.parametrize(
    ("snippet", "expected_hits"),
    [
        (
            "def helper(port=__import__('config').MAIN_SERVER_PORT):\n    return port\n",
            [("config", False)],
        ),
        (
            "def helper(*, port=__import__('config').MAIN_SERVER_PORT):\n    return port\n",
            [("config", False)],
        ),
        (
            "async def helper(port=__import__('config').MAIN_SERVER_PORT):\n    return port\n",
            [("config", False)],
        ),
        (
            "@__import__('config').dec\ndef helper():\n    return 1\n",
            [("config", False)],
        ),
        (
            "@importlib.import_module('config').dec\nasync def helper():\n    return 1\n",
            [("config", False)],
        ),
        (
            "def helper(x: __import__('config').Port) -> __import__('config.network').Url:\n    return x\n",
            [("config", False), ("config.network", False)],
        ),
        (
            (
                "def helper("
                "a: __import__('config').A, /, "
                "*args: __import__('config.network').B, "
                "k: __import__('config').C, "
                "**kw: __import__('config.network').D"
                "):\n    return a\n"
            ),
            [
                ("config", False),
                ("config.network", False),
                ("config", False),
                ("config.network", False),
            ],
        ),
        (
            "async def helper(x: __import__('config').Port) -> __import__('config.network').Url:\n    return x\n",
            [("config", False), ("config.network", False)],
        ),
        (
            "fn = lambda port=__import__('config').MAIN_SERVER_PORT: port\n",
            [("config", False)],
        ),
        (
            (
                "class Helper:\n"
                "    @__import__('config').dec\n"
                "    def run(self, port=__import__('config.network').DEFAULT_PORT):\n"
                "        import config\n"
                "        return port\n"
            ),
            [("config", False), ("config.network", False), ("config", True)],
        ),
    ],
)
def test_ast_scanner_flags_eager_imports_in_function_headers(
    snippet: str,
    expected_hits: list[tuple[str, bool]],
) -> None:
    hits = _scan_host_imports(snippet, "shared/core/reply_tail.py")
    assert [(h.module, h.in_function) for h in hits] == expected_hits
    assert len(_find_eager_lazy_only_violations(hits)) == sum(
        1 for _, in_fn in expected_hits if not in_fn
    )


@pytest.mark.parametrize(
    ("snippet", "expected_hits"),
    [
        (
            "def helper():\n    from config import MAIN_SERVER_PORT\n    return MAIN_SERVER_PORT\n",
            [("config", True)],
        ),
        (
            "async def helper():\n    from config.network import resolve_user_plugin_base\n    return resolve_user_plugin_base()\n",
            [("config.network", True)],
        ),
        (
            "fn = lambda: __import__('config').MAIN_SERVER_PORT\n",
            [("config", True)],
        ),
        (
            (
                "def outer():\n"
                "    def inner(port=__import__('config').MAIN_SERVER_PORT):\n"
                "        return port\n"
                "    return inner\n"
            ),
            [("config", True)],
        ),
    ],
)
def test_ast_scanner_allows_lazy_imports_inside_function_bodies(
    snippet: str,
    expected_hits: list[tuple[str, bool]],
) -> None:
    hits = _scan_host_imports(snippet, "shared/core/reply_tail.py")
    assert [(h.module, h.in_function) for h in hits] == expected_hits
    assert _find_eager_lazy_only_violations(hits) == []


def test_sdk_forbids_direct_host_imports_outside_allowlist() -> None:
    all_hits: list[_HostImportHit] = []
    for path in _discover_sdk_python_files():
        rel_path = path.relative_to(SDK_ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        all_hits.extend(_scan_host_imports(source, rel_path))

    found_pairs = {(hit.rel_path, hit.module) for hit in all_hits}
    unexpected = sorted(found_pairs - ALLOWED_HOST_IMPORTS)
    stale = sorted(ALLOWED_HOST_IMPORTS - found_pairs)

    assert not unexpected, (
        "Direct host imports outside the explicit allowlist are forbidden in plugin/sdk: "
        + ", ".join(
            f"{hit.rel_path}:{hit.lineno} ({hit.module})"
            for hit in all_hits
            if (hit.rel_path, hit.module) in unexpected
        )
    )
    assert not stale, (
        "Remove obsolete entries from ALLOWED_HOST_IMPORTS now that the SDK no longer imports them: "
        f"{stale}"
    )

    eager_violations = _find_eager_lazy_only_violations(all_hits)
    assert not eager_violations, (
        "Lazy-only host fallback imports must remain inside functions, not module scope: "
        f"{eager_violations}"
    )


def _block_reply_tail_config_imports(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def guarded_import(
        name: str,
        globals_: dict[str, Any] | None = None,
        locals_: dict[str, Any] | None = None,
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> Any:
        caller = globals_.get("__name__") if isinstance(globals_, dict) else None
        if (
            caller == "plugin.sdk.shared.core.reply_tail"
            and level == 0
            and (name == "config" or name.startswith("config."))
        ):
            raise AssertionError(
                f"reply_tail imported {name!r} despite host_ctx supplying injected base URLs"
            )
        return real_import(name, globals_, locals_, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", guarded_import)


def _patch_mock_httpx_client(monkeypatch: pytest.MonkeyPatch, respond: Any) -> None:
    real_client = httpx.AsyncClient

    class _MockAsyncClient(real_client):
        def __init__(self, **kwargs: Any) -> None:
            kwargs.setdefault("transport", httpx.MockTransport(respond))
            super().__init__(**kwargs)

    monkeypatch.setattr(sdk_reply_tail.httpx, "AsyncClient", _MockAsyncClient)


@pytest.mark.asyncio
async def test_reply_tail_prefers_injected_host_base_urls_without_importing_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[tuple[str, dict[str, Any]]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        import json

        requests.append((str(request.url), json.loads(request.content.decode("utf-8"))))
        return httpx.Response(200, json={"ok": True, "status": "registered"})

    _patch_mock_httpx_client(monkeypatch, respond)
    _block_reply_tail_config_imports(monkeypatch)

    host_ctx = SimpleNamespace(
        plugin_id="stickers",
        _main_server_base_url="  http://127.0.0.1:59001/  ",
        _plugin_server_base_url="  http://127.0.0.1:59002/  ",
        _service_host_base_url="http://127.0.0.1:59999",
    )
    client = SdkContext(host_ctx).reply_tail

    sub = await client.subscribe("choose", role="Cat")
    assert sub["ok"] is True
    assert requests[0][0] == "http://127.0.0.1:59001/api/tools/reply-tail/subscribe"
    assert requests[0][1]["callback_url"] == (
        "http://127.0.0.1:59002/api/llm-tools/reply-completed/stickers/choose"
    )

    unsub = await client.unsubscribe("choose")
    assert unsub["ok"] is True
    assert requests[1][0] == "http://127.0.0.1:59001/api/tools/reply-tail/unsubscribe"


@pytest.mark.asyncio
async def test_reply_tail_uses_service_host_base_url_before_config_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[tuple[str, dict[str, Any]]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        import json

        requests.append((str(request.url), json.loads(request.content.decode("utf-8"))))
        return httpx.Response(200, json={"ok": True})

    _patch_mock_httpx_client(monkeypatch, respond)
    _block_reply_tail_config_imports(monkeypatch)

    host_ctx = SimpleNamespace(
        plugin_id="stickers",
        _main_server_base_url="http://127.0.0.1:59001",
        _service_host_base_url="http://127.0.0.1:59003/",
    )
    client = SdkContext(host_ctx).reply_tail

    result = await client.subscribe("choose")
    assert result["ok"] is True
    assert requests[0][1]["callback_url"] == (
        "http://127.0.0.1:59003/api/llm-tools/reply-completed/stickers/choose"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "host_ctx",
    [
        SimpleNamespace(plugin_id="stickers"),
        SimpleNamespace(
            plugin_id="stickers",
            _main_server_base_url="   ",
            _plugin_server_base_url="",
            _service_host_base_url="",
        ),
        SimpleNamespace(
            plugin_id="stickers",
            _main_server_base_url=12345,
            _plugin_server_base_url=None,
            _service_host_base_url=None,
        ),
    ],
)
async def test_reply_tail_falls_back_to_lazy_config_for_legacy_host_contexts(
    monkeypatch: pytest.MonkeyPatch,
    host_ctx: SimpleNamespace,
) -> None:
    import config

    requests: list[tuple[str, dict[str, Any]]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        import json

        requests.append((str(request.url), json.loads(request.content.decode("utf-8"))))
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(config, "MAIN_SERVER_PORT", 48999)
    monkeypatch.setenv("NEKO_USER_PLUGIN_SERVER_PORT", "49988")
    _patch_mock_httpx_client(monkeypatch, respond)

    client = SdkContext(host_ctx).reply_tail
    result = await client.subscribe("choose")
    assert result["ok"] is True
    assert requests[0][0] == "http://127.0.0.1:48999/api/tools/reply-tail/subscribe"
    assert requests[0][1]["callback_url"] == (
        "http://127.0.0.1:49988/api/llm-tools/reply-completed/stickers/choose"
    )


def test_activity_surface_map_matches_actual_signature() -> None:
    fn = sdk_activity.get_os_activity_snapshot
    assert inspect.iscoroutinefunction(fn)
    sig = inspect.signature(fn)
    params = list(sig.parameters.values())
    assert [(p.name, p.kind, p.default) for p in params] == [
        ("source", inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.empty),
        ("now", inspect.Parameter.KEYWORD_ONLY, None),
    ]

    surface_map = SURFACE_MAP_PATH.read_text(encoding="utf-8")
    assert 'await get_os_activity_snapshot("<plugin id>")' in surface_map
    sig.bind("<plugin id>")
    assert "get_os_activity_snapshot(include_window=" not in surface_map
    assert "include_privacy=" not in surface_map
