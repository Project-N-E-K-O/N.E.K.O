# -*- coding: utf-8 -*-
"""Layering guardrails and compatibility tests for ``utils.llm_client.genai_support``.

Verifies:
1. ``utils/`` (including ``utils/llm_client/``) never reverse-imports ``main_logic/``
   via static imports or dynamic ``import_module`` / ``__import__`` calls.
2. ``main_logic/omni_offline_client/_genai_support.py`` stays a thin compatibility
   facade + ``_GenaiMixin`` without redefining the sunk helpers, and keeps
   ``google.genai`` out of module-scope imports.
3. Mutable SDK state (``_GENAI_AVAILABLE``, ``_genai``, ``_genai_types``) stays
   live-synchronized across all four namespaces (``utils.llm_client.genai_support``,
   ``utils.llm_client``, ``main_logic.omni_offline_client._genai_support``, and
   ``main_logic.omni_offline_client``) under ``monkeypatch`` and ``unittest.mock.patch``,
   and is observed at runtime by ``_GenaiMixin`` and sunk protocol helpers.
4. Direct L1 unit contracts for ``utils.llm_client.genai_support`` helpers.
"""

from __future__ import annotations

import ast
import base64
import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import main_logic.omni_offline_client as _ofc_package
import main_logic.omni_offline_client._genai_support as _ofc_genai
import utils.llm_client as _llm_client_pkg
import utils.llm_client.genai_support as _llm_genai

REPO_ROOT = Path(__file__).resolve().parents[2]
UTILS_DIR = REPO_ROOT / "utils"
LLM_CLIENT_DIR = UTILS_DIR / "llm_client"
GENAI_SUPPORT_PATH = LLM_CLIENT_DIR / "genai_support.py"
OFFLINE_GENAI_PATH = REPO_ROOT / "main_logic" / "omni_offline_client" / "_genai_support.py"

_SUNK_FUNCTIONS_AND_CLASSES = frozenset({
    "_genai_reason_str",
    "_ensure_genai",
    "_GenaiToolsUnsupported",
    "_extra_content_from_thought_signature",
    "_thought_signature_from_extra_content",
    "_genai_function_call_part",
    "_genai_messages_to_contents",
    "_genai_parts_from_content",
    "_should_use_genai_sdk",
    "_extract_genai_thinking_config",
    "_resolve_genai_extra_body",
    "_extract_genai_usage_dict",
    "_record_genai_usage",
    "_genai_client_base_url",
    "_build_genai_client",
})

_OFFLINE_COMPAT_WRAPPERS = frozenset({"_record_genai_usage"})

_REEXPORTED_IDENTITY_SYMBOLS = (
    "_EXTRA_CONTENT_VENDOR_KEY",
    "_THOUGHT_SIGNATURE_KEY",
    "_GENAI_SDK_HOSTS",
    "_GENAI_SDK_HOST_SUFFIX",
    "_GENAI_TRAILING_API_PATH",
    "_GENAI_PROXY_PLACEHOLDER_KEY",
    "_GenaiToolsUnsupported",
    "_genai_reason_str",
    "_ensure_genai",
    "_extra_content_from_thought_signature",
    "_thought_signature_from_extra_content",
    "_genai_function_call_part",
    "_genai_messages_to_contents",
    "_genai_parts_from_content",
    "_should_use_genai_sdk",
    "_extract_genai_thinking_config",
    "_resolve_genai_extra_body",
    "_extract_genai_usage_dict",
    "_genai_client_base_url",
    "_build_genai_client",
)

_OFFLINE_PACKAGE_REEXPORTS = (
    "_GenaiToolsUnsupported",
    "_ensure_genai",
    "_genai_messages_to_contents",
    "_genai_parts_from_content",
    "_should_use_genai_sdk",
)


def _matches_forbidden_prefix(module_name: str, forbidden_prefixes: tuple[str, ...]) -> bool:
    for prefix in forbidden_prefixes:
        if module_name == prefix or module_name.startswith(f"{prefix}."):
            return True
    return False


def _find_reverse_imports(
    root: Path,
    *,
    base_dir: Path,
    forbidden_prefixes: tuple[str, ...] = ("main_logic",),
) -> tuple[list[Path], list[tuple[str, int, str]]]:
    """Scan all Python files under ``root`` for static or dynamic imports of forbidden prefixes."""
    scanned: list[Path] = []
    violations: list[tuple[str, int, str]] = []

    for py_file in sorted(root.rglob("*.py")):
        rel_parts = py_file.relative_to(base_dir).parts
        if "__pycache__" in rel_parts:
            continue
        scanned.append(py_file)
        rel_str = py_file.relative_to(base_dir).as_posix()
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel_str)

        importlib_aliases: set[str] = {"importlib"}
        import_module_aliases: set[str] = set()
        # Pass 1: collect all static imports and dynamic import aliases before inspecting calls
        # so ast.walk BFS order never misses nested conditional aliases used at top level.
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "importlib":
                        importlib_aliases.add(alias.asname or alias.name)
                    if _matches_forbidden_prefix(alias.name, forbidden_prefixes):
                        violations.append((rel_str, node.lineno, f"import {alias.name}"))
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    if node.module == "importlib":
                        for alias in node.names:
                            if alias.name == "import_module":
                                import_module_aliases.add(alias.asname or alias.name)
                    if _matches_forbidden_prefix(node.module, forbidden_prefixes):
                        violations.append((rel_str, node.lineno, f"from {node.module} import ..."))

        # Pass 2: inspect dynamic import calls with the complete alias sets.
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                callee = node.func
                is_dynamic = False
                if isinstance(callee, ast.Name) and callee.id in ({"__import__"} | import_module_aliases):
                    is_dynamic = True
                elif (
                    isinstance(callee, ast.Attribute)
                    and callee.attr == "import_module"
                    and isinstance(callee.value, ast.Name)
                    and callee.value.id in importlib_aliases
                ):
                    is_dynamic = True
                if not is_dynamic:
                    continue
                target_arg = node.args[0] if node.args else None
                if target_arg is None:
                    for kw in node.keywords:
                        if kw.arg == "name":
                            target_arg = kw.value
                            break
                if (
                    isinstance(target_arg, ast.Constant)
                    and isinstance(target_arg.value, str)
                    and _matches_forbidden_prefix(target_arg.value, forbidden_prefixes)
                ):
                    violations.append((rel_str, node.lineno, f"dynamic import {target_arg.value!r}"))

    return scanned, violations


def _find_module_init_imports(
    tree: ast.Module,
    *,
    forbidden_prefixes: tuple[str, ...] = ("google.genai",),
) -> list[tuple[int, str]]:
    """Find static or dynamic imports of ``forbidden_prefixes`` executed at module init time.

    Walks module-level statements, control-flow blocks, class bodies, decorators,
    and default argument expressions while skipping deferred function/lambda bodies.
    """
    importlib_aliases: set[str] = {"importlib"}
    import_module_aliases: set[str] = set()
    init_nodes: list[ast.AST] = []

    def _collect_init(node: ast.AST) -> None:
        init_nodes.append(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                _collect_init(dec)
            for default in node.args.defaults:
                _collect_init(default)
            for kw_default in node.args.kw_defaults:
                if kw_default is not None:
                    _collect_init(kw_default)
            return
        if isinstance(node, ast.Lambda):
            for default in node.args.defaults:
                _collect_init(default)
            for kw_default in node.args.kw_defaults:
                if kw_default is not None:
                    _collect_init(kw_default)
            return
        for child in ast.iter_child_nodes(node):
            _collect_init(child)

    for stmt in tree.body:
        _collect_init(stmt)

    violations: list[tuple[int, str]] = []
    for node in init_nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "importlib":
                    importlib_aliases.add(alias.asname or alias.name)
                if _matches_forbidden_prefix(alias.name, forbidden_prefixes):
                    violations.append((node.lineno, f"import {alias.name}"))
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module == "importlib":
                for alias in node.names:
                    if alias.name == "import_module":
                        import_module_aliases.add(alias.asname or alias.name)
            if _matches_forbidden_prefix(node.module, forbidden_prefixes):
                violations.append((node.lineno, f"from {node.module} import ..."))

    for node in init_nodes:
        if isinstance(node, ast.Call):
            callee = node.func
            is_dynamic = (
                isinstance(callee, ast.Name) and callee.id in ({"__import__"} | import_module_aliases)
            ) or (
                isinstance(callee, ast.Attribute)
                and callee.attr == "import_module"
                and isinstance(callee.value, ast.Name)
                and callee.value.id in importlib_aliases
            )
            if not is_dynamic:
                continue
            target_arg = node.args[0] if node.args else None
            if target_arg is None:
                for kw in node.keywords:
                    if kw.arg == "name":
                        target_arg = kw.value
                        break
            if (
                isinstance(target_arg, ast.Constant)
                and isinstance(target_arg.value, str)
                and _matches_forbidden_prefix(target_arg.value, forbidden_prefixes)
            ):
                violations.append((node.lineno, f"dynamic import {target_arg.value!r}"))

    return violations


# ---------------------------------------------------------------------------
# 1. Layering direction guardrails
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_utils_llm_client_has_no_reverse_imports_of_main_logic() -> None:
    """L1 ``utils/llm_client`` must never import L2 ``main_logic``."""
    scanned, violations = _find_reverse_imports(LLM_CLIENT_DIR, base_dir=REPO_ROOT)
    assert len(scanned) >= 10, f"expected >= 10 modules under utils/llm_client, found {len(scanned)}"
    assert GENAI_SUPPORT_PATH in scanned
    assert violations == [], f"Reverse imports from utils/llm_client to main_logic found: {violations}"


@pytest.mark.unit
def test_utils_tree_has_no_reverse_imports_of_main_logic() -> None:
    """No module under L1 ``utils/`` may import L2 ``main_logic``."""
    scanned, violations = _find_reverse_imports(UTILS_DIR, base_dir=REPO_ROOT)
    assert len(scanned) >= 40, f"expected >= 40 modules under utils/, found {len(scanned)}"
    assert violations == [], f"Reverse imports from utils/ to main_logic found: {violations}"


@pytest.mark.unit
def test_reverse_import_scanner_detects_static_and_dynamic_violations(tmp_path: Path) -> None:
    """Self-test the AST layering guard against static, aliased, and dynamic reverse imports."""
    pkg = tmp_path / "utils" / "llm_client"
    pkg.mkdir(parents=True)
    (pkg / "clean.py").write_text(
        'import json\nfrom utils.genai_route import is_native_genai_route\nNOTE = "main_logic.foo"\n',
        encoding="utf-8",
    )
    (pkg / "bad_static.py").write_text(
        "import main_logic.omni_offline_client\nfrom main_logic.core import session\n",
        encoding="utf-8",
    )
    (pkg / "bad_dynamic.py").write_text(
        "import importlib as il\n"
        "from importlib import import_module as im\n"
        "def f():\n"
        "    il.import_module('main_logic.omni_offline_client._genai_support')\n"
        "    im(name='main_logic.tool_calling')\n"
        "    __import__('main_logic')\n",
        encoding="utf-8",
    )
    (pkg / "bad_nested_alias.py").write_text(
        "if True:\n"
        "    if True:\n"
        "        from importlib import import_module as load\n"
        "load('main_logic.tool_calling')\n",
        encoding="utf-8",
    )

    scanned, violations = _find_reverse_imports(tmp_path / "utils", base_dir=tmp_path)
    assert len(scanned) == 4
    by_file = {(path, msg) for path, _line, msg in violations}
    assert ("utils/llm_client/bad_static.py", "import main_logic.omni_offline_client") in by_file
    assert ("utils/llm_client/bad_static.py", "from main_logic.core import ...") in by_file
    assert (
        "utils/llm_client/bad_dynamic.py",
        "dynamic import 'main_logic.omni_offline_client._genai_support'",
    ) in by_file
    assert ("utils/llm_client/bad_dynamic.py", "dynamic import 'main_logic.tool_calling'") in by_file
    assert ("utils/llm_client/bad_dynamic.py", "dynamic import 'main_logic'") in by_file
    assert ("utils/llm_client/bad_nested_alias.py", "dynamic import 'main_logic.tool_calling'") in by_file
    assert all(path != "utils/llm_client/clean.py" for path, _line, _msg in violations)


# ---------------------------------------------------------------------------
# 2. Single-source-of-truth / delegation & lazy-import guardrails
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_offline_genai_support_delegates_to_llm_client_without_redefining() -> None:
    """Generic GenAI helpers must live only in ``utils/llm_client/genai_support.py``."""
    offline_tree = ast.parse(OFFLINE_GENAI_PATH.read_text(encoding="utf-8"))
    offline_defs = {
        node.name
        for node in offline_tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    duplicated = (offline_defs & _SUNK_FUNCTIONS_AND_CLASSES) - _OFFLINE_COMPAT_WRAPPERS
    assert duplicated == set(), f"Sunk helpers redefined in offline facade: {sorted(duplicated)}"
    assert "_GenaiMixin" in offline_defs
    assert "_record_genai_usage" in offline_defs

    llm_tree = ast.parse(GENAI_SUPPORT_PATH.read_text(encoding="utf-8"))
    llm_defs = {
        node.name
        for node in llm_tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    missing = _SUNK_FUNCTIONS_AND_CLASSES - llm_defs
    assert missing == set(), f"Expected sunk definitions missing from utils/llm_client/genai_support.py: {sorted(missing)}"

    # google.genai must remain lazy (never imported statically or dynamically at module init).
    assert _find_module_init_imports(llm_tree) == []

    # Self-test: module-level dynamic import is rejected while function-body lazy import is allowed.
    top_level_dynamic = ast.parse('__import__("google.genai")\n')
    lazy_fn_dynamic = ast.parse('def _ensure():\n    return __import__("google.genai")\n')
    assert _find_module_init_imports(top_level_dynamic) == [(1, "dynamic import 'google.genai'")]
    assert _find_module_init_imports(lazy_fn_dynamic) == []


@pytest.mark.unit
def test_reexported_symbols_preserve_exact_object_identity() -> None:
    """All compatibility facades must re-export the exact objects from ``utils.llm_client.genai_support``."""
    for name in _REEXPORTED_IDENTITY_SYMBOLS:
        canonical = getattr(_llm_genai, name)
        assert getattr(_llm_client_pkg, name) is canonical, f"utils.llm_client.{name} diverged"
        assert getattr(_ofc_genai, name) is canonical, f"main_logic.omni_offline_client._genai_support.{name} diverged"
    assert _llm_client_pkg._record_genai_usage is _llm_genai._record_genai_usage

    for name in _OFFLINE_PACKAGE_REEXPORTS:
        canonical = getattr(_llm_genai, name)
        assert getattr(_ofc_package, name) is canonical, f"main_logic.omni_offline_client.{name} diverged"


# ---------------------------------------------------------------------------
# 3. Four-way mutable state proxy & late-binding compatibility tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "patch_target",
    [_llm_genai, _llm_client_pkg, _ofc_genai, _ofc_package],
    ids=["llm_genai", "llm_client_pkg", "ofc_genai", "ofc_package"],
)
def test_genai_state_proxy_syncs_all_four_namespaces(monkeypatch, patch_target) -> None:
    """Patching mutable SDK state on any of the 4 modules updates all 4 simultaneously."""
    sentinel_genai = object()
    sentinel_types = object()

    monkeypatch.setattr(patch_target, "_GENAI_AVAILABLE", False)
    monkeypatch.setattr(patch_target, "_genai", sentinel_genai)
    monkeypatch.setattr(patch_target, "_genai_types", sentinel_types)

    for ns in (_llm_genai, _llm_client_pkg, _ofc_genai, _ofc_package):
        assert ns._GENAI_AVAILABLE is False
        assert ns._genai is sentinel_genai
        assert ns._genai_types is sentinel_types

    for proxy_ns in (_llm_client_pkg, _ofc_genai):
        exported_dir = dir(proxy_ns)
        assert "_GENAI_AVAILABLE" in exported_dir
        assert "_genai" in exported_dir
        assert "_genai_types" in exported_dir


@pytest.mark.unit
def test_genai_state_proxy_dotted_path_and_delattr_restore(monkeypatch) -> None:
    """Dotted-string monkeypatch and delattr/restore propagate through the state proxy."""
    monkeypatch.setattr("main_logic.omni_offline_client._genai_support._GENAI_AVAILABLE", True)
    assert _llm_genai._GENAI_AVAILABLE is True
    assert _llm_client_pkg._GENAI_AVAILABLE is True
    assert _ofc_package._GENAI_AVAILABLE is True

    monkeypatch.delattr(_ofc_genai, "_GENAI_AVAILABLE")
    assert not hasattr(_llm_genai, "_GENAI_AVAILABLE")
    assert not hasattr(_llm_client_pkg, "_GENAI_AVAILABLE")
    assert not hasattr(_ofc_genai, "_GENAI_AVAILABLE")
    assert not hasattr(_ofc_package, "_GENAI_AVAILABLE")

    monkeypatch.undo()
    assert hasattr(_llm_genai, "_GENAI_AVAILABLE")
    assert hasattr(_ofc_genai, "_GENAI_AVAILABLE")


@pytest.mark.unit
def test_genai_state_proxy_unittest_mock_patch_preserves_live_value(monkeypatch) -> None:
    """``unittest.mock.patch`` reads and restores live owner state rather than stale import snapshots."""
    live_sentinel = object()
    monkeypatch.setattr(_llm_genai, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr(_llm_genai, "_genai", live_sentinel)

    with patch("main_logic.omni_offline_client._genai_support._GENAI_AVAILABLE", False):
        assert _llm_genai._GENAI_AVAILABLE is False
        assert _llm_client_pkg._GENAI_AVAILABLE is False
        assert _ofc_package._GENAI_AVAILABLE is False

    # Must restore the pre-patch live value (True), NOT import-time None.
    assert _llm_genai._GENAI_AVAILABLE is True
    assert _ofc_genai._GENAI_AVAILABLE is True

    patched_sentinel = object()
    with patch.object(_llm_client_pkg, "_genai", patched_sentinel):
        assert _llm_genai._genai is patched_sentinel
        assert _ofc_genai._genai is patched_sentinel

    assert _llm_genai._genai is live_sentinel
    assert _ofc_genai._genai is live_sentinel


@pytest.mark.unit
@pytest.mark.parametrize(
    "proxy_mod",
    [_llm_client_pkg, _ofc_genai, _ofc_package],
    ids=["llm_client_pkg", "ofc_genai", "ofc_package"],
)
def test_genai_state_proxy_monkeypatch_undo_restores_live_value(monkeypatch, proxy_mod) -> None:
    """Data-descriptor proxy makes ``monkeypatch.setattr`` restore live owner state on undo."""
    live_genai = object()
    monkeypatch.setattr(_llm_genai, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr(_llm_genai, "_genai", live_genai)

    with monkeypatch.context() as mp:
        mp.setattr(proxy_mod, "_GENAI_AVAILABLE", False)
        mp.setattr(proxy_mod, "_genai", object())
        assert _llm_genai._GENAI_AVAILABLE is False

    # Must restore the pre-patch live values, not import-time None or deleting the attribute.
    assert _llm_genai._GENAI_AVAILABLE is True
    assert _llm_genai._genai is live_genai
    assert proxy_mod._GENAI_AVAILABLE is True
    assert proxy_mod._genai is live_genai


@pytest.mark.unit
def test_offline_package_retains_shared_retry_state_proxy(monkeypatch) -> None:
    """Composing the GenAI data-descriptor proxy preserves ``_LLM_RETRY_ERROR_TYPES`` forwarding."""
    import main_logic.omni_offline_client._shared as _ofc_shared

    sentinel_retry = (RuntimeError,)
    monkeypatch.setattr(_ofc_package, "_LLM_RETRY_ERROR_TYPES", sentinel_retry)
    assert _ofc_shared._LLM_RETRY_ERROR_TYPES is sentinel_retry
    assert _ofc_package._LLM_RETRY_ERROR_TYPES is sentinel_retry


@pytest.mark.unit
@pytest.mark.asyncio
async def test_late_binding_runtime_behavior_observes_facade_patches(monkeypatch) -> None:
    """Runtime paths (route check, client init, message conversion, streaming mixin) observe patches."""
    # 1. _should_use_genai_sdk observes _GENAI_AVAILABLE patched via legacy facade.
    monkeypatch.setattr(_ofc_genai, "_GENAI_AVAILABLE", False)
    assert _llm_genai._should_use_genai_sdk(
        "gemini-2.5-flash",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        dialect="gemini",
    ) is False

    monkeypatch.setattr(_ofc_genai, "_GENAI_AVAILABLE", True)
    assert _llm_genai._should_use_genai_sdk(
        "gemini-2.5-flash",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        dialect="gemini",
    ) is True

    # 2. _GenaiMixin._ensure_genai_client & _astream_genai_with_tools observe _genai/_genai_types patches.
    created_clients: list[dict] = []
    recorded_usage: list[dict] = []

    class _FakePart:
        def __init__(self, **kw):
            self.kw = kw

    class _FakeGenerateContentConfig:
        def __init__(self, **kw):
            self.kw = kw

    fake_types = SimpleNamespace(
        Content=SimpleNamespace,
        Part=_FakePart,
        GenerateContentConfig=_FakeGenerateContentConfig,
        HttpOptions=lambda **kw: ("http_options", kw),
    )

    async def _one_chunk_stream():
        yield SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    finish_reason="STOP",
                    content=SimpleNamespace(parts=[SimpleNamespace(thought=False, text="hello", function_call=None)]),
                )
            ],
            usage_metadata=SimpleNamespace(
                prompt_token_count=10,
                candidates_token_count=4,
                thoughts_token_count=1,
                total_token_count=15,
                cached_content_token_count=2,
            ),
            prompt_feedback=None,
        )

    async def _gen_stream(*, model, contents, config):
        return _one_chunk_stream()

    class _FakeClient:
        def __init__(self, **kw):
            created_clients.append(kw)
            self.aio = SimpleNamespace(models=SimpleNamespace(generate_content_stream=_gen_stream))

    monkeypatch.setattr(_ofc_package, "_genai", SimpleNamespace(Client=_FakeClient))
    monkeypatch.setattr(_llm_client_pkg, "_genai_types", fake_types)
    monkeypatch.setattr(
        _ofc_genai,
        "_record_genai_usage",
        lambda model, usage_meta, *, success=True, source="": recorded_usage.append(
            {"model": model, "success": success, "source": source}
        ),
    )

    client = _ofc_package.OmniOfflineClient.__new__(_ofc_package.OmniOfflineClient)
    client.model = "gemini-2.5-flash"
    client.base_url = "https://proxy.example.test/tenant/v1beta/openai/"
    client.api_key = "test-key"
    client.llm = SimpleNamespace(max_completion_tokens=256, extra_body=None)
    client.max_tool_iterations = 1
    client.tool_timeout_seconds = 5.0
    client._tool_definitions = []
    client.on_tool_call = None
    client._genai_client = None
    client._genai_tools_unsupported = False
    client._last_finish_reason = None
    client._last_block_reason = None
    client._last_prompt_tokens = None
    client._publish_pending_tool_frames = lambda *args, **kwargs: None

    chunks = [
        c.content
        async for c in client._astream_genai_with_tools([_llm_client_pkg.HumanMessage(content="hi")])
    ]
    assert "hello" in chunks
    assert created_clients == [
        {
            "api_key": "test-key",
            "http_options": ("http_options", {"base_url": "https://proxy.example.test/tenant"}),
        }
    ]
    assert recorded_usage == [
        {"model": "gemini-2.5-flash", "success": True, "source": "main_logic/omni_offline_client"}
    ]


# ---------------------------------------------------------------------------
# 4. Direct L1 unit tests for utils.llm_client.genai_support helpers
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "raw_url,expected",
    [
        (None, ""),
        ("", ""),
        ("https://generativelanguage.googleapis.com/v1beta/openai/", ""),
        ("https://us-central1-aiplatform.googleapis.com/v1", ""),
        ("https://proxy.example.test/v1beta/openai/", "https://proxy.example.test"),
        ("https://user:pass@gw.example.test:8443/sub/v1", "https://gw.example.test:8443/sub"),
        ("http://[::1:8080/v1", ""),
    ],
)
def test_genai_client_base_url_normalization(raw_url, expected) -> None:
    assert _llm_genai._genai_client_base_url(raw_url) == expected


@pytest.mark.unit
def test_thought_signature_round_trip_and_urlsafe_unpadded() -> None:
    raw = b"\xfb\xff\xfe\x00\x01sig-bytes"
    wrapped = _llm_genai._extra_content_from_thought_signature(raw)
    assert wrapped is not None
    assert _llm_genai._thought_signature_from_extra_content(wrapped) == raw

    urlsafe_unpadded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    assert (
        _llm_genai._thought_signature_from_extra_content(
            {"google": {"thought_signature": urlsafe_unpadded}}
        )
        == raw
    )
    assert (
        _llm_genai._thought_signature_from_extra_content(
            {"google": {"thought_signature": "!!!not-base64!!!"}}
        )
        is None
    )


@pytest.mark.unit
def test_extract_usage_and_record_genai_usage_default_l1_source(monkeypatch) -> None:
    counts = _llm_genai._extract_genai_usage_dict(
        SimpleNamespace(
            prompt_token_count=12,
            candidates_token_count=8,
            thoughts_token_count=5,
            total_token_count=0,
            cached_content_token_count=3,
        )
    )
    assert counts == {
        "prompt_tokens": 12,
        "completion_tokens": 13,
        "total_tokens": 25,
        "cached_tokens": 3,
    }
    assert _llm_genai._extract_genai_usage_dict(None) == {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cached_tokens": 0,
    }

    captured: list[dict] = []

    class _FakeTracker:
        def record(self, **kw):
            captured.append(kw)

    import utils.token_tracker as token_tracker_mod

    monkeypatch.setattr(token_tracker_mod.TokenTracker, "get_instance", classmethod(lambda cls: _FakeTracker()))
    _llm_genai._record_genai_usage("gemini-2.5-flash", None, success=False)
    assert len(captured) == 1
    assert captured[0]["source"] == "utils/llm_client"
    assert captured[0]["success"] is False

    # Legacy offline facade keeps its default attribution while preserving explicit source.
    _ofc_genai._record_genai_usage("gemini-2.5-flash", None)
    assert captured[1]["source"] == "main_logic/omni_offline_client"
    assert captured[1]["success"] is True

    _ofc_genai._record_genai_usage("gemini-2.5-flash", None, success=False, source="custom/caller")
    assert captured[2]["source"] == "custom/caller"
    assert captured[2]["success"] is False


@pytest.mark.unit
def test_genai_state_proxy_reload_clears_module_dict_snapshots(monkeypatch) -> None:
    """Reloading a proxied facade clears re-populated SDK snapshots so ``patch`` restores live owner state."""
    monkeypatch.setattr(_llm_genai, "_GENAI_AVAILABLE", True)
    importlib.reload(_ofc_genai)
    for attr in ("_GENAI_AVAILABLE", "_genai", "_genai_types"):
        assert attr not in _ofc_genai.__dict__
    with patch.object(_ofc_genai, "_GENAI_AVAILABLE", False):
        assert _llm_genai._GENAI_AVAILABLE is False
    assert _llm_genai._GENAI_AVAILABLE is True
    assert _ofc_genai._GENAI_AVAILABLE is True


@pytest.mark.unit
def test_build_genai_client_proxy_placeholder_and_error_wrapping(monkeypatch) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(_llm_genai, "_genai", SimpleNamespace(Client=lambda **kw: calls.append(kw) or kw))
    monkeypatch.setattr(_llm_genai, "_genai_types", SimpleNamespace(HttpOptions=lambda **kw: ("opts", kw)))

    result = _llm_genai._build_genai_client(api_key="", base_url="https://proxy.example.test/v1beta")
    assert result["api_key"] == _llm_genai._GENAI_PROXY_PLACEHOLDER_KEY
    assert result["http_options"] == ("opts", {"base_url": "https://proxy.example.test"})

    def _boom(**_kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(_llm_genai, "_genai", SimpleNamespace(Client=_boom))
    with pytest.raises(_llm_genai._GenaiToolsUnsupported, match="genai.Client init failed"):
        _llm_genai._build_genai_client(api_key="k", base_url=None)


@pytest.mark.unit
def test_offline_genai_support_dunder_all_matches_live_attributes() -> None:
    """Every name listed in ``_genai_support.__all__`` must resolve on the module."""
    assert "_install_genai_state_proxy" not in _ofc_genai.__all__
    assert not hasattr(_ofc_genai, "_install_genai_state_proxy")
    missing = [name for name in _ofc_genai.__all__ if not hasattr(_ofc_genai, name)]
    assert missing == [], f"__all__ references deleted/missing attributes: {missing}"
    wildcard_ns: dict[str, object] = {}
    exec("from main_logic.omni_offline_client._genai_support import *", {}, wildcard_ns)
    assert set(_ofc_genai.__all__).issubset(wildcard_ns.keys())
