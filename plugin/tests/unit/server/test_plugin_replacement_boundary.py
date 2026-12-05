from __future__ import annotations

import ast
import inspect
from pathlib import Path
import textwrap

import pytest

from plugin.core.plugin_layout import resolve_plugin_layout
from plugin.server.application.plugin_cli import service as plugin_cli_service
from plugin.server.application.plugins import operation_lock
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.installation_transactions import (
    transaction as replacement_transaction,
)
from plugin.server.application.plugins.installation_transactions.transaction import (
    InstallTransactionRequest,
    InstallTransactionResult,
)
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    make_install_key,
)
from plugin.server.routes import _market_bridge_install, market_bridge


pytestmark = pytest.mark.plugin_unit


def _call_keywords(function: object, attr_name: str) -> set[str | None]:
    source = textwrap.dedent(inspect.getsource(function))
    tree = ast.parse(source)
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            isinstance(node.func, ast.Name)
            and node.func.id == attr_name
            or isinstance(node.func, ast.Attribute)
            and node.func.attr == attr_name
        )
    ]
    assert len(calls) == 1
    return {keyword.arg for keyword in calls[0].keywords}


def test_replacement_callers_share_one_narrow_typed_transaction() -> None:
    assert (
        plugin_cli_service.build_installation_transaction
        is replacement_transaction.build_installation_transaction
    )
    assert (
        _market_bridge_install.build_installation_transaction
        is replacement_transaction.build_installation_transaction
    )
    assert (
        market_bridge._replace_market_plugin_transaction
        is _market_bridge_install._replace_market_plugin_transaction
    )

    builder_parameters = inspect.signature(
        replacement_transaction.build_installation_transaction
    ).parameters
    assert set(builder_parameters) == {
        "catalog",
        "host_state_store",
        "gc",
    }

    tx_parameters = inspect.signature(
        replacement_transaction.PluginInstallationTransaction.install_or_replace
    ).parameters
    assert set(tx_parameters) == {
        "self",
        "request",
        "prepare_payload",
        "validate_channel_specific",
        "post_stop_pre_commit",
        "post_commit_validate",
        "on_rollback_start",
    }

    cli_builder_keywords = _call_keywords(
        plugin_cli_service.PluginCliService._replace_with_generation_transaction,
        "build_installation_transaction",
    )
    market_builder_keywords = _call_keywords(
        _market_bridge_install._replace_market_plugin_transaction.__wrapped__,
        "build_installation_transaction",
    )
    cli_tx_keywords = _call_keywords(
        plugin_cli_service.PluginCliService._replace_with_generation_transaction,
        "install_or_replace",
    )
    market_tx_keywords = _call_keywords(
        _market_bridge_install._replace_market_plugin_transaction.__wrapped__,
        "install_or_replace",
    )

    constant_dependencies = {
        "is_running",
        "stop_plugin",
        "start_plugin",
        "refresh_registry",
        "evict_modules",
        "revoke_hot_reload_recovery",
    }
    assert cli_builder_keywords.isdisjoint(constant_dependencies)
    assert market_builder_keywords.isdisjoint(constant_dependencies)
    assert None not in cli_builder_keywords
    assert None not in market_builder_keywords
    assert None not in cli_tx_keywords
    assert None not in market_tx_keywords

    market_params = inspect.signature(
        market_bridge._replace_market_plugin_transaction
    ).parameters
    assert {
        "prepare_payload",
        "transaction_request",
        "catalog",
        "host_state_store",
        "post_commit_validate_channel",
        "on_rollback_start",
    }.issubset(set(market_params))
    assert {
        "replace_kwargs",
        "install_new",
        "validate_channel_specific",
        "restore_source_before_restart",
    }.isdisjoint(set(market_params))


@pytest.mark.asyncio
async def test_market_channel_validation_runs_inside_operation_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exec_root = tmp_path / "plugins"
    store = HostStateStore(path=tmp_path / "host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=tmp_path / "builtin",
        host_state_store=store,
    )
    old_rel, plugin_dir = catalog.allocate_generation_dir("demo")
    (plugin_dir / "plugin.toml").write_text(
        '[plugin]\nid = "demo"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )

    def _seed(draft: dict[str, object]) -> None:
        installs = draft.setdefault("installs", {})
        assert isinstance(installs, dict)
        installs[make_install_key("user", old_rel)] = {
            "root_id": "user",
            "rel_code_path": old_rel,
            "channel": "market",
            "reason": "user_requested",
            "plugin_id": "demo",
            "removed": False,
        }

    store.mutate(_seed)

    entry = market_bridge.LockEntry(
        root_id="user",
        directory_name=old_rel,
        plugin_id="demo",
        package_id="demo",
        channel="market",
        reason="user_requested",
        installed_at="2026-08-31T00:00:00.000000Z",
        updated_at="2026-08-31T00:00:00.000000Z",
        last_seen_at="2026-08-31T00:00:00.000000Z",
    )
    manager = type(
        "Manager",
        (),
        {"find_active_user_entry": lambda self, _plugin_id: entry},
    )()

    async def not_running(_plugin_id: str) -> bool:
        return False

    monkeypatch.setattr(replacement_transaction, "plugin_is_running", not_running)

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        (new_plugin_dir / "plugin.toml").write_text(
            '[plugin]\nid = "demo"\nversion = "2.0.0"\n',
            encoding="utf-8",
        )
        return {"installed": True}

    lock_states: list[bool] = []

    async def validate_channel_specific(_new_plugin_dir: Path) -> None:
        lock_states.append(operation_lock._operation_lock_is_held_by_current_task())

    result = await market_bridge._replace_market_plugin_transaction(
        manager=manager,  # type: ignore[arg-type]
        expected_plugin_id="demo",
        original_entry=entry,
        original_entry_fingerprint=market_bridge._market_entry_fingerprint(entry),
        installed_package_id="demo",
        plugin_dir=plugin_dir,
        layout=resolve_plugin_layout(
            "demo",
            plugin_dir,
            storage_root=tmp_path / "runtime-data",
        ),
        prepare_payload=prepare_payload,
        transaction_request=InstallTransactionRequest(
            plugin_id="demo",
            channel="market",
        ),
        catalog=catalog,
        host_state_store=store,
        post_commit_validate_channel=validate_channel_specific,
    )

    assert isinstance(result, InstallTransactionResult)
    assert result.payload_result == {"installed": True}
    assert result.rollback_status == "not_needed"
    assert lock_states == [True]
