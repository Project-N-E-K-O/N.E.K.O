"""The plugin list action derivation must build the manifest surface only once.

In the old implementation ``open_ui`` went through ``_static_ui_action_target``
(which built the surfaces once) and the surface routing then went through
``_add_surface_route_actions`` (which built them again), so every list/detail
request parsed each manifest twice and stat-ed each surface entry. This pins the
"once" contract and, along the way, that the derived result is unchanged.
"""

from __future__ import annotations

from typing import Any

from plugin.server.application.plugins import ui_query_service as uqs


def _fake_surfaces(plugin_id: str, plugin_meta: Any, *, locale: str | None = None) -> list[dict[str, object]]:
    _fake_surfaces.calls += 1
    return [
        {
            "id": "main",
            "kind": "panel",
            "mode": "static",
            "ui_path": f"/plugin/{plugin_id}/ui/",
            "url": f"/plugin/{plugin_id}/ui/",
            "available": True,
            "_warnings": [{"code": "sample_warning", "message": "boom"}],
        }
    ]


def test_plugin_list_actions_build_manifest_surfaces_once(monkeypatch):
    _fake_surfaces.calls = 0
    shared: list[dict[str, object]] = []

    def fake(plugin_id, plugin_meta, *, locale=None):
        built = _fake_surfaces(plugin_id, plugin_meta, locale=locale)
        shared.extend(built)
        return built

    monkeypatch.setattr(uqs, "_build_manifest_surfaces", fake)

    actions = uqs._build_plugin_list_actions_from_meta("neko_theme_studio", {})

    assert _fake_surfaces.calls == 1
    ids = [action["id"] for action in actions]
    assert ids == ["open_ui", "open_panel"]
    assert actions[0]["target"] == "/plugin/neko_theme_studio/ui/"
    assert actions[1]["target"] == "/plugins/neko_theme_studio?tab=panel"

    # 复用共享 surface 列表时必须逐条浅拷贝：_build_surfaces_sync 会把
    # 每个 surface 的 _warnings 弹出去汇总，不能把调用方手里那份也改掉。
    assert shared and "_warnings" in shared[0]


def test_plugin_list_actions_without_manifest_ui_stay_empty(monkeypatch):
    _fake_surfaces.calls = 0
    monkeypatch.setattr(uqs, "_build_manifest_surfaces", lambda plugin_id, plugin_meta, *, locale=None: [])

    # 没有 manifest 面、也没有 list_actions 时不该凭空造出 action
    assert uqs._build_plugin_list_actions_from_meta("plain_plugin", {}) == []