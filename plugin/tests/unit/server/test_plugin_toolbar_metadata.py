from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugin.config.schema import ConfigValidationError, validate_plugin_config
from plugin.core.registry import _build_plugin_meta, _entry_preview
from plugin.server.application.config.validation import validate_config_updates
from plugin.server.application.plugins import query_service
from plugin.server.application.plugins.registry_service import _packaged_entries_preview
from plugin.server.domain.errors import ServerDomainError

pytestmark = pytest.mark.plugin_unit


def _base_manifest(toolbar: dict[str, object] | None = None) -> dict[str, object]:
    plugin_sec: dict[str, object] = {
        "id": "demo_plugin",
        "name": "Demo Plugin",
        "entry": "plugins.demo_plugin:DemoPlugin",
        "version": "1.0.0",
    }
    if toolbar is not None:
        plugin_sec["toolbar"] = toolbar
    return {"plugin": plugin_sec}


@pytest.mark.parametrize(
    ("toolbar", "expected"),
    [
        ({"default_action": "auto"}, {"default_action": "auto", "entry_id": None, "motif": None}),
        ({"default_action": "quick_actions"}, {"default_action": "quick_actions", "entry_id": None, "motif": None}),
        ({"default_action": "panel"}, {"default_action": "panel", "entry_id": None, "motif": None}),
        ({"default_action": "toggle", "motif": "star-loupe"}, {"default_action": "toggle", "entry_id": None, "motif": "star-loupe"}),
        (
            {"default_action": "entry", "entry_id": "get_weather", "motif": "sunny-umbrella"},
            {"default_action": "entry", "entry_id": "get_weather", "motif": "sunny-umbrella"},
        ),
        ({"motif": "orbit-bridge"}, {"default_action": None, "entry_id": None, "motif": "orbit-bridge"}),
    ],
)
def test_plugin_toolbar_schema_accepts_valid_configs(
    toolbar: dict[str, object],
    expected: dict[str, object],
) -> None:
    validated = validate_plugin_config(_base_manifest(toolbar))
    assert validated.plugin.toolbar is not None
    assert validated.plugin.toolbar.model_dump() == expected


@pytest.mark.parametrize(
    "toolbar",
    [
        {"default_action": "unknown"},
        {"default_action": "PANEL"},
        {"default_action": "entry"},
        {"default_action": "entry", "entry_id": "   "},
        {"default_action": "entry", "entry_id": "../escape"},
        {"default_action": "entry", "entry_id": ".."},
        {"entry_id": "get_weather"},
        {"default_action": "panel", "entry_id": "get_weather"},
        {"default_action": "auto", "entry_id": "get_weather"},
        {"default_action": "auto", "motif": "Star-Loupe"},
        {"default_action": "auto", "motif": "Bad_Motif!"},
        {"default_action": "auto", "motif": "-leading-dash"},
        {"default_action": "auto", "unexpected_key": True},
    ],
)
def test_plugin_toolbar_schema_rejects_invalid_configs(toolbar: dict[str, object]) -> None:
    with pytest.raises(ConfigValidationError):
        validate_plugin_config(_base_manifest(toolbar))


def test_validate_config_updates_validates_plugin_toolbar() -> None:
    valid = validate_config_updates(
        updates={
            "plugin": {
                "toolbar": {
                    "default_action": "entry",
                    "entry_id": "get_weather",
                    "motif": "sunny-umbrella",
                }
            }
        }
    )
    assert isinstance(valid["plugin"], dict)

    with pytest.raises(ServerDomainError) as exc_info:
        validate_config_updates(updates={"plugin": {"toolbar": {"default_action": "entry"}}})
    assert exc_info.value.code == "INVALID_CONFIG_UPDATE"
    assert exc_info.value.status_code == 400


def test_build_plugin_meta_preserves_normalized_toolbar_without_importing_plugin() -> None:
    pdata = {
        "id": "demo_plugin",
        "name": "Demo",
        "description": "desc",
        "toolbar": {
            "default_action": "entry",
            "entry_id": "quick_ping",
            "motif": "sunny-umbrella",
        },
    }
    meta = _build_plugin_meta("demo_plugin", pdata)
    assert meta.toolbar == {
        "default_action": "entry",
        "entry_id": "quick_ping",
        "motif": "sunny-umbrella",
    }

    # Invalid toolbar block (mismatched entry_id on panel) is ignored without failing plugin load
    meta_invalid = _build_plugin_meta(
        "demo_plugin",
        {"id": "demo_plugin", "name": "Demo", "toolbar": {"default_action": "panel", "entry_id": "ignored"}},
    )
    assert meta_invalid.toolbar is None


def test_entry_preview_carries_quick_action_fields_only_when_enabled() -> None:
    quick_meta = SimpleNamespace(
        id="get_weather",
        name="Weather",
        description="Get weather",
        event_type="plugin_entry",
        input_schema={"type": "object", "properties": {}},
        return_message="",
        timeout=None,
        llm_result_fields=[],
        llm_result_schema={},
        metadata={},
        quick_action=True,
        quick_action_config=SimpleNamespace(icon="sun", priority=10),
    )
    plain_meta = SimpleNamespace(
        id="plain_tool",
        name="Plain",
        description="Plain tool",
        event_type="plugin_entry",
        input_schema={"type": "object", "properties": {}},
        return_message="",
        timeout=None,
        llm_result_fields=[],
        llm_result_schema={},
        metadata={},
        quick_action=False,
        quick_action_config=None,
    )
    quick_preview = _entry_preview("demo", "demo.get_weather", quick_meta)
    plain_preview = _entry_preview("demo", "demo.plain_tool", plain_meta)

    assert quick_preview["quick_action"] is True
    assert quick_preview["quick_action_config"] == {"icon": "sun", "priority": 10}
    assert "quick_action" not in plain_preview
    assert "quick_action_config" not in plain_preview


def test_packaged_entries_preview_backfills_quick_action_from_packaged_handlers(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "sample_plugin"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "__init__.py").write_text("class SamplePlugin:\n    pass\n", encoding="utf-8")

    from plugin.server.infrastructure import packaged_metadata

    payload = {
        "schema_version": packaged_metadata.PACKAGED_METADATA_SCHEMA_VERSION,
        "sdk_version": packaged_metadata.SDK_VERSION,
        "source_sha256": packaged_metadata.compute_source_sha256(plugin_dir),
        "source_files": packaged_metadata.source_file_names(plugin_dir)[0],
        "source_bytes": packaged_metadata.source_stat_summary(plugin_dir).total_bytes,
        "entries": [
            {
                "id": "fast_check",
                "name": "Fast Check",
                "description": "Zero-arg check",
                "input_schema": {"type": "object", "properties": {}},
            },
            {
                "id": "needs_city",
                "name": "Needs City",
                "description": "Requires city",
                "input_schema": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                },
            },
        ],
        "handlers": {
            "fast_check": {
                "event_type": "plugin_entry",
                "id": "fast_check",
                "quick_action": True,
                "quick_action_config": {"icon": "sun", "priority": 25},
            },
            "needs_city": {
                "event_type": "plugin_entry",
                "id": "needs_city",
                "quick_action": True,
                "quick_action_config": {"priority": 5},
            },
        },
        "entry_methods": {},
        "entries_config_sha256": packaged_metadata.entries_config_digest({}, {}),
    }
    (plugin_dir / packaged_metadata.PACKAGED_METADATA_FILENAME).write_text(
        json.dumps(payload), encoding="utf-8"
    )

    ctx = SimpleNamespace(toml_path=plugin_dir / "plugin.toml", conf={}, pdata={})
    preview = _packaged_entries_preview(ctx, "sample_plugin")
    assert preview
    by_id = {str(item["id"]): item for item in preview}
    assert by_id["fast_check"]["quick_action"] is True
    assert by_id["fast_check"]["quick_action_config"] == {"priority": 25, "icon": "sun"}
    assert by_id["needs_city"]["quick_action"] is True
    assert query_service._entry_has_required_params(by_id["fast_check"]["input_schema"]) is False
    assert query_service._entry_has_required_params(by_id["needs_city"]["input_schema"]) is True


def test_real_builtin_lifekit_packaged_metadata_yields_six_zero_arg_quick_actions() -> None:
    repo_root = Path(__file__).resolve().parents[4]
    lifekit_dir = repo_root / "plugin" / "plugins" / "lifekit"
    assert (lifekit_dir / "plugin.meta.json").is_file()

    ctx = SimpleNamespace(toml_path=lifekit_dir / "plugin.toml", conf={}, pdata={})
    preview = _packaged_entries_preview(ctx, "lifekit")
    assert preview
    quick_zero_arg = {
        str(item["id"])
        for item in preview
        if item.get("quick_action") is True
        and not query_service._entry_has_required_params(item.get("input_schema"))
    }
    quick_with_required = {
        str(item["id"])
        for item in preview
        if item.get("quick_action") is True
        and query_service._entry_has_required_params(item.get("input_schema"))
    }
    assert quick_zero_arg == {
        "get_weather",
        "hourly_forecast",
        "travel_advice",
        "air_quality",
        "food_recommend",
        "random_recipe",
    }
    assert quick_with_required == {
        "countdown",
        "currency_convert",
        "search_nearby",
        "search_recipe",
        "trip_advice",
        "unit_convert",
    }


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        (None, False),
        ({}, False),
        ({"type": "object", "properties": {}}, False),
        ({"type": "object", "properties": {"city": {"type": "string"}}, "required": []}, False),
        ({"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}, True),
        # Whitespace-only required property names (e.g. Field(alias=" ")) still require arguments
        ({"type": "object", "properties": {" ": {"type": "string"}}, "required": [" "]}, True),
        ({"type": "object", "properties": {"": {"type": "string"}}, "required": [""]}, True),
        # Root-level combinator / value / object constraints fail closed unless {} is proven valid
        ({"type": "object", "properties": {}, "allOf": [{"required": ["city"]}]}, True),
        ({"type": "object", "properties": {}, "anyOf": [{"required": ["a"]}, {"required": ["b"]}]}, True),
        ({"type": "object", "properties": {}, "oneOf": [{"required": ["a"]}]}, True),
        ({"type": "object", "properties": {}, "$ref": "#/$defs/Payload"}, True),
        ({"type": "object", "properties": {}, "minProperties": 1}, True),
        ({"type": "object", "properties": {"city": {"type": "string"}}, "enum": [{"city": "Paris"}]}, True),
        ({"type": "object", "properties": {"city": {"type": "string"}}, "const": {"city": "Paris"}}, True),
        ({"type": "object", "properties": {}, "const": None}, True),
        ({"type": "object", "properties": {}, "enum": [{}, {"city": "Paris"}]}, False),
        ({"type": "object", "properties": {}, "const": {}}, False),
        ({"type": "array"}, True),
        # PLACEHOLDER_INPUT_SCHEMA from unscanned entries must fail closed
        ({"type": "object", "additionalProperties": True}, True),
    ],
)
def test_entry_has_required_params_fails_closed_on_placeholder_schema(
    schema: object,
    expected: bool,
) -> None:
    assert query_service._entry_has_required_params(schema) is expected


def test_summary_entry_builders_attach_quick_action_and_required_param_flags() -> None:
    handler_meta = SimpleNamespace(
        event_type="plugin_entry",
        id="live_quick",
        name="Live Quick",
        description="Live quick action",
        timeout=10,
        input_schema={"type": "object", "properties": {}},
        quick_action=True,
        quick_action_config={"icon": "spark", "priority": 7},
    )
    entries, seen = query_service._build_entry_summaries_from_handlers(
        plugin_id="demo",
        handlers_snapshot={"demo.live_quick": SimpleNamespace(meta=handler_meta)},
    )
    query_service._append_entry_summaries_from_preview(
        plugin_id="demo",
        plugin_meta={
            "entries_preview": [
                {
                    "id": "preview_quick",
                    "name": "Preview Quick",
                    "description": "From preview",
                    "input_schema": {"type": "object", "additionalProperties": True},
                    "quick_action": True,
                    "quick_action_config": {"priority": 3},
                },
                {
                    "id": "preview_plain",
                    "name": "Plain",
                    "description": "",
                    "input_schema": {"type": "object", "properties": {}},
                },
            ]
        },
        entries=entries,
        seen=seen,
    )

    by_id = {str(item["id"]): item for item in entries}
    assert by_id["live_quick"]["quick_action"] is True
    assert by_id["live_quick"]["quick_action_config"] == {"priority": 7, "icon": "spark"}
    assert by_id["live_quick"]["has_required_params"] is False

    assert by_id["preview_quick"]["quick_action"] is True
    assert by_id["preview_quick"]["quick_action_config"] == {"priority": 3}
    assert by_id["preview_quick"]["has_required_params"] is True

    assert "quick_action" not in by_id["preview_plain"]
    assert by_id["preview_plain"]["has_required_params"] is False


@pytest.mark.parametrize("bad_priority", [float("inf"), float("-inf"), float("nan"), "not-a-number", True])
def test_quick_action_priority_non_finite_values_fall_back_to_zero(bad_priority: object) -> None:
    entry: dict[str, object] = {}
    query_service._attach_quick_action_summary_fields(
        entry,
        {"quick_action": True, "quick_action_config": {"priority": bad_priority, "icon": "sun"}},
    )
    assert entry["quick_action"] is True
    assert entry["quick_action_config"] == {"priority": 0, "icon": "sun"}

    preview = _entry_preview(
        "demo",
        "demo.act",
        SimpleNamespace(
            id="act",
            name="Act",
            description="",
            event_type="plugin_entry",
            input_schema={},
            return_message="",
            timeout=None,
            llm_result_fields=[],
            llm_result_schema={},
            metadata={},
            quick_action=True,
            quick_action_config={"priority": bad_priority},
        ),
    )
    assert preview["quick_action_config"] == {"priority": 0}


def test_prepare_plugin_projection_exposes_has_panel_and_toolbar(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        query_service,
        "_build_plugin_list_actions_from_meta",
        lambda plugin_id, plugin_meta: (
            [{"id": "open_panel", "label": "Open Panel"}]
            if plugin_id == "with_panel"
            else [{"id": "open_guide", "label": "Guide"}]
        ),
    )

    panel_info, _ = query_service._prepare_plugin_projection(
        plugin_id="with_panel",
        plugin_meta={
            "id": "with_panel",
            "name": "With Panel",
            "toolbar": {"default_action": "panel", "motif": "orbit-bridge"},
        },
        running_plugin_ids={"with_panel"},
        locale="en",
        autostart_pending_ids=frozenset(),
        install_source_by_plugin_id={},
        install_source_by_directory_name={},
        fields=query_service._PLUGIN_SUMMARY_FIELDS,
        include_empty_i18n=True,
    )
    plain_info, _ = query_service._prepare_plugin_projection(
        plugin_id="no_panel",
        plugin_meta={"id": "no_panel", "name": "No Panel"},
        running_plugin_ids=set(),
        locale="en",
        autostart_pending_ids=frozenset(),
        install_source_by_plugin_id={},
        install_source_by_directory_name={},
        fields=query_service._PLUGIN_SUMMARY_FIELDS,
        include_empty_i18n=True,
    )

    assert panel_info["has_panel"] is True
    assert panel_info["toolbar"] == {"default_action": "panel", "motif": "orbit-bridge"}
    assert plain_info["has_panel"] is False
    assert "toolbar" not in plain_info
