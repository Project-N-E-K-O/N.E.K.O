from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from plugin.core.state import state
from plugin.core.ui_manifest import normalize_plugin_ui_manifest
from plugin._types.exceptions import PluginExecutionError
from plugin.server.application import config as config_application
from plugin.server.domain.errors import ServerDomainError
from plugin.server.application.plugins import ui_query_service as ui_query_module
from plugin.server.application.plugins.ui_query_service import (
    _build_plugin_list_actions_from_meta,
    _get_static_ui_config_from_meta,
    _PLUGIN_NOT_RUNNING_MESSAGE_EN,
    PluginUiQueryService,
)


def test_resolve_hosted_entry_timeout_uses_registered_entry_metadata(monkeypatch) -> None:
    handler = SimpleNamespace(
        meta=SimpleNamespace(
            event_type="plugin_entry",
            id="authorize",
            timeout=25.0,
            extra={},
            metadata={},
        )
    )
    monkeypatch.setattr(
        state,
        "get_event_handlers_snapshot_cached",
        lambda **_kwargs: {"demo.authorize": handler},
    )

    assert ui_query_module._resolve_hosted_entry_timeout("demo", "authorize") == 25.0


def test_static_ui_config_infers_from_config_path_when_missing(tmp_path) -> None:
    root = tmp_path
    plugin_dir = root / "demo_plugin"
    static_dir = plugin_dir / "static"
    static_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    (static_dir / "index.html").write_text("<html></html>", encoding="utf-8")

    config = _get_static_ui_config_from_meta({
        "id": "demo",
        "config_path": str(plugin_dir / "plugin.toml"),
    })

    assert config is not None
    assert config["enabled"] is True
    assert config["directory"] == str(static_dir)
    assert config["inferred"] is True


def test_build_plugin_list_actions_infers_open_ui_and_normalizes_custom_actions(tmp_path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    static_dir = plugin_dir / "static"
    static_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    (static_dir / "index.html").write_text("<html></html>", encoding="utf-8")

    actions = _build_plugin_list_actions_from_meta(
        "demo",
        {
            "id": "demo",
            "config_path": str(plugin_dir / "plugin.toml"),
            "list_actions": [
                {"id": "docs", "kind": "url", "label": "Docs", "target": "https://example.com/{plugin_id}"},
                {"id": "delete", "kind": "builtin", "confirm_mode": "hold", "danger": True},
                {"id": "broken"},
                "invalid",
            ],
        },
    )

    assert actions == [
        {
            "id": "docs",
            "kind": "url",
            "label": "Docs",
            "target": "https://example.com/demo",
        },
        {
            "id": "delete",
            "kind": "builtin",
            "confirm_mode": "hold",
            "danger": True,
        },
        {
            "id": "open_ui",
            "kind": "ui",
            "target": "/plugin/demo/ui/",
            "open_in": "new_tab",
        },
        {
            "id": "open_panel",
            "kind": "route",
            "target": "/plugins/demo?tab=panel",
        },
    ]


def test_surface_context_includes_config_snapshot_only_with_permission(monkeypatch, tmp_path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    plugin_dir.mkdir()
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["state:read", "config:read"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    class _ConfigService:
        async def get_plugin_config(self, *, plugin_id: str) -> dict[str, object]:
            assert plugin_id == "demo"
            return {
                "plugin_id": "demo",
                "config": {"plugin": {"id": "demo"}, "feature": {"enabled": True}},
                "last_modified": "2026-01-01T00:00:00",
                "profiles_state": {"config_profiles": {"active": None}},
            }

    monkeypatch.setattr(config_application, "ConfigQueryService", _ConfigService)
    with state.acquire_plugins_write_lock():
        previous = state.plugins.get("demo")
        state.plugins["demo"] = {
            "id": "demo",
            "config_path": str(config_path),
            "plugin_ui": plugin_ui,
            "entries": [],
        }
    try:
        context = asyncio.run(PluginUiQueryService().get_surface_context("demo", kind="panel", surface_id="main"))
    finally:
        with state.acquire_plugins_write_lock():
            if previous is None:
                state.plugins.pop("demo", None)
            else:
                state.plugins["demo"] = previous

    assert context["config"]["value"]["feature"] == {"enabled": True}
    assert context["config"]["readonly"] is True
    assert context["actions"] == []


def test_surface_context_reports_host_open_path_roots(monkeypatch, tmp_path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    plugin_dir.mkdir()
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    storage_root = tmp_path / "storage"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))
    plugin_ui = normalize_plugin_ui_manifest(
        {"plugin": {"ui": {"panel": [{"id": "main", "entry": "ui/panel.tsx"}]}}},
        plugin_id="demo",
    )
    with state.acquire_plugins_write_lock():
        previous = state.plugins.get("demo")
        state.plugins["demo"] = {
            "id": "demo",
            "config_path": str(config_path),
            "plugin_ui": plugin_ui,
            "entries": [],
        }
    try:
        context = asyncio.run(PluginUiQueryService().get_surface_context("demo", kind="panel", surface_id="main"))
    finally:
        with state.acquire_plugins_write_lock():
            if previous is None:
                state.plugins.pop("demo", None)
            else:
                state.plugins["demo"] = previous

    assert context["paths"] == {
        "plugin_dir": str(plugin_dir.resolve()),
        "plugin_dir_unresolved": None,
        "data_dir": str(storage_root.resolve() / "plugins" / "demo" / "data"),
    }


def test_surface_paths_also_report_a_symlinked_plugin_dir(tmp_path) -> None:
    real_dir = tmp_path / "real_plugin"
    real_dir.mkdir()
    (real_dir / "plugin.toml").write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    link_dir = tmp_path / "linked_plugin"
    try:
        link_dir.symlink_to(real_dir, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")

    paths = ui_query_module._hosted_surface_paths("demo", {"config_path": str(link_dir / "plugin.toml")})

    assert paths["plugin_dir"] == str(real_dir.resolve())
    assert paths["plugin_dir_unresolved"] == str(link_dir)

    dotted = ui_query_module._hosted_surface_paths(
        "demo", {"config_path": str(link_dir / ".." / "linked_plugin" / "plugin.toml")},
    )
    assert dotted["plugin_dir_unresolved"] is None


def test_surface_source_includes_same_plugin_relative_dependencies(tmp_path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    ui_dir = plugin_dir / "ui"
    nested_dir = ui_dir / "nested"
    nested_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    (ui_dir / "panel.tsx").write_text(
        "import { label } from './shared'\n"
        "export default function Panel() { return <strong>{label}</strong> }\n",
        encoding="utf-8",
    )
    (ui_dir / "shared.ts").write_text(
        "import { suffix } from './nested/suffix'\n"
        "export const label = `shared ${suffix}`\n",
        encoding="utf-8",
    )
    (nested_dir / "suffix.ts").write_text(
        "export const suffix = 'wrong extension'\n",
        encoding="utf-8",
    )
    (nested_dir / "suffix.tsx").write_text("export const suffix = 'ok'\n", encoding="utf-8")
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["state:read"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    plugins_backup = dict(state.plugins)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "plugin_ui": plugin_ui,
                "entries": [],
            }

        payload = asyncio.run(PluginUiQueryService().get_surface_source("demo", kind="panel", surface_id="main"))
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)

    assert payload["source"].startswith("import { label }")
    assert payload["dependencies"] == [
        {"path": "ui/nested/suffix.tsx", "source": "export const suffix = 'ok'\n"},
        {
            "path": "ui/shared.ts",
            "source": "import { suffix } from './nested/suffix'\nexport const label = `shared ${suffix}`\n",
        },
    ]


def test_surface_source_skips_unresolved_relative_specifiers(tmp_path) -> None:
    # The backend only over-collects; a specifier that resolves to no file is
    # skipped. The frontend linker reports it with file:line:column instead.
    payload = _run_single_surface(
        tmp_path,
        "import { label } from './missing'\n"
        "import { other } from './present'\n"
        "export default function Panel() { return <strong>{label + other}</strong> }\n",
        {"present.ts": "export const other = 'ok'\n"},
    )
    assert [item["path"] for item in payload["dependencies"]] == ["ui/present.ts"]


def test_surface_source_ignores_commented_and_string_imports(tmp_path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    ui_dir = plugin_dir / "ui"
    ui_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    (ui_dir / "panel.tsx").write_text(
        "/* import { fake } from './missing-block' */\n"
        "// export { fake } from './missing-line'\n"
        "const sample = `import { fake } from './missing-template'`\n"
        r"const re = /import { fake } from '.\/missing-regex'/" "\n"
        "import { label } from './shared'\n"
        "export default function Panel() { return <strong>{label + sample + re.source}</strong> }\n",
        encoding="utf-8",
    )
    (ui_dir / "shared.ts").write_text("export const label = 'ok'\n", encoding="utf-8")
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["state:read"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    plugins_backup = dict(state.plugins)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "plugin_ui": plugin_ui,
                "entries": [],
            }

        payload = asyncio.run(PluginUiQueryService().get_surface_source("demo", kind="panel", surface_id="main"))
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)

    assert payload["dependencies"] == [
        {"path": "ui/shared.ts", "source": "export const label = 'ok'\n"},
    ]


def test_surface_source_ignores_jsx_text_imports(tmp_path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    ui_dir = plugin_dir / "ui"
    ui_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    (ui_dir / "panel.tsx").write_text(
        "const sample = <pre>\n"
        "import ghost from './missing-top-level-jsx'\n"
        "</pre>\n"
        "export default function Panel() {\n"
        "  return <pre>\n"
        "import ghost from './missing-jsx-text'\n"
        "</pre>\n"
        "}\n",
        encoding="utf-8",
    )
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["state:read"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    plugins_backup = dict(state.plugins)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "plugin_ui": plugin_ui,
                "entries": [],
            }

        payload = asyncio.run(PluginUiQueryService().get_surface_source("demo", kind="panel", surface_id="main"))
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)

    assert payload["dependencies"] == []


def test_surface_source_allows_comments_after_from_keyword(tmp_path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    ui_dir = plugin_dir / "ui"
    ui_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    (ui_dir / "panel.tsx").write_text(
        "import { label } from /* dependency hint */ './shared'\n"
        "export default function Panel() { return <strong>{label}</strong> }\n",
        encoding="utf-8",
    )
    (ui_dir / "shared.ts").write_text("export const label = 'ok'\n", encoding="utf-8")
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["state:read"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    plugins_backup = dict(state.plugins)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "plugin_ui": plugin_ui,
                "entries": [],
            }

        payload = asyncio.run(PluginUiQueryService().get_surface_source("demo", kind="panel", surface_id="main"))
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)

    assert payload["dependencies"] == [
        {"path": "ui/shared.ts", "source": "export const label = 'ok'\n"},
    ]


def test_surface_source_skips_inline_type_only_imports_and_exports(tmp_path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    ui_dir = plugin_dir / "ui"
    ui_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    (ui_dir / "panel.tsx").write_text(
        "import { type Label } from './types'\n"
        "export default function Panel() {\n"
        "  const label = 'ok' as Label\n"
        "  return <strong>{label}</strong>\n"
        "}\n",
        encoding="utf-8",
    )
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["state:read"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    plugins_backup = dict(state.plugins)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "plugin_ui": plugin_ui,
                "entries": [],
            }

        payload = asyncio.run(PluginUiQueryService().get_surface_source("demo", kind="panel", surface_id="main"))
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)

    assert payload["dependencies"] == []


def test_surface_source_skips_multiline_inline_type_only_imports_and_exports(tmp_path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    ui_dir = plugin_dir / "ui"
    ui_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    (ui_dir / "panel.tsx").write_text(
        "import { type\n"
        "  Label } from './types'\n"
        "export default function Panel() {\n"
        "  const label = 'ok' as Label\n"
        "  return <strong>{label}</strong>\n"
        "}\n",
        encoding="utf-8",
    )
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["state:read"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    plugins_backup = dict(state.plugins)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "plugin_ui": plugin_ui,
                "entries": [],
            }

        payload = asyncio.run(PluginUiQueryService().get_surface_source("demo", kind="panel", surface_id="main"))
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)

    assert payload["dependencies"] == []


def test_surface_source_keeps_mixed_inline_type_and_runtime_imports(tmp_path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    ui_dir = plugin_dir / "ui"
    ui_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    (ui_dir / "panel.tsx").write_text(
        "import { type Label, label } from './types'\n"
        "export default function Panel() { return <strong>{label as Label}</strong> }\n",
        encoding="utf-8",
    )
    (ui_dir / "types.ts").write_text(
        "export type Label = string\n"
        "export const label = 'mixed'\n",
        encoding="utf-8",
    )
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["state:read"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    plugins_backup = dict(state.plugins)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "plugin_ui": plugin_ui,
                "entries": [],
            }

        payload = asyncio.run(PluginUiQueryService().get_surface_source("demo", kind="panel", surface_id="main"))
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)

    assert payload["dependencies"] == [
        {"path": "ui/types.ts", "source": "export type Label = string\nexport const label = 'mixed'\n"},
    ]


def test_surface_source_resolves_dotted_basename_dependency(tmp_path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    ui_dir = plugin_dir / "ui"
    ui_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    (ui_dir / "panel.tsx").write_text(
        "import { label } from './theme.dark'\n"
        "export default function Panel() { return <strong>{label}</strong> }\n",
        encoding="utf-8",
    )
    (ui_dir / "theme.dark.ts").write_text(
        "export const label = 'dark'\n",
        encoding="utf-8",
    )
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["state:read"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    plugins_backup = dict(state.plugins)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "plugin_ui": plugin_ui,
                "entries": [],
            }

        payload = asyncio.run(PluginUiQueryService().get_surface_source("demo", kind="panel", surface_id="main"))
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)

    assert payload["dependencies"] == [
        {"path": "ui/theme.dark.ts", "source": "export const label = 'dark'\n"},
    ]


def _run_single_surface(
    tmp_path,
    panel_source: str,
    extra_files: dict[str, str],
    *,
    locale: str | None = None,
):
    plugin_dir = tmp_path / "demo_plugin"
    ui_dir = plugin_dir / "ui"
    ui_dir.mkdir(parents=True, exist_ok=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    (ui_dir / "panel.tsx").write_text(panel_source, encoding="utf-8")
    for name, body in extra_files.items():
        (ui_dir / name).write_text(body, encoding="utf-8")
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["state:read"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )
    plugins_backup = dict(state.plugins)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "plugin_ui": plugin_ui,
                "entries": [],
            }
        return asyncio.run(
            PluginUiQueryService().get_surface_source("demo", kind="panel", surface_id="main", locale=locale)
        )
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)


def test_surface_source_reports_served_source_path_for_default_entry(tmp_path) -> None:
    payload = _run_single_surface(
        tmp_path,
        "export default function Panel() { return <strong>ok</strong> }\n",
        {},
    )
    assert payload["entry"] == "ui/panel.tsx"
    assert payload["source_path"] == "ui/panel.tsx"


def test_surface_source_reports_localized_source_path_and_unsuffixed_sibling_dependency(tmp_path) -> None:
    # A localized entry that re-uses the default one: `./panel` must stay a
    # separate module from the served `panel.zh-TW.tsx`, not a cycle.
    payload = _run_single_surface(
        tmp_path,
        "export function Body() { return <strong>default</strong> }\n",
        {
            "panel.zh-TW.tsx": (
                "import { Body } from './panel'\n"
                "export default function Panel() { return <Body /> }\n"
            ),
        },
        locale="zh-TW",
    )
    assert payload["entry"] == "ui/panel.tsx"
    assert payload["source_path"] == "ui/panel.zh-TW.tsx"
    assert payload["source_locale"] == "zh-TW"
    assert [item["path"] for item in payload["dependencies"]] == ["ui/panel.tsx"]


def test_surface_source_includes_empty_named_imports_as_side_effect_deps(tmp_path) -> None:
    payload = _run_single_surface(
        tmp_path,
        "import {} from './setup'\n"
        "export default function Panel() { return <strong>ok</strong> }\n",
        {"setup.ts": "globalThis.__hostedSetupRan = true\n"},
    )
    assert payload["dependencies"] == [
        {"path": "ui/setup.ts", "source": "globalThis.__hostedSetupRan = true\n"},
    ]


def test_surface_source_keeps_value_import_named_type(tmp_path) -> None:
    payload = _run_single_surface(
        tmp_path,
        "import { type as kind } from './helper'\n"
        "import type from './default_type_value'\n"
        "export default function Panel() { return <strong>{kind + type}</strong> }\n",
        {
            "helper.ts": "export const type = 'value'\n",
            "default_type_value.ts": "export default 'default'\n",
        },
    )
    assert [item["path"] for item in payload["dependencies"]] == [
        "ui/helper.ts",
        "ui/default_type_value.ts",
    ]


@pytest.mark.parametrize("clause", ["{ type as as Alias }", "{ type as }"])
def test_surface_source_skips_type_only_imports_of_a_type_named_as(tmp_path, clause) -> None:
    # TypeScript erases both forms (a type named `as`), so no runtime file is needed.
    payload = _run_single_surface(
        tmp_path,
        f"import {clause} from './types'\n"
        "export default function Panel() { return <strong>ok</strong> }\n",
        {},
    )
    assert payload["dependencies"] == []


@pytest.mark.parametrize(
    "prefix",
    [
        pytest.param("const of = 4; const half = of / 2; void half;\n", id="of-identifier-division"),
        pytest.param("function f(of) { return of / 2 } void f;\n", id="of-parameter-division"),
        pytest.param("for (const item of /a}/.exec('a}') || []) { void item }\n", id="for-of-regex"),
        pytest.param("type of = number; const half = (4 as of / 2); void half;\n", id="of-type-after-as"),
        pytest.param("let x; for ((x) of /[(]/.exec('(') || []) {}\n", id="for-of-parenthesized-target"),
        pytest.param("const o = {}; for (o.const of /[(]/.exec('(') || []) {}\n", id="for-of-member-named-const"),
        pytest.param("for (const of of /[(]/.exec('(') || []) {}\n", id="for-of-binding-named-of"),
        pytest.param(
            "async function loadAll() { for await (const v of /[(]/.exec('(') || []) {} } void loadAll;\n",
            id="for-await-of-regex",
        ),
        pytest.param(
            "function g() { let y; for ((y) of /[(]/.exec('(') || []) {} const of = 4; return of / 2 }\n",
            id="nested-for-of-and-of-division",
        ),
        pytest.param(
            "const of = 4; for (let i = of / 2; i < of / 2; i += of / 2) {}\n",
            id="classic-for-header-of-division",
        ),
        pytest.param(
            "const of = 4; const o = { for: (n) => n }; o.for(of / 2);\n",
            id="member-call-named-for",
        ),
        pytest.param(
            "for (let i = 0; i < 1; i++) {}\nfor (const m of /[(]/.exec('(') || []) {}\n",
            id="for-of-regex-after-classic-for",
        ),
        pytest.param(
            "type of = number; for (let i = 4 as of / 2; i < 1; i++) {}\n",
            id="classic-for-initializer-as-of-division",
        ),
        pytest.param("let x: any; for (x! of /[(]/.exec('(') || []) {}\n", id="for-of-non-null-target"),
    ],
)
def test_surface_source_keeps_import_after_contextual_of(tmp_path, prefix) -> None:
    payload = _run_single_surface(
        tmp_path,
        f"{prefix}import './helper';\n"
        "export default function Panel() { return <strong>ok</strong> }\n",
        {"helper.ts": "export const ready = true\n"},
    )
    assert [item["path"] for item in payload["dependencies"]] == ["ui/helper.ts"]


def test_surface_source_keeps_value_reexport_with_string_alias(tmp_path) -> None:
    payload = _run_single_surface(
        tmp_path,
        "import './barrel'\n"
        "export default function Panel() { return <strong>ok</strong> }\n",
        {
            "barrel.js": "export { type as \"kind\" } from './helper.js'\n",
            "helper.js": "export const type = 'value'\n",
        },
    )
    # Post-order: a dependency is listed before the module that imports it.
    assert [item["path"] for item in payload["dependencies"]] == ["ui/helper.js", "ui/barrel.js"]


def test_surface_source_keeps_value_import_type_as_as(tmp_path) -> None:
    payload = _run_single_surface(
        tmp_path,
        "import { type as as } from './helper'\n"
        "export default function Panel() { return <strong>{as}</strong> }\n",
        {"helper.ts": "export const type = 'value'\n"},
    )
    assert [item["path"] for item in payload["dependencies"]] == ["ui/helper.ts"]


@pytest.mark.parametrize(
    "prefix",
    [
        pytest.param(chr(0xFEFF), id="utf8-bom"),
        pytest.param(f"const marker = 0{chr(0x2028)}", id="line-separator"),
        pytest.param(f"const marker = 0{chr(0x2029)}", id="paragraph-separator"),
        pytest.param("const view = <Widget extends>Don't</Widget>;\n", id="jsx-boolean-extends"),
        pytest.param("export default <p>Don't</p>;\n", id="export-default-jsx"),
    ],
)
def test_surface_source_keeps_import_after_js_trivia_and_jsx_edge_cases(tmp_path, prefix) -> None:
    payload = _run_single_surface(
        tmp_path,
        f"{prefix}import './helper';\n"
        "export function Panel() { return <strong>ok</strong> }\n",
        {"helper.ts": "export const ready = true\n"},
    )
    assert [item["path"] for item in payload["dependencies"]] == ["ui/helper.ts"]


@pytest.mark.parametrize(
    "binding",
    [
        pytest.param(chr(0x6587), id="cjk"),
        pytest.param(f"cafe{chr(0x0301)}", id="combining-mark"),
        pytest.param(f"* as ns{chr(0x0301)}", id="namespace-combining-mark"),
        # U+037A is ID_Start in JS but not XID_Start (str.isidentifier()).
        pytest.param(f"x{chr(0x037A)}", id="js-id-not-xid"),
        pytest.param(f"* as ns{chr(0x037A)}", id="namespace-js-id-not-xid"),
        pytest.param(chr(0x10400), id="supplementary-plane"),
    ],
)
def test_surface_source_reads_unicode_import_bindings(tmp_path, binding) -> None:
    payload = _run_single_surface(
        tmp_path,
        f"import {binding} from './helper'\n"
        "export default function Panel() { return <strong>ok</strong> }\n",
        {"helper.ts": "export default 'helper'\n"},
    )
    assert [item["path"] for item in payload["dependencies"]] == ["ui/helper.ts"]


def test_surface_source_collects_dependencies_of_deeply_nested_modules(tmp_path) -> None:
    # The collector does not parse, so nesting depth cannot exhaust the stack.
    depth = 5000
    nested = "{a:" * depth + "1" + "}" * depth
    payload = _run_single_surface(
        tmp_path,
        f"const deep = {nested}\n"
        "import { label } from './label'\n"
        "export default function Panel() { return <strong>{String(deep) + label}</strong> }\n",
        {"label.ts": "export const label = 'ok'\n"},
    )
    assert [item["path"] for item in payload["dependencies"]] == ["ui/label.ts"]


@pytest.mark.parametrize(
    ("statement", "filename"),
    [
        pytest.param("import x = require /* note */ ('./part')\n", "part.ts", id="comment-before-require-paren"),
        pytest.param(f"import{chr(0xFEFF)}'./part'\n", "part.ts", id="bom-separator"),
        pytest.param("import \"./it's.ts\"\n", "it's.ts", id="other-quote-in-path"),
        pytest.param(
            "const caption = `import './example`; import './part';\n",
            "part.ts",
            id="fake-import-in-template-before-real-one",
        ),
    ],
)
def test_surface_source_collects_specifier_edge_cases(tmp_path, statement, filename) -> None:
    payload = _run_single_surface(
        tmp_path,
        f"{statement}export default function Panel() {{ return <strong>ok</strong> }}\n",
        {filename: "export const ready = true\n"},
    )
    assert [item["path"] for item in payload["dependencies"]] == [f"ui/{filename}"]


def test_surface_source_collector_stays_linear_on_repeated_comment_openers(tmp_path) -> None:
    # Many `from /*` inside one block comment used to make the regex rescan the
    # comment from every `from`; the scanner now skips each comment once.
    noise = "/*" + " from /* x" * 50_000 + " */\n"
    payload = _run_single_surface(
        tmp_path,
        f"{noise}import {{ label }} from './label'\n"
        "export default function Panel() { return <strong>{label}</strong> }\n",
        {"label.ts": "export const label = 'ok'\n"},
    )
    assert [item["path"] for item in payload["dependencies"]] == ["ui/label.ts"]


def test_surface_source_skips_unreadable_candidate_files(tmp_path) -> None:
    # A file only mentioned in a comment must not fail the request when it is
    # not valid UTF-8; if the panel really imported it, the frontend reports it.
    plugin_dir = tmp_path / "demo_plugin"
    (plugin_dir / "ui").mkdir(parents=True)
    (plugin_dir / "ui" / "legacy.ts").write_bytes(b"\xff\xfe\x00broken")
    payload = _run_single_surface(
        tmp_path,
        "// old: import './legacy'\n"
        "import { label } from './label'\n"
        "export default function Panel() { return <strong>{label}</strong> }\n",
        {"label.ts": "export const label = 'ok'\n"},
    )
    assert [item["path"] for item in payload["dependencies"]] == ["ui/label.ts"]


def test_surface_source_never_collects_files_outside_the_plugin_root(tmp_path) -> None:
    (tmp_path / "secret.ts").write_text("export const secret = 'outside'\n", encoding="utf-8")
    payload = _run_single_surface(
        tmp_path,
        "import { secret } from '../../secret'\n"
        "export default function Panel() { return <strong>{secret}</strong> }\n",
        {},
    )
    assert payload["dependencies"] == []


def test_surface_source_still_enforces_the_dependency_file_quota(tmp_path) -> None:
    count = ui_query_module._HOSTED_TSX_DEPENDENCIES_MAX_FILES + 1
    imports = "".join(f"import './dep{index}'\n" for index in range(count))
    with pytest.raises(ServerDomainError) as exc_info:
        _run_single_surface(
            tmp_path,
            f"{imports}export default function Panel() {{ return <strong>ok</strong> }}\n",
            {f"dep{index}.ts": f"export const v{index} = {index}\n" for index in range(count)},
        )
    assert exc_info.value.code == "PLUGIN_UI_DEPENDENCIES_TOO_MANY"


def test_surface_source_over_collects_type_only_and_commented_import_targets(tmp_path) -> None:
    # Type-only imports and imports mentioned in comments are still sent when the
    # file exists: an unused extra file is harmless, the frontend links only real
    # runtime imports. The entry itself is never listed as a dependency.
    payload = _run_single_surface(
        tmp_path,
        "import { type Theme } from './types'\n"
        "// previously: import { old } from './legacy'\n"
        "import { self } from './panel'\n"
        "export const self = 1\n"
        "export default function Panel() { const t: Theme = 'x'; return <strong>{t}</strong> }\n",
        {
            "types.ts": "export type Theme = string\n",
            "legacy.ts": "export const old = 1\n",
        },
    )
    assert [item["path"] for item in payload["dependencies"]] == ["ui/types.ts", "ui/legacy.ts"]


def test_surface_source_follows_relative_runtime_reexports_and_skips_type_reexports(tmp_path) -> None:
    payload = _run_single_surface(
        tmp_path,
        "import { greeting, starVal } from './barrel'\n"
        "export default function Panel() { return <strong>{greeting + starVal}</strong> }\n",
        {
            "barrel.ts": (
                "export type { Ghost } from './missing_type_only'\n"
                "export { type GhostTwo } from './missing_inline_type_only'\n"
                "export { greeting } from './greet'\n"
                "export * from './star'\n"
            ),
            "greet.ts": "export const greeting = 'hi'\n",
            "star.ts": "export let starVal = 'star'\n",
        },
    )
    assert [item["path"] for item in payload["dependencies"]] == [
        "ui/greet.ts",
        "ui/star.ts",
        "ui/barrel.ts",
    ]


def test_surface_source_does_not_swallow_imports_after_generics_comparisons_self_closing_jsx_or_keyword_regex(
    tmp_path,
) -> None:
    payload = _run_single_surface(
        tmp_path,
        "type Box<T> = { value: T }\n"
        "const id = <T,>(x: T): T => x\n"
        "const cmp = 1<2 && 4>3\n"
        "function Empty() { return <div /> }\n"
        "function hasBrace(s: string) { return /* note */ /[{]/.test(s) }\n"
        "const propAccess = ({ export: 1, import: 2 }).export\n"
        "let afterExportAccess = propAccess\n"
        "/* leading block comment */ import { after } from './after'\n"
        "export default function Panel() {\n"
        "  const [name] = useState<string>('ok')\n"
        "  void [id, cmp, Empty, hasBrace, afterExportAccess]\n"
        "  return <strong>{name + after}</strong>\n"
        "}\n"
        "export { tail } from './tail'\n",
        {
            "after.ts": "const ok = 1<2 && 3>1\nexport const after = String(ok)\n",
            "tail.tsx": "function Chip() { return <span /> }\nexport const tail = String(Boolean(Chip))\n",
        },
    )
    assert [item["path"] for item in payload["dependencies"]] == [
        "ui/after.ts",
        "ui/tail.tsx",
    ]


@pytest.mark.parametrize(
    ("case_id", "prefix_tsx"),
    [
        ("type_alias_generic_fn", "type Fn = <T>(x: T) => T\n"),
        (
            "multiline_union_type_alias",
            "export type Multi =\n  | (<T>(x: T) => T)\n  | { <U>(y: U): U }\n",
        ),
        ("interface_call_signature", "interface Call { <T>(x: T): T; prop?: <U>(y: U) => U }\n"),
        ("var_type_annotation_generic_fn", "const fn: <T>(x: T) => T = (x) => x\n"),
        ("construct_signature", "type Ctor = new <T>(x: T) => T\n"),
        (
            "param_and_return_type_generic_fn",
            "function higher(cb: <T>(x: T) => T): { <U>(y: U): U } {\n"
            "  type Local = <V>(z: V) => V\n"
            "  const cast = cb as { <W>(w: W): W }\n"
            "  return cast as unknown as Local as any\n"
            "}\n",
        ),
        (
            "class_field_and_arrow_return_jsx",
            "class Holder { fn: <T>(x: T) => T = (x) => x }\n"
            "const ArrowA = (): any => <p>Don't</p>\n"
            "const ArrowB = (): (() => any) => () => <p>Don't (2</p>\n"
            "const Ternary = (ok: boolean) => (ok ? <span /> : <code>(x) => don't</code>)\n"
            "void [Holder, ArrowA, ArrowB, Ternary]\n",
        ),
    ],
)
def test_surface_source_does_not_swallow_imports_after_tsx_type_context_generic_signatures(
    tmp_path,
    case_id: str,
    prefix_tsx: str,
) -> None:
    payload = _run_single_surface(
        tmp_path / case_id,
        f"{prefix_tsx}"
        "import { after } from './after'\n"
        "export default function Panel() { return <strong>{after}</strong> }\n",
        {"after.ts": "export const after = 'ok'\n"},
    )
    assert [item["path"] for item in payload["dependencies"]] == ["ui/after.ts"]


def test_surface_source_ignores_member_calls_and_non_relative_specifiers_without_policing_ts_syntax(
    tmp_path,
) -> None:
    payload = _run_single_surface(
        tmp_path,
        "import { Page } from '@neko/plugin-ui'\n"
        "import { external } from 'some-bare-pkg'\n"
        "export enum LocalMode { Fast = 'fast' }\n"
        "export let mutableCount = 0\n"
        "const fakeImportMember = client.\n"
        "  import\n"
        "'./missing_not_an_import'\n"
        "export default function Panel() {\n"
        "  async function load(c: any) { return c.import('./not_a_dep') }\n"
        "  void [Page, external, LocalMode, mutableCount, fakeImportMember, load]\n"
        "  return <strong>ok</strong>\n"
        "}\n",
        {},
    )
    assert payload["dependencies"] == []


@pytest.mark.parametrize(
    ("sources", "expected_paths"),
    [
        (
            {
                "panel.tsx": "import { value } from './a'\nexport default function Panel() { return value }\n",
                "a.ts": "import Panel from './panel'\nexport const value = String(Panel)\n",
            },
            ["ui/a.ts"],
        ),
        (
            {
                "panel.tsx": "import { value } from './a'\nexport default function Panel() { return value }\n",
                "a.ts": "import { value as next } from './b'\nexport const value = next\n",
                "b.ts": "import { value } from './a'\nexport const value = String(value)\n",
            },
            ["ui/b.ts", "ui/a.ts"],
        ),
    ],
)
def test_surface_source_collects_circular_dependencies_once_without_rejecting(tmp_path, sources, expected_paths) -> None:
    # Cycles are no longer a backend error: the walk stops at files it already
    # collected, and the frontend linker reports the real cycle with the
    # location of the import that closes it.
    plugin_dir = tmp_path / "demo_plugin"
    ui_dir = plugin_dir / "ui"
    ui_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    for filename, source in sources.items():
        (ui_dir / filename).write_text(source, encoding="utf-8")
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["state:read"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    plugins_backup = dict(state.plugins)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "plugin_ui": plugin_ui,
                "entries": [],
            }

        payload = asyncio.run(PluginUiQueryService().get_surface_source("demo", kind="panel", surface_id="main"))
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)

    assert [item["path"] for item in payload["dependencies"]] == expected_paths


def test_call_surface_action_preserves_plugin_entry_error(monkeypatch, tmp_path) -> None:
    caller_thread = threading.get_ident()
    resolver_threads: list[int] = []

    def resolve_timeout(*_args) -> float:
        resolver_threads.append(threading.get_ident())
        return 10.0

    monkeypatch.setattr(ui_query_module, "_resolve_hosted_entry_timeout", resolve_timeout)
    plugin_dir = tmp_path / "demo_plugin"
    plugin_dir.mkdir()
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["action:call"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    class _Host:
        def is_alive(self) -> bool:
            return True

        async def get_ui_context(self, context_id: str) -> dict[str, object]:
            assert context_id == "main"
            return {
                "actions": [
                    {"id": "add_server", "entry_id": "add_server"},
                ],
            }

        async def trigger(self, entry_id: str, args: dict[str, object], timeout: float | None = None) -> object:
            assert entry_id == "add_server"
            assert timeout == 10.0
            raise PluginExecutionError("demo", entry_id, "Failed to save server config: access denied")

    plugins_backup = dict(state.plugins)
    hosts_backup = dict(state.plugin_hosts)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "plugin_ui": plugin_ui,
                "entries": [{"id": "add_server", "name": "Add Server"}],
            }
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()
            state.plugin_hosts["demo"] = _Host()

        with pytest.raises(ServerDomainError) as exc_info:
            asyncio.run(
                PluginUiQueryService().call_surface_action(
                    "demo",
                    action_id="add_server",
                    args={},
                    kind="panel",
                    surface_id="main",
                )
            )
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()
            state.plugin_hosts.update(hosts_backup)

    assert exc_info.value.code == "PLUGIN_UI_ACTION_FAILED"
    assert resolver_threads and resolver_threads[0] != caller_thread
    assert exc_info.value.message == "Failed to save server config: access denied"


def test_call_surface_action_propagates_cancellation_to_plugin_run(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(ui_query_module, "_resolve_hosted_entry_timeout", lambda *_args: 10.0)
    plugin_dir = tmp_path / "demo_plugin"
    plugin_dir.mkdir()
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["action:call"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    class _Host:
        def __init__(self) -> None:
            self.started = asyncio.Event()
            self.trigger_args: dict[str, object] = {}
            self.cancelled_run_ids: list[str] = []

        def is_alive(self) -> bool:
            return True

        async def get_ui_context(self, context_id: str) -> dict[str, object]:
            assert context_id == "main"
            return {"actions": [{"id": "add_server", "entry_id": "add_server"}]}

        async def trigger(
            self,
            entry_id: str,
            args: dict[str, object],
            timeout: float | None = None,
        ) -> object:
            assert entry_id == "add_server"
            assert timeout == 10.0
            self.trigger_args = args
            self.started.set()
            await asyncio.Event().wait()

        async def cancel_run(self, run_id: str) -> None:
            self.cancelled_run_ids.append(run_id)

    host = _Host()
    plugins_backup = dict(state.plugins)
    hosts_backup = dict(state.plugin_hosts)

    async def run() -> None:
        task = asyncio.create_task(
            PluginUiQueryService().call_surface_action(
                "demo",
                action_id="add_server",
                args={"_ctx": {"lanlan_name": "requesting"}},
                kind="panel",
                surface_id="main",
            )
        )
        await host.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "plugin_ui": plugin_ui,
                "entries": [{"id": "add_server", "name": "Add Server"}],
            }
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()
            state.plugin_hosts["demo"] = host
        asyncio.run(run())
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()
            state.plugin_hosts.update(hosts_backup)

    context = host.trigger_args["_ctx"]
    assert isinstance(context, dict)
    assert context["lanlan_name"] == "requesting"
    assert isinstance(context["run_id"], str) and context["run_id"]
    assert host.cancelled_run_ids == [context["run_id"]]


def test_call_surface_action_localizes_plugin_not_running(tmp_path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    plugin_dir.mkdir()
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["action:call"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    plugins_backup = dict(state.plugins)
    hosts_backup = dict(state.plugin_hosts)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "plugin_ui": plugin_ui,
                "entries": [{"id": "add_server", "name": "Add Server"}],
            }
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()

        with pytest.raises(ServerDomainError) as exc_info:
            asyncio.run(
                PluginUiQueryService().call_surface_action(
                    "demo",
                    action_id="add_server",
                    args={},
                    kind="panel",
                    surface_id="main",
                    locale="zh-CN",
                )
            )
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()
            state.plugin_hosts.update(hosts_backup)

    assert exc_info.value.code == "PLUGIN_NOT_RUNNING"
    assert exc_info.value.status_code == 409
    assert exc_info.value.message == _PLUGIN_NOT_RUNNING_MESSAGE_EN
    assert exc_info.value.details.get("message_key") == "plugins.hostedUi.pluginNotRunning"


def test_plugin_not_running_message_exists_in_all_plugin_manager_locales() -> None:
    from pathlib import Path

    locales_dir = (
        Path(__file__).resolve().parents[4]
        / "frontend"
        / "plugin-manager"
        / "src"
        / "i18n"
        / "locales"
    )
    for lang in ("zh-CN", "zh-TW", "en-US", "ja", "ko", "ru", "es", "pt"):
        text = (locales_dir / f"{lang}.ts").read_text(encoding="utf-8")
        assert "pluginNotRunning:" in text, lang


def test_surface_source_excludes_entry_from_dependency_byte_budget(tmp_path, monkeypatch) -> None:
    # The byte budget bounds the returned dependency payload; the entry's own
    # source is returned separately, so a large entry with no relative deps must
    # not trip PLUGIN_UI_DEPENDENCIES_TOO_LARGE.
    monkeypatch.setattr(ui_query_module, "_HOSTED_TSX_DEPENDENCIES_MAX_BYTES", 64)
    plugin_dir = tmp_path / "demo_plugin"
    ui_dir = plugin_dir / "ui"
    ui_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    large_entry = (
        "export default function Panel() {\n"
        f"  const note = '{'x' * 256}'\n"
        "  return <strong>{note.length}</strong>\n"
        "}\n"
    )
    (ui_dir / "panel.tsx").write_text(large_entry, encoding="utf-8")
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": ["state:read"],
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    plugins_backup = dict(state.plugins)
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = {
                "id": "demo",
                "config_path": str(config_path),
                "plugin_ui": plugin_ui,
                "entries": [],
            }

        payload = asyncio.run(PluginUiQueryService().get_surface_source("demo", kind="panel", surface_id="main"))
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)

    assert payload["dependencies"] == []
    assert payload["source"] == large_entry


def _install_demo_plugin(tmp_path, host, *, permissions: list[str]):
    """Register a single-panel demo plugin bound to *host*; returns a restore callback."""
    plugin_dir = tmp_path / "demo_plugin"
    plugin_dir.mkdir(exist_ok=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "ui": {
                    "panel": [{
                        "id": "main",
                        "entry": "ui/panel.tsx",
                        "permissions": permissions,
                    }],
                },
            },
        },
        plugin_id="demo",
    )

    plugins_backup = dict(state.plugins)
    hosts_backup = dict(state.plugin_hosts)
    with state.acquire_plugins_write_lock():
        state.plugins.clear()
        state.plugins["demo"] = {
            "id": "demo",
            "config_path": str(config_path),
            "plugin_ui": plugin_ui,
            "entries": [{"id": "ping", "name": "Ping"}],
        }
    with state.acquire_plugin_hosts_write_lock():
        state.plugin_hosts.clear()
        state.plugin_hosts["demo"] = host

    def _restore() -> None:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()
            state.plugin_hosts.update(hosts_backup)

    return _restore


class _BrokenContextHost:
    """Host whose @ui.context provider failed; actions still come back."""

    def __init__(self) -> None:
        self.triggered: list[str] = []

    def is_alive(self) -> bool:
        return True

    async def get_ui_context(self, context_id: str) -> dict[str, object]:
        return {
            "state": {},
            "state_schema": None,
            "actions": [{"id": "ping", "entry_id": "ping"}],
            "context_error": f"UI context '{context_id}' not found",
        }

    async def trigger(self, entry_id: str, args: dict[str, object], timeout: float | None = None) -> object:
        self.triggered.append(entry_id)
        return {"ok": True}


def test_surface_action_dispatches_even_when_context_provider_failed(tmp_path, monkeypatch) -> None:
    """A failed provider must not turn every panel button into a 500; authorization uses only the actions allowlist."""
    monkeypatch.setattr(ui_query_module, "_resolve_hosted_entry_timeout", lambda *_args: 10.0)
    host = _BrokenContextHost()
    restore = _install_demo_plugin(tmp_path, host, permissions=["action:call"])
    try:
        result = asyncio.run(
            PluginUiQueryService().call_surface_action(
                "demo",
                action_id="ping",
                args={},
                kind="panel",
                surface_id="main",
            )
        )
    finally:
        restore()

    assert host.triggered == ["ping"]
    assert result is not None


def test_surface_context_reports_provider_failure_as_warning(tmp_path) -> None:
    """The provider failure reason must remain in the rendering path even when no exception is raised."""
    restore = _install_demo_plugin(tmp_path, _BrokenContextHost(), permissions=["state:read", "action:call"])
    try:
        context = asyncio.run(
            PluginUiQueryService().get_surface_context("demo", kind="panel", surface_id="main")
        )
    finally:
        restore()

    codes = [warning.get("code") for warning in context.get("warnings") or []]
    assert "ui_context_failed" in codes
    messages = [
        warning.get("message")
        for warning in context.get("warnings") or []
        if warning.get("code") == "ui_context_failed"
    ]
    assert any("not found" in str(message) for message in messages)


def test_call_surface_action_authoritatively_tags_channel_in_ctx(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(ui_query_module, "_resolve_hosted_entry_timeout", lambda *_args: 10.0)
    captured_contexts: list[dict[str, object]] = []

    class _CapturingHost(_BrokenContextHost):
        async def trigger(self, entry_id: str, args: dict[str, object], timeout: float | None = None) -> object:
            captured_contexts.append(dict(args.get("_ctx") or {}))
            return await super().trigger(entry_id, args, timeout=timeout)

    restore = _install_demo_plugin(tmp_path, _CapturingHost(), permissions=["action:call"])
    try:
        asyncio.run(
            PluginUiQueryService().call_surface_action(
                "demo",
                action_id="ping",
                args={"_ctx": {"channel": "run", "lanlan_name": "Alice"}},
                kind="panel",
                surface_id="main",
            )
        )
        asyncio.run(
            PluginUiQueryService().call_surface_action(
                "demo",
                action_id="ping",
                args={},
                _card_context={"card_id": "c1", "channel": "ui"},
            )
        )
    finally:
        restore()

    assert len(captured_contexts) == 2
    assert captured_contexts[0]["channel"] == "ui"
    assert captured_contexts[0]["lanlan_name"] == "Alice"
    assert captured_contexts[1]["channel"] == "chat_card"
    assert captured_contexts[1]["card_id"] == "c1"


def test_list_actions_prefer_service_panel_url_when_enabled(tmp_path) -> None:
    plugin_dir = tmp_path / "svc_plugin"
    plugin_dir.mkdir()
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='svc_plugin'\n", encoding="utf-8")
    plugin_ui = normalize_plugin_ui_manifest(
        {"plugin": {"ui": {"panel": [{"id": "main", "mode": "service", "entry": "/app"}]}}},
        plugin_id="svc_plugin",
    )
    meta_enabled = {
        "id": "svc_plugin",
        "config_path": str(config_path),
        "plugin_ui": plugin_ui,
        "service": {"enabled": True, "websocket": True},
    }
    assert _build_plugin_list_actions_from_meta("svc_plugin", meta_enabled) == [
        {
            "id": "open_ui",
            "kind": "ui",
            "target": "/plugin/svc_plugin/service/app",
            "open_in": "new_tab",
            "requires_running": True,
        },
        {
            "id": "open_panel",
            "kind": "route",
            "target": "/plugins/svc_plugin?tab=panel",
        },
    ]

    meta_disabled = {
        "id": "svc_plugin",
        "config_path": str(config_path),
        "plugin_ui": plugin_ui,
        "service": {"enabled": False, "websocket": False},
    }
    assert _build_plugin_list_actions_from_meta("svc_plugin", meta_disabled) == []


def test_query_service_async_get_surfaces_supports_service_mode_without_entry(tmp_path) -> None:
    plugin_dir = tmp_path / "svc_async"
    plugin_dir.mkdir()
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='svc_async'\n", encoding="utf-8")
    plugin_ui = normalize_plugin_ui_manifest(
        {
            "plugin": {
                "service": {"enabled": True},
                "ui": {
                    "panel": [{"id": "main", "mode": "service"}],
                    "guide": {"mode": "service"},
                },
            }
        },
        plugin_id="svc_async",
    )
    meta = {
        "id": "svc_async",
        "config_path": str(config_path),
        "plugin_ui": plugin_ui,
        "service": {"enabled": True, "websocket": False},
    }
    plugins_backup = dict(state.plugins)
    with state.acquire_plugins_write_lock():
        state.plugins.clear()
        state.plugins["svc_async"] = meta
    try:
        payload = asyncio.run(PluginUiQueryService().get_surfaces("svc_async"))
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)

    panels = [s for s in payload["surfaces"] if s["kind"] == "panel"]
    assert len(panels) == 1
    assert panels[0]["mode"] == "service"
    assert panels[0]["url"] == "/plugin/svc_async/service/"
    assert panels[0]["available"] is True
    assert any(w.get("code") == "service_mode_panel_only" for w in payload["warnings"])


def test_resolve_static_dir_enforces_plugin_dir_containment_and_config_path(tmp_path) -> None:
    plugin_dir = tmp_path / "demo_plugin"
    static_dir = plugin_dir / "static"
    static_dir.mkdir(parents=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    (static_dir / "index.html").write_text("<html>ok</html>", encoding="utf-8")

    outside_dir = tmp_path / "outside_secret"
    outside_dir.mkdir()
    (outside_dir / "index.html").write_text("<html>secret</html>", encoding="utf-8")

    valid_meta = {"id": "demo", "config_path": str(config_path)}

    # Valid contained static directory succeeds.
    resolved = ui_query_module._resolve_static_dir(
        {"enabled": True, "directory": str(static_dir)},
        valid_meta,
    )
    assert resolved == static_dir.resolve()

    # Outside directory and .. traversal are rejected.
    assert (
        ui_query_module._resolve_static_dir(
            {"enabled": True, "directory": str(outside_dir)},
            valid_meta,
        )
        is None
    )
    assert (
        ui_query_module._resolve_static_dir(
            {"enabled": True, "directory": str(plugin_dir / ".." / "outside_secret")},
            valid_meta,
        )
        is None
    )

    # Missing plugin_meta or missing/nonexistent config_path are rejected fail-closed.
    assert ui_query_module._resolve_static_dir({"enabled": True, "directory": str(static_dir)}) is None
    assert (
        ui_query_module._resolve_static_dir(
            {"enabled": True, "directory": str(static_dir)},
            {"id": "demo"},
        )
        is None
    )
    assert (
        ui_query_module._resolve_static_dir(
            {"enabled": True, "directory": str(static_dir)},
            {"id": "demo", "config_path": str(plugin_dir / "deleted_plugin.toml")},
        )
        is None
    )

    # Changed config_path pointing to another plugin root rejects stale static_ui_config.
    moved_dir = tmp_path / "demo_plugin_v2"
    moved_dir.mkdir()
    moved_config = moved_dir / "plugin.toml"
    moved_config.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    assert (
        ui_query_module._resolve_static_dir(
            {"enabled": True, "directory": str(static_dir)},
            {"id": "demo", "config_path": str(moved_config)},
        )
        is None
    )

    # Service methods (get_static_dir / get_ui_info) refuse uncontained static_ui_config.
    plugins_backup = dict(state.plugins)
    with state.acquire_plugins_write_lock():
        state.plugins.clear()
        state.plugins["demo"] = {
            "id": "demo",
            "config_path": str(config_path),
            "static_ui_config": {
                "enabled": True,
                "directory": str(outside_dir),
                "index_file": "index.html",
            },
        }
    try:
        service = PluginUiQueryService()
        assert asyncio.run(service.get_static_dir("demo")) is None
        ui_info = asyncio.run(service.get_ui_info("demo"))
        assert ui_info["has_ui"] is False
        assert ui_info["explicitly_registered"] is False
        assert ui_info["static_dir"] is None
        assert ui_info["static_files"] == []
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)


def test_resolve_static_dir_rejects_symlink_escape(tmp_path, monkeypatch) -> None:
    from pathlib import Path

    plugin_dir = tmp_path / "demo_plugin"
    plugin_dir.mkdir()
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    (outside_dir / "index.html").write_text("<html>escaped</html>", encoding="utf-8")

    # Deterministic check using Path.resolve to simulate symlink escape on all platforms.
    fake_link = plugin_dir / "static"
    fake_link.mkdir()
    real_resolve = Path.resolve

    def _sim_symlink_resolve(self: Path, strict: bool = False) -> Path:
        if self == fake_link:
            return real_resolve(outside_dir, strict=strict)
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _sim_symlink_resolve)
    meta = {"id": "demo", "config_path": str(config_path)}
    assert (
        ui_query_module._resolve_static_dir(
            {"enabled": True, "directory": str(fake_link)},
            meta,
        )
        is None
    )
    assert ui_query_module._infer_static_ui_config_from_meta(meta) is None
    monkeypatch.undo()

    # Real OS symlink check when supported by the host environment.
    real_link = plugin_dir / "linked_static"
    try:
        real_link.symlink_to(outside_dir, target_is_directory=True)
    except (OSError, NotImplementedError):
        return

    assert (
        ui_query_module._resolve_static_dir(
            {"enabled": True, "directory": str(real_link)},
            meta,
        )
        is None
    )

    escaped_index_dir = plugin_dir / "static_with_escaped_index"
    escaped_index_dir.mkdir()
    escaped_index = escaped_index_dir / "index.html"
    try:
        escaped_index.symlink_to(outside_dir / "index.html")
    except (OSError, NotImplementedError):
        return

    assert ui_query_module._has_contained_index_file(escaped_index_dir) is False
    assert ui_query_module._list_static_files_sync(escaped_index_dir) == []
