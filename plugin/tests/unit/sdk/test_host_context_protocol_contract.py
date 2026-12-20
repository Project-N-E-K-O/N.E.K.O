"""Contract tests aligning ``_HostContextProtocol`` with real ``PluginContext`` and SDK reads."""

from __future__ import annotations

import ast
import dataclasses
import inspect
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Protocol

import pytest

from plugin.core.context import PluginContext
from plugin.sdk.plugin.service import PluginServiceFacade
from plugin.sdk.shared.core.context import (
    SdkContext,
    _HostContextProtocol,
    _HostImageUploadContextProtocol,
    _HostModelGatewayContextProtocol,
    _HostReplyTailContextProtocol,
    _HostServiceContextProtocol,
)
from plugin.sdk.shared.core.models import PluginModels
from plugin.sdk.shared.core.reply_tail import ReplyTailClient
from plugin.sdk.shared.models.exceptions import CapabilityUnavailableError

pytestmark = pytest.mark.plugin_unit

REPO_ROOT = Path(__file__).resolve().parents[4]
SDK_ROOT = REPO_ROOT / "plugin" / "sdk"

_CONTEXT_RECEIVER_NAMES = frozenset({
    "ctx",
    "_ctx",
    "host_ctx",
    "_host_ctx",
    "plugin_ctx",
    "_plugin_ctx",
})
# SDK wrapper attributes read to unwrap SdkContext itself rather than host context state.
_SDK_WRAPPER_INTERNAL_ATTRS = frozenset({"_host_ctx"})
# Non-underscore host-internal transport attributes explicitly included in the contract.
_TRACKED_PUBLIC_HOST_ATTRS = frozenset({"message_queue"})
# typing.Protocol implementation plumbing attributes to ignore when inspecting protocols.
_PROTOCOL_INTERNAL_ATTRS = frozenset({
    "_abc_impl",
    "_is_protocol",
    "_is_runtime_protocol",
    "_protocol_attrs",
})


def _is_tracked_contract_attr(name: str) -> bool:
    if name in _SDK_WRAPPER_INTERNAL_ATTRS:
        return False
    if name in _TRACKED_PUBLIC_HOST_ATTRS:
        return True
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _receiver_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _scan_sdk_host_attr_reads(source: str, rel_path: str) -> dict[str, set[str]]:
    tree = ast.parse(source, filename=rel_path)
    found: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"getattr", "hasattr", "setattr"}
            and len(node.args) >= 2
        ):
            if _receiver_name(node.args[0]) in _CONTEXT_RECEIVER_NAMES:
                attr_node = node.args[1]
                if isinstance(attr_node, ast.Constant) and isinstance(attr_node.value, str):
                    if _is_tracked_contract_attr(attr_node.value):
                        found.setdefault(attr_node.value, set()).add(f"{rel_path}:{node.lineno}")
        elif isinstance(node, ast.Attribute):
            if _receiver_name(node.value) in _CONTEXT_RECEIVER_NAMES and _is_tracked_contract_attr(
                node.attr
            ):
                found.setdefault(node.attr, set()).add(f"{rel_path}:{node.lineno}")
    return found


def _collect_protocol_members(protocol_cls: type[Any], *, include_bases: bool = True) -> set[str]:
    classes = protocol_cls.__mro__ if include_bases else (protocol_cls,)
    members: set[str] = set()
    for cls in classes:
        if cls in {Protocol, object}:
            continue
        annotations = cls.__dict__.get("__annotations__", {})
        members.update(annotations.keys())
        for name, value in cls.__dict__.items():
            if name in _PROTOCOL_INTERNAL_ATTRS or (name.startswith("__") and name.endswith("__")):
                continue
            if callable(value) or isinstance(value, (property, staticmethod, classmethod)):
                members.add(name)
    return members


def _collect_tracked_protocol_members(protocol_cls: type[Any], *, include_bases: bool = True) -> set[str]:
    return {
        name
        for name in _collect_protocol_members(protocol_cls, include_bases=include_bases)
        if _is_tracked_contract_attr(name)
    }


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
    ("snippet", "expected"),
    [
        ("getattr(self._host_ctx, '_service_enabled', False)\n", {"_service_enabled"}),
        ("getattr(ctx, '_model_gateway_token', '')\n", {"_model_gateway_token"}),
        ("getattr(self._host_ctx, 'message_queue', None)\n", {"message_queue"}),
        ("self._host_ctx._ensure_image_upload_available()\n", {"_ensure_image_upload_available"}),
        ("hasattr(host_ctx, '_main_server_base_url')\n", {"_main_server_base_url"}),
    ],
)
def test_context_read_scanner_detects_private_host_reads(snippet: str, expected: set[str]) -> None:
    assert set(_scan_sdk_host_attr_reads(snippet, "synthetic.py")) == expected


@pytest.mark.parametrize(
    "snippet",
    [
        "getattr(ctx, '_host_ctx', None)\n",
        "getattr(self._host_ctx, 'plugin_id', '')\n",
        "self._bus_ctx._private_cache\n",
        "self._wrapped_ctx._something\n",
        "self._host_ctx.__class__\n",
    ],
)
def test_context_read_scanner_ignores_non_host_or_wrapper_reads(snippet: str) -> None:
    assert _scan_sdk_host_attr_reads(snippet, "synthetic.py") == {}


def test_subprotocols_declare_expected_host_contract_surfaces() -> None:
    assert _collect_tracked_protocol_members(_HostServiceContextProtocol, include_bases=False) == {
        "_service_enabled",
        "_service_websocket",
        "_service_token",
        "_service_host_base_url",
        "_service_public_path",
        "_service_permission_checks_disabled",
        "_service_startup_ok",
    }
    assert _collect_tracked_protocol_members(_HostModelGatewayContextProtocol, include_bases=False) == {
        "_model_gateway_base_url",
        "_model_gateway_token",
        "_model_gateway_closed",
    }
    assert _collect_tracked_protocol_members(_HostImageUploadContextProtocol, include_bases=False) == {
        "_ensure_image_upload_available",
        "_upload_image",
    }
    assert _collect_tracked_protocol_members(_HostReplyTailContextProtocol, include_bases=False) == {
        "_main_server_base_url",
        "_plugin_server_base_url",
    }

    host_members = _collect_tracked_protocol_members(_HostContextProtocol, include_bases=True)
    assert {"message_queue", "_effective_config", "_send_request_and_wait_async"} <= host_members
    assert _HostServiceContextProtocol in _HostContextProtocol.__mro__
    assert _HostModelGatewayContextProtocol in _HostContextProtocol.__mro__
    assert _HostImageUploadContextProtocol in _HostContextProtocol.__mro__


def test_real_plugin_context_covers_all_required_host_protocol_members(tmp_path: Path) -> None:
    dataclass_fields = {f.name for f in dataclasses.fields(PluginContext)}
    class_attrs = set(dir(PluginContext))
    real_ctx = PluginContext(
        plugin_id="contract-test",
        config_path=tmp_path / "plugin.toml",
        logger=SimpleNamespace(debug=lambda *a, **k: None, info=lambda *a, **k: None),
        status_queue=None,
    )

    # Every tracked private/internal host contract member on _HostContextProtocol
    # must exist on both the PluginContext definition and a live instance.
    required_tracked = _collect_tracked_protocol_members(_HostContextProtocol, include_bases=True)
    missing_from_definition = sorted(
        name for name in required_tracked if name not in dataclass_fields and name not in class_attrs
    )
    missing_from_instance = sorted(name for name in required_tracked if not hasattr(real_ctx, name))
    assert not missing_from_definition, (
        f"PluginContext definition is missing _HostContextProtocol members: {missing_from_definition}"
    )
    assert not missing_from_instance, (
        f"PluginContext instance is missing _HostContextProtocol members: {missing_from_instance}"
    )

    # Also verify non-private required members (excluding optional ``metadata``,
    # which SdkContext.metadata defaults to {} when absent on PluginContext).
    all_required = _collect_protocol_members(_HostContextProtocol, include_bases=True) - {"metadata"}
    missing_public = sorted(name for name in all_required if not hasattr(real_ctx, name))
    assert not missing_public, (
        f"PluginContext instance is missing public _HostContextProtocol members: {missing_public}"
    )

    assert inspect.iscoroutinefunction(PluginContext._send_request_and_wait_async)
    assert inspect.iscoroutinefunction(PluginContext._upload_image)
    assert callable(PluginContext._ensure_image_upload_available)


def test_host_context_protocol_matches_sdk_private_host_reads() -> None:
    sdk_reads: dict[str, set[str]] = {}
    for path in _discover_sdk_python_files():
        rel_path = path.relative_to(SDK_ROOT).as_posix()
        file_reads = _scan_sdk_host_attr_reads(path.read_text(encoding="utf-8"), rel_path)
        for attr, locations in file_reads.items():
            sdk_reads.setdefault(attr, set()).update(locations)

    declared_required = _collect_tracked_protocol_members(_HostContextProtocol, include_bases=True)
    declared_optional = _collect_tracked_protocol_members(
        _HostReplyTailContextProtocol,
        include_bases=True,
    )
    declared_all = declared_required | declared_optional

    undeclared = sorted(set(sdk_reads) - declared_all)
    unused_declarations = sorted(declared_all - set(sdk_reads))

    assert not undeclared, (
        "SDK reads private host-context attributes not declared in _HostContextProtocol "
        "(or _HostReplyTailContextProtocol): "
        + ", ".join(f"{attr} at {sorted(sdk_reads[attr])}" for attr in undeclared)
    )
    assert not unused_declarations, (
        "Protocol declares private host-context attributes that no SDK module reads: "
        f"{unused_declarations}"
    )


@pytest.mark.asyncio
async def test_legacy_minimal_host_stubs_remain_duck_type_compatible() -> None:
    stub = SimpleNamespace(plugin_id="legacy")
    sdk_ctx = SdkContext(stub)
    assert sdk_ctx.plugin_id == "legacy"
    assert sdk_ctx._effective_config == {}

    service = PluginServiceFacade(SimpleNamespace(plugin_id="legacy", _host_ctx=stub))
    assert service.enabled is False
    assert service.websocket_enabled is False
    assert service.token == ""
    assert service.public_path == "/plugin/legacy/service/"
    assert service.url == "/plugin/legacy/service/"

    models = PluginModels(stub)
    with pytest.raises(CapabilityUnavailableError) as caught:
        await models.get_client()
    assert caught.value.code == "MODEL_GATEWAY_UNAVAILABLE"

    tail = ReplyTailClient(stub)
    assert (await tail.status(None, registration_id="a"))["reason"] == "invalid_context"
