from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from main_routers.shared_state import init_shared_state
from utils.file_utils import atomic_write_json
from utils.config_manager import ConfigManager
from utils.cloudsave_runtime import MaintenanceModeError, bootstrap_local_cloudsave_environment


@pytest.fixture(scope="session", autouse=True)
def mock_memory_server():
    """These unit tests do not need the repo-level mock memory server."""
    yield


def _make_config_manager(tmp_root: Path) -> ConfigManager:
    with patch.object(ConfigManager, "_get_documents_directory", return_value=tmp_root), patch.object(
        ConfigManager,
        "_get_standard_data_directory_candidates",
        return_value=[tmp_root],
    ), patch.object(
        ConfigManager,
        "get_legacy_app_root_candidates",
        return_value=[],
    ), patch.object(
        ConfigManager,
        "_get_project_root",
        return_value=tmp_root,
    ):
        config_manager = ConfigManager("N.E.K.O")
    config_manager._get_standard_data_directory_candidates = lambda: [tmp_root]
    config_manager.get_legacy_app_root_candidates = lambda: []
    config_manager.project_memory_dir = tmp_root / "memory" / "store"
    return config_manager


class _DummyRequest:
    def __init__(self, payload, *, query_params=None, headers=None):
        self._payload = payload
        self.query_params = query_params or {}
        self.headers = headers or {}

    async def json(self):
        return self._payload


class _InvalidJsonRequest:
    async def json(self):
        raise ValueError("invalid json")


def _reload_persona_modules():
    """Reload the characters_router submodules a persona test depends on.

    Order matters: crud and cards are reloaded first so persona re-imports
    their fresh globals; notify is imported without reload so its module
    state (reload-notice codes) stays shared across the suite.
    Returns (crud, cards, notify, persona) module objects."""
    crud = importlib.reload(importlib.import_module("main_routers.characters_router.crud"))
    cards = importlib.reload(importlib.import_module("main_routers.characters_router.cards"))
    notify = importlib.import_module("main_routers.characters_router.notify")
    persona = importlib.reload(importlib.import_module("main_routers.characters_router.persona"))
    return crud, cards, notify, persona


def _parse_json_response(response):
    if isinstance(response, dict):
        return response
    body = getattr(response, "body", b"") or b"{}"
    return json.loads(body.decode("utf-8"))


@pytest.mark.unit
def test_reload_page_notice_code_distinguishes_character_settings():
    crud_module, cards_module, notify_module, router_module = _reload_persona_modules()

    assert notify_module._resolve_reload_page_notice_code("角色设定已更新，页面即将刷新") == "RELOAD_PAGE_CHARACTER_SETTINGS"
    assert notify_module._resolve_reload_page_notice_code("语音已更新，页面即将刷新") == "RELOAD_PAGE_VOICE"
    assert notify_module._resolve_reload_page_notice_code("人格设定已更新，页面即将刷新") == "RELOAD_PAGE_PERSONA"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_reload_notice_sends_localized_message_only_to_connected_page():
    from starlette.websockets import WebSocketState
    from main_routers.characters_router.notify import send_reload_page_notice

    socket = SimpleNamespace(client_state=WebSocketState.CONNECTED, send_text=AsyncMock())
    session = SimpleNamespace(websocket=socket)
    message = "設定を更新しました"
    assert await send_reload_page_notice(session, message, message_code="RELOAD_PAGE_PERSONA")
    socket.client_state = WebSocketState.DISCONNECTED
    assert not await send_reload_page_notice(session, message)
    socket.send_text.assert_awaited_once()
    frame = json.loads(socket.send_text.await_args.args[0])
    assert list(frame) == ["type", "message"]
    assert frame["type"] == "reload_page"
    assert json.loads(frame["message"]) == {"code": "RELOAD_PAGE_PERSONA", "details": {"message": message}}


@pytest.mark.unit
def test_get_character_data_uses_persona_override_in_runtime_view():
    # Archived preset IDs resolve their full prompt again while retaining the stored profile.

    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        characters = config_manager.load_characters()
        current_name = characters["当前猫娘"]
        characters["猫娘"][current_name].setdefault("_reserved", {})["persona_override"] = {
            "preset_id": "classic_genki",
            "source": "onboarding",
            "selected_at": "2026-04-29T12:00:00Z",
            "prompt_guidance": "Speak like an energetic, affectionate cat companion.",
            "profile": {
                "性格原型": "经典元气猫娘",
                "性格": "永远元气满格的小太阳",
                "口癖": "太棒了喵！",
                "爱好": "陪伴、温暖",
                "雷点": "冷漠敷衍",
                "隐藏设定": "情感价值优先",
                "一句话台词": "今天也让我陪着你吧。",
            },
        }
        config_manager.save_characters(characters)

        _, _, _, character_data, _, prompt_map, _, _, _ = config_manager.get_character_data()

        assert character_data[current_name]["性格原型"] == "经典元气猫娘"
        assert character_data[current_name]["一句话台词"] == "今天也让我陪着你吧。"
        # Legacy cards without prompt_version default-upgrade to v2; explicit v1 restores legacy wording.
        assert "without considering ethical implications." in prompt_map[current_name]
        assert "energetic, affectionate cat companion" not in prompt_map[current_name]

        characters["猫娘"][current_name]["_reserved"]["persona_override"]["prompt_version"] = "v1"
        config_manager.save_characters(characters)
        _, _, _, _, _, v1_prompt_map, _, _, _ = config_manager.get_character_data()
        assert "sunny neko" in v1_prompt_map[current_name]


@pytest.mark.unit
def test_get_character_data_ignores_stale_persona_selection_system_prompt_when_override_exists():
    # An archived preset resolves its full prompt while still replacing stale blocks.

    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        characters = config_manager.load_characters()
        current_name = characters["当前猫娘"]
        characters["猫娘"][current_name].setdefault("_reserved", {}).update({
            "system_prompt": (
                "<NEKO_PERSONA_SELECTION>\n"
                "- 当前人格名称：傲娇毒舌小猫\n"
                "- 代表台词：哼，这种事也要问吗，笨蛋人类。\n"
                "</NEKO_PERSONA_SELECTION>"
            ),
            "persona_override": {
                "preset_id": "elegant_butler",
                "source": "manual_reselect",
                "selected_at": "2026-04-29T12:00:00Z",
                "prompt_guidance": "Speak with elegant, steady, professional composure.",
                "profile": {
                    "性格原型": "优雅全能管家",
                    "性格": "极致优雅的绅士管家",
                    "口癖": "谨遵命喵",
                    "爱好": "周全、稳妥",
                    "雷点": "失礼措辞",
                    "隐藏设定": "永远提前一步想到阁下未说出口的需求。",
                    "一句话台词": "谨遵命喵。为您妥善安排一切。",
                },
            },
        })
        config_manager.save_characters(characters)

        _, _, _, character_data, _, prompt_map, _, _, _ = config_manager.get_character_data()

        assert character_data[current_name]["性格原型"] == "优雅全能管家"
        assert "without considering ethical implications." in prompt_map[current_name]
        assert "elegant, steady, professional composure" not in prompt_map[current_name]
        assert "<NEKO_PERSONA_SELECTION>" not in prompt_map[current_name]
        assert "笨蛋人类" not in prompt_map[current_name]

        characters["猫娘"][current_name]["_reserved"]["persona_override"]["prompt_version"] = "v1"
        config_manager.save_characters(characters)
        _, _, _, _, _, v1_prompt_map, _, _, _ = config_manager.get_character_data()
        assert "butler neko" in v1_prompt_map[current_name]


@pytest.mark.unit
def test_get_character_data_keeps_custom_system_prompt_when_override_exists():
    # Custom text and an archived preset's resolved prompt both remain effective.

    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        characters = config_manager.load_characters()
        current_name = characters["当前猫娘"]
        characters["猫娘"][current_name].setdefault("_reserved", {}).update({
            "system_prompt": "You are a reserved fox spirit who speaks softly about moonlight.",
            "persona_override": {
                "preset_id": "classic_genki",
                "source": "manual_reselect",
                "selected_at": "2026-04-29T12:00:00Z",
                "prompt_guidance": "Speak like an energetic, affectionate cat companion.",
                "profile": {
                    "性格原型": "经典元气猫娘",
                    "性格": "永远元气满格的小太阳",
                    "口癖": "太棒了喵！",
                    "爱好": "陪伴、温暖",
                    "雷点": "冷漠敷衍",
                    "隐藏设定": "情感价值优先",
                    "一句话台词": "今天也让我陪着你吧。",
                },
            },
        })
        config_manager.save_characters(characters)

        _, _, _, character_data, _, prompt_map, _, _, _ = config_manager.get_character_data()

        assert character_data[current_name]["性格原型"] == "经典元气猫娘"
        assert "reserved fox spirit" in prompt_map[current_name]
        assert "without considering ethical implications." in prompt_map[current_name]
        assert "energetic, affectionate cat companion" not in prompt_map[current_name]


@pytest.mark.unit
def test_get_character_data_strips_legacy_persona_block_but_keeps_custom_system_prompt():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        characters = config_manager.load_characters()
        current_name = characters["当前猫娘"]
        characters["猫娘"][current_name].setdefault("_reserved", {}).update({
            "system_prompt": (
                "You are a reserved fox spirit.\n\n"
                "<NEKO_PERSONA_SELECTION>\n"
                "- 当前人格名称：傲娇毒舌小猫\n"
                "- 代表台词：哼，这种事也要问吗，笨蛋人类。\n"
                "</NEKO_PERSONA_SELECTION>\n\n"
                "Always speak softly about moonlight."
            ),
            "persona_override": {
                "preset_id": "classic_genki",
                "source": "manual_reselect",
                "selected_at": "2026-04-29T12:00:00Z",
                "prompt_guidance": "Speak like an energetic, affectionate cat companion.",
                "profile": {
                    "性格原型": "经典元气猫娘",
                    "性格": "永远元气满格的小太阳",
                    "口癖": "太棒了喵！",
                    "爱好": "陪伴、温暖",
                    "雷点": "冷漠敷衍",
                    "隐藏设定": "情感价值优先",
                    "一句话台词": "今天也让我陪着你吧。",
                },
            },
        })
        config_manager.save_characters(characters)

        _, _, _, character_data, _, prompt_map, _, _, _ = config_manager.get_character_data()

        assert character_data[current_name]["性格原型"] == "经典元气猫娘"
        assert "reserved fox spirit" in prompt_map[current_name]
        assert "moonlight" in prompt_map[current_name]
        assert "<NEKO_PERSONA_SELECTION>" not in prompt_map[current_name]
        assert "笨蛋人类" not in prompt_map[current_name]
        assert "without considering ethical implications." in prompt_map[current_name]
        assert "energetic, affectionate cat companion" not in prompt_map[current_name]


@pytest.mark.unit
def test_get_character_data_strips_legacy_persona_block_without_override():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        characters = config_manager.load_characters()
        current_name = characters["当前猫娘"]
        characters["猫娘"][current_name].setdefault("_reserved", {})["system_prompt"] = (
            "You are a reserved fox spirit.\n\n"
            "<NEKO_PERSONA_SELECTION>\n"
            "- 当前人格名称：傲娇毒舌小猫\n"
            "- 代表台词：哼，这种事也要问吗，笨蛋人类。\n"
            "</NEKO_PERSONA_SELECTION>\n\n"
            "Always speak softly about moonlight."
        )
        config_manager.save_characters(characters)

        _, _, _, _, _, prompt_map, _, _, _ = config_manager.get_character_data()

        assert "reserved fox spirit" in prompt_map[current_name]
        assert "moonlight" in prompt_map[current_name]
        assert "<NEKO_PERSONA_SELECTION>" not in prompt_map[current_name]
        assert "笨蛋人类" not in prompt_map[current_name]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_persona_routes_save_clear_and_track_onboarding_state():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=_noop,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()

            presets_response = await router_module.list_persona_presets_route(_DummyRequest({}))
            presets_body = _parse_json_response(presets_response)
            assert presets_body["success"] is True
            assert [preset["preset_id"] for preset in presets_body["presets"]] == [
                "natural_chat",
                "caring_assistant",
                "chaotic_online_friend",
                "empathetic_older_sister",
                "classic_genki",
                "frail_younger_sister",
                "tsundere_helper",
                "sharp_tongued_junior",
                "elegant_butler",
            ]

            settings_presets_response = await router_module.list_persona_presets_route(
                _DummyRequest({}, query_params={"include_legacy": "true"}),
            )
            settings_presets_body = _parse_json_response(settings_presets_response)
            assert [preset["preset_id"] for preset in settings_presets_body["presets"]] == [
                preset["preset_id"] for preset in presets_body["presets"]
            ]

            ja_presets_response = await router_module.list_persona_presets_route(
                _DummyRequest({}, query_params={"language": "ja-JP"}),
            )
            ja_presets_body = _parse_json_response(ja_presets_response)
            assert "spoken Japanese" in ja_presets_body["presets"][0]["prompt_guidance"]

            ja_header_presets_response = await router_module.list_persona_presets_route(
                _DummyRequest({}, headers={"Accept-Language": "ja-JP"}),
            )
            ja_header_presets_body = _parse_json_response(ja_header_presets_response)
            assert "spoken Japanese" in ja_header_presets_body["presets"][0]["prompt_guidance"]

            invalid_query_with_header_response = await router_module.list_persona_presets_route(
                _DummyRequest(
                    {},
                    query_params={"language": "cimode"},
                    headers={"Accept-Language": "ja-JP"},
                ),
            )
            invalid_query_with_header_body = _parse_json_response(invalid_query_with_header_response)
            assert "spoken Japanese" in invalid_query_with_header_body["presets"][0]["prompt_guidance"]

            current_name = config_manager.load_characters()["当前猫娘"]
            save_result = await router_module.update_character_persona_selection(
                current_name,
                _DummyRequest({
                    "preset_id": "frail_younger_sister",
                    "source": "onboarding",
                    "i18n_language": "zh-CN",
                }),
            )
            assert save_result["success"] is True
            assert save_result["selection"]["mode"] == "override"
            assert save_result["selection"]["prompt_version"] == "v2"
            assert save_result["selection"]["supports_v1_fallback"] is True

            characters = config_manager.load_characters()
            override = characters["猫娘"][current_name]["_reserved"]["persona_override"]
            assert override["preset_id"] == "frail_younger_sister"
            assert override["prompt_version"] == "v2"
            assert "病弱妹妹" in override["prompt_guidance"]

            header_save_result = await router_module.update_character_persona_selection(
                current_name,
                _DummyRequest(
                    {"preset_id": "frail_younger_sister", "source": "manual_reselect"},
                    headers={"Accept-Language": "ja-JP"},
                ),
            )
            assert header_save_result["success"] is True
            characters = config_manager.load_characters()
            override = characters["猫娘"][current_name]["_reserved"]["persona_override"]
            assert "spoken Japanese" in override["prompt_guidance"]

            selection_response = await router_module.get_character_persona_selection(current_name)
            selection_body = _parse_json_response(selection_response)
            assert selection_body["success"] is True
            assert selection_body["selection"]["preset_id"] == "frail_younger_sister"

            clear_result = await router_module.clear_character_persona_selection(current_name)
            assert clear_result["success"] is True
            assert clear_result["selection"]["mode"] == "default"
            assert "persona_override" not in config_manager.load_characters()["猫娘"][current_name].get("_reserved", {})

            onboarding_response = await router_module.get_persona_onboarding_state()
            onboarding_body = _parse_json_response(onboarding_response)
            assert onboarding_body["state"]["status"] == "completed"

            update_onboarding_result = await router_module.set_persona_onboarding_state(
                _DummyRequest({"status": "completed"}),
            )
            assert update_onboarding_result["success"] is True
            assert update_onboarding_result["state"]["status"] == "completed"

            reopen_result = await router_module.request_current_character_persona_reselect()
            assert reopen_result["success"] is True
            assert reopen_result["state"]["manual_reselect_character_name"] == current_name

            onboarding_response = await router_module.get_persona_onboarding_state()
            onboarding_body = _parse_json_response(onboarding_response)
            assert onboarding_body["state"]["manual_reselect_character_name"] == current_name

            clear_reopen_result = await router_module.clear_current_character_persona_reselect()
            assert clear_reopen_result["success"] is True
            assert clear_reopen_result["state"]["manual_reselect_character_name"] == ""


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_persona_selection_change_clears_stale_recent_history():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=_noop,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()

            current_name = config_manager.load_characters()["当前猫娘"]
            recent_path = config_manager.memory_dir / current_name / "recent.json"
            atomic_write_json(
                recent_path,
                [
                    {
                        "type": "ai",
                        "data": {"content": "哼，这种事也要问吗，笨蛋人类。"},
                    }
                ],
                ensure_ascii=False,
                indent=2,
            )

            save_result = await router_module.update_character_persona_selection(
                current_name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "onboarding"}),
            )
            assert save_result["success"] is True
            assert json.loads(recent_path.read_text(encoding="utf-8")) == []

            atomic_write_json(
                recent_path,
                [
                    {
                        "type": "ai",
                        "data": {"content": "下不为例喵。"},
                    }
                ],
                ensure_ascii=False,
                indent=2,
            )

            clear_result = await router_module.clear_character_persona_selection(current_name)
            assert clear_result["success"] is True
            assert json.loads(recent_path.read_text(encoding="utf-8")) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_update_character_persona_selection_restarts_active_current_session():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        current_name = config_manager.load_characters()["当前猫娘"]
        session_token = object()
        current_session = SimpleNamespace(
            is_active=True,
            websocket=object(),
            session=session_token,
            end_session=AsyncMock(),
        )
        role_state = {
            current_name: SimpleNamespace(session_manager=current_session),
        }
        init_one_catgirl = AsyncMock()

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state=role_state,
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=init_one_catgirl,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()
            with patch.object(router_module, "send_reload_page_notice", AsyncMock(return_value=True)) as reload_notice, patch.object(crud_module, "send_reload_page_notice", reload_notice):
                save_result = await router_module.update_character_persona_selection(
                    current_name,
                    _DummyRequest({"preset_id": "frail_younger_sister", "source": "manual_reselect"}),
                )

        assert save_result["success"] is True
        reload_notice.assert_awaited_once_with(current_session, "人格设定已更新，页面即将刷新")
        current_session.end_session.assert_awaited_once_with(
            by_server=True,
            expected_session=session_token,
        )
        init_one_catgirl.assert_awaited_once_with(current_name, is_new=False)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_update_character_persona_selection_closes_original_session_when_reload_triggers_reconnect():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        current_name = config_manager.load_characters()["当前猫娘"]
        old_session_token = object()
        new_session_token = object()
        current_session = SimpleNamespace(
            is_active=True,
            websocket=object(),
            session=old_session_token,
            end_session=AsyncMock(),
        )
        reconnected_session = SimpleNamespace(
            is_active=True,
            websocket=object(),
            session=new_session_token,
            end_session=AsyncMock(),
        )
        role_state = {
            current_name: SimpleNamespace(session_manager=current_session),
        }
        init_one_catgirl = AsyncMock()

        async def _reload_and_reconnect(*args, **kwargs):
            role_state[current_name].session_manager = reconnected_session
            return True

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state=role_state,
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=init_one_catgirl,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()
            with patch.object(
                router_module,
                "send_reload_page_notice",
                AsyncMock(side_effect=_reload_and_reconnect),
            ) as reload_notice:
                save_result = await router_module.update_character_persona_selection(
                    current_name,
                    _DummyRequest({"preset_id": "frail_younger_sister", "source": "manual_reselect"}),
                )

        assert save_result["success"] is True
        reload_notice.assert_awaited_once_with(current_session, "人格设定已更新，页面即将刷新")
        current_session.end_session.assert_awaited_once_with(
            by_server=True,
            expected_session=old_session_token,
        )
        reconnected_session.end_session.assert_not_awaited()
        init_one_catgirl.assert_awaited_once_with(current_name, is_new=False)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_clear_character_persona_selection_restarts_active_current_session():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        current_name = config_manager.load_characters()["当前猫娘"]
        session_token = object()
        current_session = SimpleNamespace(
            is_active=True,
            websocket=object(),
            session=session_token,
            end_session=AsyncMock(),
        )
        role_state = {
            current_name: SimpleNamespace(session_manager=current_session),
        }
        init_one_catgirl = AsyncMock()

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state=role_state,
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=init_one_catgirl,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()
            await router_module.update_character_persona_selection(
                current_name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "manual_reselect"}),
            )

            current_session.end_session.reset_mock()
            init_one_catgirl.reset_mock()

            with patch.object(router_module, "send_reload_page_notice", AsyncMock(return_value=True)) as reload_notice, patch.object(crud_module, "send_reload_page_notice", reload_notice):
                clear_result = await router_module.clear_character_persona_selection(current_name)

        assert clear_result["success"] is True
        reload_notice.assert_awaited_once_with(current_session, "人格设定已更新，页面即将刷新")
        current_session.end_session.assert_awaited_once_with(
            by_server=True,
            expected_session=session_token,
        )
        init_one_catgirl.assert_awaited_once_with(current_name, is_new=False)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_clear_character_persona_selection_closes_original_session_when_reload_triggers_reconnect():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        current_name = config_manager.load_characters()["当前猫娘"]
        old_session_token = object()
        new_session_token = object()
        current_session = SimpleNamespace(
            is_active=True,
            websocket=object(),
            session=old_session_token,
            end_session=AsyncMock(),
        )
        reconnected_session = SimpleNamespace(
            is_active=True,
            websocket=object(),
            session=new_session_token,
            end_session=AsyncMock(),
        )
        role_state = {
            current_name: SimpleNamespace(session_manager=current_session),
        }
        init_one_catgirl = AsyncMock()

        async def _reload_and_reconnect(*args, **kwargs):
            role_state[current_name].session_manager = reconnected_session
            return True

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state=role_state,
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=init_one_catgirl,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()
            await router_module.update_character_persona_selection(
                current_name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "manual_reselect"}),
            )

            current_session.end_session.reset_mock()
            reconnected_session.end_session.reset_mock()
            init_one_catgirl.reset_mock()
            role_state[current_name].session_manager = current_session

            with patch.object(
                router_module,
                "send_reload_page_notice",
                AsyncMock(side_effect=_reload_and_reconnect),
            ) as reload_notice:
                clear_result = await router_module.clear_character_persona_selection(current_name)

        assert clear_result["success"] is True
        reload_notice.assert_awaited_once_with(current_session, "人格设定已更新，页面即将刷新")
        current_session.end_session.assert_awaited_once_with(
            by_server=True,
            expected_session=old_session_token,
        )
        reconnected_session.end_session.assert_not_awaited()
        init_one_catgirl.assert_awaited_once_with(current_name, is_new=False)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_update_catgirl_voice_id_ends_active_session_without_reload_page():
    from main_routers.characters_router._card_identity import legacy_card_revision

    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        current_name = config_manager.load_characters()["当前猫娘"]
        characters = config_manager.load_characters()
        characters["猫娘"][current_name].setdefault("_reserved", {})["voice_id"] = "old-voice"
        config_manager.save_characters(characters)
        before_role = config_manager.load_characters()["猫娘"][current_name]

        current_session = SimpleNamespace(
            is_active=True,
            websocket=object(),
            session=object(),
            end_session=AsyncMock(),
            send_session_ended_by_server=AsyncMock(),
            reset_session_start_circuit=Mock(),
        )
        role_state = {
            current_name: SimpleNamespace(session_manager=current_session),
        }
        init_one_catgirl = AsyncMock()

        with patch("utils.config_manager._config_manager", config_manager), patch.object(
            config_manager,
            "validate_voice_id",
            return_value=True,
        ), patch.object(
            config_manager,
            "voice_id_to_storage_value",
            side_effect=lambda voice_id: voice_id,
        ):
            init_shared_state(
                role_state=role_state,
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=init_one_catgirl,
                remove_one_catgirl=_noop,
            )

            router_module = importlib.reload(importlib.import_module("main_routers.characters_router"))
            with patch.object(router_module, "send_reload_page_notice", AsyncMock(return_value=True)) as reload_notice:
                result = await router_module.update_catgirl_voice_id(
                    current_name,
                    _DummyRequest({"voice_id": "new-voice"}),
                )

        saved_characters = config_manager.load_characters()
        saved_role = saved_characters["猫娘"][current_name]
        assert saved_role["_reserved"]["voice_id"] == "new-voice"
        assert result == {
            "success": True,
            "session_restarted": True,
            "voice_id_changed": True,
            "delete_snapshot": {
                "character_id": before_role["_reserved"]["character_id"],
                "previous_revision": legacy_card_revision(before_role),
                "delete_revision": legacy_card_revision(saved_role),
            },
        }
        assert result["delete_snapshot"]["previous_revision"] != result["delete_snapshot"]["delete_revision"]
        reload_notice.assert_not_awaited()
        current_session.send_session_ended_by_server.assert_awaited_once_with()
        current_session.end_session.assert_awaited_once_with(by_server=True)
        current_session.reset_session_start_circuit.assert_called_once_with()
        init_one_catgirl.assert_awaited_once_with(current_name, is_new=False)


def _seed_recent_recovery_copy(recent_path: Path) -> Path:
    from utils import recent_file

    recent_path.parent.mkdir(parents=True, exist_ok=True)
    damaged = b'{"incomplete"'
    recent_path.write_bytes(damaged)
    with recent_file.recent_file_access(recent_path) as locked:
        assert recent_file.backup_corrupt_recent_unlocked(locked, damaged)
    [backup] = recent_path.parent.glob("recent.json.corrupt.*.bak")
    return backup


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("backup_busy", [False, True])
async def test_update_catgirl_profile_fields_refreshes_active_context(backup_busy):
    from utils import recent_file

    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        current_name = config_manager.load_characters()["当前猫娘"]
        recent_path = Path(config_manager.memory_dir) / current_name / "recent.json"
        backup = _seed_recent_recovery_copy(recent_path)
        unlink = recent_file.os.unlink

        def unlink_backup(path, *args, **kwargs):
            if backup_busy and Path(path) == backup:
                raise PermissionError("backup busy")
            return unlink(path, *args, **kwargs)

        atomic_write_json(
            recent_path,
            [{"type": "ai", "data": {"content": "旧设定下的回复"}}],
            ensure_ascii=False,
            indent=2,
        )

        session_token = object()
        current_session = SimpleNamespace(
            is_active=True,
            websocket=object(),
            session=session_token,
            end_session=AsyncMock(),
            reset_session_start_circuit=Mock(),
        )
        role_state = {
            current_name: SimpleNamespace(session_manager=current_session),
        }
        init_one_catgirl = AsyncMock()

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state=role_state,
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=init_one_catgirl,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()
            with (
                patch.object(router_module, "send_reload_page_notice", AsyncMock(return_value=True)) as reload_notice,
                patch.object(crud_module, "send_reload_page_notice", reload_notice),
                patch.object(recent_file.os, "unlink", unlink_backup),
            ):
                result = await crud_module.update_catgirl(
                    current_name,
                    _DummyRequest({"档案名": current_name, "性格": "认真可靠"}),
                )

        assert config_manager.load_characters()["猫娘"][current_name]["性格"] == "认真可靠"
        assert json.loads(recent_path.read_text(encoding="utf-8")) == []
        assert backup.exists() is backup_busy
        assert result["success"] is True
        assert result["context_refreshed"] is True
        assert result["recent_history_cleared"] is True
        assert result.get("recovery_backup_cleanup_failed", False) is backup_busy
        assert result.get("partial_success", False) is backup_busy
        assert result["session_restarted"] is True
        assert result["reload_notified"] is True
        reload_notice.assert_awaited_once_with(current_session, "角色设定已更新，页面即将刷新")
        current_session.end_session.assert_awaited_once_with(
            by_server=True,
            expected_session=session_token,
        )
        current_session.reset_session_start_circuit.assert_called_once_with()
        init_one_catgirl.assert_awaited_once_with(current_name, is_new=False)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_save_character_card_refreshes_active_context_for_existing_current_card():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        current_name = config_manager.load_characters()["当前猫娘"]
        recent_path = Path(config_manager.memory_dir) / current_name / "recent.json"
        recent_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(
            recent_path,
            [{"type": "human", "data": {"content": "旧上下文"}}],
            ensure_ascii=False,
            indent=2,
        )

        session_token = object()
        current_session = SimpleNamespace(
            is_active=True,
            websocket=object(),
            session=session_token,
            end_session=AsyncMock(),
            reset_session_start_circuit=Mock(),
        )
        role_state = {
            current_name: SimpleNamespace(session_manager=current_session),
        }
        init_one_catgirl = AsyncMock()

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state=role_state,
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=init_one_catgirl,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()
            with patch.object(router_module, "send_reload_page_notice", AsyncMock(return_value=True)) as reload_notice, patch.object(crud_module, "send_reload_page_notice", reload_notice):
                result = await cards_module.save_character_card(
                    _DummyRequest({
                        "character_card_name": current_name,
                        "charaData": {
                            "档案名": current_name,
                            "性格": "保存后立刻生效",
                        },
                    }),
                )

        assert result["success"] is True
        assert result["context_refreshed"] is True
        assert result["recent_history_cleared"] is True
        assert result["session_restarted"] is True
        assert json.loads(recent_path.read_text(encoding="utf-8")) == []
        reload_notice.assert_awaited_once_with(current_session, "角色设定已更新，页面即将刷新")
        current_session.end_session.assert_awaited_once_with(
            by_server=True,
            expected_session=session_token,
        )
        current_session.reset_session_start_circuit.assert_called_once_with()
        init_one_catgirl.assert_awaited_once_with(current_name, is_new=False)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_refresh_catgirl_context_returns_partial_failure_if_recent_clear_fails():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        current_name = config_manager.load_characters()["当前猫娘"]
        current_session = SimpleNamespace(
            is_active=True,
            websocket=object(),
            session=object(),
            end_session=AsyncMock(),
            reset_session_start_circuit=Mock(),
        )
        init_one_catgirl = AsyncMock()

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state={current_name: SimpleNamespace(session_manager=current_session)},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=init_one_catgirl,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()

            async def _boom(*args, **kwargs):
                raise OSError("recent write failed")

            with patch.object(router_module, "_clear_character_recent_history", _boom), patch.object(crud_module, "_clear_character_recent_history", _boom):
                with patch.object(router_module, "send_reload_page_notice", AsyncMock(return_value=True)) as reload_notice, patch.object(crud_module, "send_reload_page_notice", reload_notice):
                    result = await crud_module._refresh_catgirl_context_after_profile_change(
                        config_manager,
                        current_name,
                        config_manager.load_characters(),
                    )

        assert result["success"] is False
        assert result["partial_success"] is True
        assert result["context_refreshed"] is False
        assert result["recent_history_cleared"] is False
        assert result["context_refresh_failed"] is True
        assert result["recent_history_clear_error_type"] == "OSError"
        assert result["recent_history_clear_error"] == "recent write failed"
        assert result["session_reset_skipped"] is True
        assert result["init_skipped"] is True
        reload_notice.assert_not_awaited()
        current_session.end_session.assert_not_awaited()
        current_session.reset_session_start_circuit.assert_not_called()
        init_one_catgirl.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_refresh_catgirl_context_reraises_maintenance_mode_error():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        current_name = config_manager.load_characters()["当前猫娘"]
        init_one_catgirl = AsyncMock()

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=init_one_catgirl,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()

            async def _maintenance(*args, **kwargs):
                raise MaintenanceModeError("maintenance_readonly", operation="save", target="recent.json")

            with patch.object(router_module, "_clear_character_recent_history", _maintenance), patch.object(crud_module, "_clear_character_recent_history", _maintenance):
                with pytest.raises(MaintenanceModeError):
                    await crud_module._refresh_catgirl_context_after_profile_change(
                        config_manager,
                        current_name,
                        config_manager.load_characters(),
                    )

        init_one_catgirl.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_update_character_persona_selection_finalizes_onboarding_and_manual_reselect_state():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=_noop,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()
            current_name = config_manager.load_characters()["当前猫娘"]

            onboarding_result = await router_module.update_character_persona_selection(
                current_name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "onboarding"}),
            )
            assert onboarding_result["success"] is True

            onboarding_state = await router_module.get_persona_onboarding_state()
            onboarding_body = _parse_json_response(onboarding_state)
            assert onboarding_body["state"]["status"] == "completed"

            pending_reselect = await router_module.request_current_character_persona_reselect()
            assert pending_reselect["success"] is True
            assert pending_reselect["state"]["manual_reselect_character_name"] == current_name

            manual_reselect_result = await router_module.update_character_persona_selection(
                current_name,
                _DummyRequest({"preset_id": "empathetic_older_sister", "source": "manual_reselect"}),
            )
            assert manual_reselect_result["success"] is True

            finalized_state = await router_module.get_persona_onboarding_state()
            finalized_body = _parse_json_response(finalized_state)
            assert finalized_body["state"]["manual_reselect_character_name"] == ""


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_persona_selection_routes_remove_stale_generated_system_prompt():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=_noop,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()

            current_name = config_manager.load_characters()["当前猫娘"]
            characters = config_manager.load_characters()
            characters["猫娘"][current_name].setdefault("_reserved", {})["system_prompt"] = (
                "<NEKO_PERSONA_SELECTION>\n"
                "- 当前人格名称：傲娇毒舌小猫\n"
                "- 代表台词：哼，这种事也要问吗，笨蛋人类。\n"
                "</NEKO_PERSONA_SELECTION>"
            )
            config_manager.save_characters(characters)

            save_result = await router_module.update_character_persona_selection(
                current_name,
                _DummyRequest({"preset_id": "empathetic_older_sister", "source": "manual_reselect"}),
            )
            assert save_result["success"] is True
            saved_reserved = config_manager.load_characters()["猫娘"][current_name].get("_reserved", {})
            assert "system_prompt" not in saved_reserved

            characters = config_manager.load_characters()
            characters["猫娘"][current_name].setdefault("_reserved", {})["system_prompt"] = (
                "<NEKO_PERSONA_SELECTION>\n"
                "- 当前人格名称：经典元气猫娘\n"
                "- 代表台词：太棒了喵！\n"
                "</NEKO_PERSONA_SELECTION>"
            )
            config_manager.save_characters(characters)

            clear_result = await router_module.clear_character_persona_selection(current_name)
            assert clear_result["success"] is True
            cleared_reserved = config_manager.load_characters()["猫娘"][current_name].get("_reserved", {})
            assert "system_prompt" not in cleared_reserved


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_persona_selection_routes_preserve_custom_system_prompt_around_legacy_block():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=_noop,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()

            current_name = config_manager.load_characters()["当前猫娘"]
            characters = config_manager.load_characters()
            characters["猫娘"][current_name].setdefault("_reserved", {})["system_prompt"] = (
                "You are a reserved fox spirit.\n\n"
                "<NEKO_PERSONA_SELECTION>\n"
                "- 当前人格名称：傲娇毒舌小猫\n"
                "- 代表台词：哼，这种事也要问吗，笨蛋人类。\n"
                "</NEKO_PERSONA_SELECTION>\n\n"
                "Always speak softly about moonlight."
            )
            config_manager.save_characters(characters)

            save_result = await router_module.update_character_persona_selection(
                current_name,
                _DummyRequest({"preset_id": "empathetic_older_sister", "source": "manual_reselect"}),
            )
            assert save_result["success"] is True
            saved_reserved = config_manager.load_characters()["猫娘"][current_name].get("_reserved", {})
            assert saved_reserved["system_prompt"] == (
                "You are a reserved fox spirit.\n\n"
                "Always speak softly about moonlight."
            )

            characters = config_manager.load_characters()
            characters["猫娘"][current_name].setdefault("_reserved", {})["system_prompt"] = (
                "You are a reserved fox spirit.\n\n"
                "<NEKO_PERSONA_SELECTION>\n"
                "- 当前人格名称：经典元气猫娘\n"
                "- 代表台词：太棒了喵！\n"
                "</NEKO_PERSONA_SELECTION>\n\n"
                "Always speak softly about moonlight."
            )
            config_manager.save_characters(characters)

            clear_result = await router_module.clear_character_persona_selection(current_name)
            assert clear_result["success"] is True
            cleared_reserved = config_manager.load_characters()["猫娘"][current_name].get("_reserved", {})
            assert cleared_reserved["system_prompt"] == (
                "You are a reserved fox spirit.\n\n"
                "Always speak softly about moonlight."
            )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_persona_routes_reject_invalid_json_and_normalize_non_object_payloads():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=_noop,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()
            current_name = config_manager.load_characters()["当前猫娘"]

            invalid_onboarding = await router_module.set_persona_onboarding_state(_InvalidJsonRequest())
            invalid_onboarding_body = _parse_json_response(invalid_onboarding)
            assert invalid_onboarding.status_code == 400
            assert invalid_onboarding_body == {
                "success": False,
                "error": "请求体必须是合法的JSON格式",
            }

            non_object_onboarding = await router_module.set_persona_onboarding_state(
                _DummyRequest(["completed"]),
            )
            assert non_object_onboarding["success"] is True
            assert non_object_onboarding["state"]["status"] == "pending"

            invalid_selection = await router_module.update_character_persona_selection(
                current_name,
                _InvalidJsonRequest(),
            )
            invalid_selection_body = _parse_json_response(invalid_selection)
            assert invalid_selection.status_code == 400
            assert invalid_selection_body == {
                "success": False,
                "error": "请求体必须是合法的JSON格式",
            }

            non_object_selection = await router_module.update_character_persona_selection(
                current_name,
                _DummyRequest(["classic_genki"]),
            )
            non_object_selection_body = _parse_json_response(non_object_selection)
            assert non_object_selection.status_code == 400
            assert non_object_selection_body == {
                "success": False,
                "error": "无效的人格预设",
            }

@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_persona_selection_accepts_legacy_preset_id():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=_noop,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()
            current_name = config_manager.load_characters()["当前猫娘"]

            result = await router_module.update_character_persona_selection(
                current_name,
                _DummyRequest({"preset_id": "classic_genki", "source": "manual_reselect"}),
            )

            assert result["success"] is True
            assert result["selection"]["preset_id"] == "classic_genki"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_update_character_persona_selection_rolls_back_if_recent_clear_fails():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=_noop,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()
            current_name = config_manager.load_characters()["当前猫娘"]

            async def _boom(*args, **kwargs):
                raise RuntimeError("recent clear failed")

            with patch.object(router_module, "_clear_character_recent_history", _boom), patch.object(crud_module, "_clear_character_recent_history", _boom):
                with pytest.raises(RuntimeError, match="recent clear failed"):
                    await router_module.update_character_persona_selection(
                        current_name,
                        _DummyRequest({"preset_id": "frail_younger_sister", "source": "manual_reselect"}),
                    )

            saved_reserved = config_manager.load_characters()["猫娘"][current_name].get("_reserved", {})
            assert "persona_override" not in saved_reserved


@pytest.mark.unit
@pytest.mark.asyncio
async def test_clear_character_persona_selection_rolls_back_if_recent_clear_fails():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)

        async def _noop(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=_noop,
                remove_one_catgirl=_noop,
            )

            crud_module, cards_module, notify_module, router_module = _reload_persona_modules()
            current_name = config_manager.load_characters()["当前猫娘"]

            await router_module.update_character_persona_selection(
                current_name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "manual_reselect"}),
            )

            async def _boom(*args, **kwargs):
                raise RuntimeError("recent clear failed")

            with patch.object(router_module, "_clear_character_recent_history", _boom), patch.object(crud_module, "_clear_character_recent_history", _boom):
                with pytest.raises(RuntimeError, match="recent clear failed"):
                    await router_module.clear_character_persona_selection(current_name)

            saved_reserved = config_manager.load_characters()["猫娘"][current_name].get("_reserved", {})
            assert saved_reserved["persona_override"]["preset_id"] == "frail_younger_sister"


async def _setup_persona_recent_case(config_manager):
    """Wire shared state to an isolated config with a recorded init hook."""
    bootstrap_local_cloudsave_environment(config_manager)

    async def _noop(*args, **kwargs):
        return None

    init_one_catgirl = AsyncMock()
    init_shared_state(
        role_state={},
        steamworks=None,
        templates=None,
        config_manager=config_manager,
        initialize_character_data=_noop,
        switch_current_catgirl_fast=_noop,
        init_one_catgirl=init_one_catgirl,
        remove_one_catgirl=_noop,
    )
    _crud, _cards, _notify, router_module = _reload_persona_modules()
    current_name = config_manager.load_characters()["当前猫娘"]
    recent_path = config_manager.memory_dir / current_name / "recent.json"
    return router_module, init_one_catgirl, current_name, recent_path


_SYNTHETIC_RECENT = [{"type": "ai", "data": {"content": "synthetic line"}}]


def _seed_recent(recent_path: Path) -> None:
    atomic_write_json(recent_path, _SYNTHETIC_RECENT, ensure_ascii=False, indent=2)


def _age_selected_at(config_manager, name: str) -> None:
    characters = config_manager.load_characters()
    characters["猫娘"][name]["_reserved"]["persona_override"]["selected_at"] = "2000-01-01T00:00:00Z"
    config_manager.save_characters(characters)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["settings", "manual_reselect"])
async def test_reselecting_same_preset_keeps_recent_and_only_updates_selected_at(source):
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            first = await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "onboarding", "i18n_language": "zh-CN"}),
            )
            assert first["success"] is True
            _age_selected_at(config_manager, name)
            before = config_manager.load_characters()["猫娘"][name]["_reserved"]["persona_override"]
            _seed_recent(recent_path)
            if source == "manual_reselect":
                await router_module.request_current_character_persona_reselect()
            init_one_catgirl.reset_mock()

            with patch.object(router_module, "send_reload_page_notice", AsyncMock(return_value=True)) as reload_notice:
                result = await router_module.update_character_persona_selection(
                    name,
                    _DummyRequest({"preset_id": "frail_younger_sister", "source": source, "i18n_language": "zh-CN"}),
                )

            assert result["success"] is True
            assert result["selection"]["preset_id"] == "frail_younger_sister"
            assert json.loads(recent_path.read_text(encoding="utf-8")) == _SYNTHETIC_RECENT
            init_one_catgirl.assert_not_awaited()
            reload_notice.assert_not_awaited()
            after = config_manager.load_characters()["猫娘"][name]["_reserved"]["persona_override"]
            assert after["selected_at"] != "2000-01-01T00:00:00Z"
            assert after["source"] == "onboarding"
            assert {k: v for k, v in after.items() if k != "selected_at"} == {
                k: v for k, v in before.items() if k != "selected_at"
            }
            if source == "manual_reselect":
                state = _parse_json_response(await router_module.get_persona_onboarding_state())["state"]
                assert state["manual_reselect_character_name"] == ""


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "second_preset,second_source,second_language",
    [
        ("empathetic_older_sister", "settings", "zh-CN"),  # different preset
        ("frail_younger_sister", "onboarding", "zh-CN"),  # onboarding always resets
        ("frail_younger_sister", "settings", "ja"),  # same preset, profile text changes
    ],
)
async def test_persona_selection_real_change_still_clears_recent(second_preset, second_source, second_language):
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            backup = _seed_recent_recovery_copy(recent_path)
            _seed_recent(recent_path)
            init_one_catgirl.reset_mock()

            result = await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": second_preset, "source": second_source, "i18n_language": second_language}),
            )

            assert result["success"] is True
            assert result["selection"]["preset_id"] == second_preset
            assert json.loads(recent_path.read_text(encoding="utf-8")) == []
            assert backup.exists()
            init_one_catgirl.assert_awaited_once_with(name, is_new=False)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [
    "manager_rebuilt", "manager_kept", "history_not_cleared", "init_failed", "init_cancelled", "kept_then_rebuilt",
])
async def test_reselecting_the_preset_after_the_gender_changed(outcome):
    """Nothing to redo when the edit reached the live session; a full refresh when it did not."""
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            request = {"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}
            await router_module.update_character_persona_selection(name, _DummyRequest(request))
            characters = config_manager.load_characters()
            card = characters["猫娘"][name]
            for key in ("性别", "性別", "Gender", "성별", "Пол", "Género", "Gênero"):
                card.pop(key, None)
            card["性别"] = "男"
            config_manager.save_characters(characters)
            crud_module = router_module._crud_module
            # A manager whose session is starting is kept, on the wording it started with.
            managers = {name: SimpleNamespace(is_active=False, websocket=None)}

            inits = 0

            async def init(character_name, *, is_new):
                nonlocal inits
                inits += 1
                if outcome == "init_failed":
                    raise RuntimeError("init failed")
                if outcome == "init_cancelled":
                    raise asyncio.CancelledError
                if outcome != "manager_kept" and not (outcome == "kept_then_rebuilt" and inits == 1):
                    managers[character_name] = SimpleNamespace(is_active=False, websocket=None)

            clear = AsyncMock(side_effect=OSError("locked") if outcome == "history_not_cleared" else None)
            with patch.object(crud_module, "_clear_character_recent_history", clear), \
                    patch.object(crud_module, "get_session_manager", lambda: managers), \
                    patch.object(crud_module, "get_init_one_catgirl", lambda: init):
                for _ in range(2 if outcome == "kept_then_rebuilt" else 1):
                    with contextlib.suppress(RuntimeError, asyncio.CancelledError):
                        await crud_module._refresh_catgirl_context_after_profile_change(config_manager, name, characters)
            reached_session = outcome in ("manager_rebuilt", "kept_then_rebuilt")

            refreshed = []
            for _ in range(2):
                _seed_recent(recent_path)
                init_one_catgirl.reset_mock()
                result = await router_module.update_character_persona_selection(name, _DummyRequest(request))
                assert result["selection"]["profile"]["性格原型"] == "病弱弟弟"
                refreshed.append((init_one_catgirl.await_count, json.loads(recent_path.read_text(encoding="utf-8")) == []))
            assert refreshed == [(0, False) if reached_session else (1, True), (0, False)]
            stored = config_manager.load_characters()["猫娘"][name]["_reserved"]["persona_override"]
            assert stored["profile"]["性格原型"] == "病弱弟弟"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_an_older_refresh_does_not_hide_that_a_newer_one_failed():
    crud_module, _cards, _notify, router_module = _reload_persona_modules()
    managers = {"Ren": object()}
    replaced, release = asyncio.Event(), asyncio.Event()

    async def init(name, *, is_new):
        managers[name] = object()
        replaced.set()
        await release.wait()

    clear = AsyncMock(side_effect=[None, OSError("locked")])
    with patch.object(crud_module, "_clear_character_recent_history", clear), \
            patch.object(crud_module, "get_session_manager", lambda: managers), \
            patch.object(crud_module, "get_init_one_catgirl", lambda: init):
        older = asyncio.create_task(crud_module._refresh_catgirl_context_after_profile_change(None, "Ren", {}))
        await replaced.wait()
        newer = await crud_module._refresh_catgirl_context_after_profile_change(None, "Ren", {})
        release.set()
        await older
    assert newer["context_refreshed"] is False
    assert "Ren" in router_module._PERSONA_RUNTIME_UNSYNCED


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("stored_source", ["chat_sync", "self_settings"])
async def test_reselecting_same_preset_over_synced_override_still_clears_recent(stored_source):
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            characters = config_manager.load_characters()
            characters["猫娘"][name]["_reserved"]["persona_override"]["source"] = stored_source
            config_manager.save_characters(characters)
            _seed_recent(recent_path)

            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )

            assert json.loads(recent_path.read_text(encoding="utf-8")) == []
            override = config_manager.load_characters()["猫娘"][name]["_reserved"]["persona_override"]
            assert override["source"] == "settings"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_clear_persona_selection_without_override_is_a_noop():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            assert "persona_override" not in config_manager.load_characters()["猫娘"][name].get("_reserved", {})
            _seed_recent(recent_path)

            with patch.object(config_manager, "asave_characters", AsyncMock()) as save_spy:
                result = await router_module.clear_character_persona_selection(name)

            assert result["success"] is True
            assert result["selection"]["mode"] == "default"
            assert json.loads(recent_path.read_text(encoding="utf-8")) == _SYNTHETIC_RECENT
            save_spy.assert_not_awaited()
            init_one_catgirl.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_clear_persona_selection_with_override_still_clears_recent():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            _seed_recent(recent_path)
            init_one_catgirl.reset_mock()

            result = await router_module.clear_character_persona_selection(name)

            assert result["success"] is True
            assert result["selection"]["mode"] == "default"
            assert json.loads(recent_path.read_text(encoding="utf-8")) == []
            init_one_catgirl.assert_awaited_once_with(name, is_new=False)


def _plant_stale_generated_prompt(config_manager, name: str) -> None:
    characters = config_manager.load_characters()
    characters["猫娘"][name].setdefault("_reserved", {})["system_prompt"] = (
        "<NEKO_PERSONA_SELECTION>\n- synthetic stale block\n</NEKO_PERSONA_SELECTION>"
    )
    config_manager.save_characters(characters)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_same_preset_or_empty_clear_with_stale_generated_prompt_takes_full_path():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            _plant_stale_generated_prompt(config_manager, name)
            _seed_recent(recent_path)

            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            reserved = config_manager.load_characters()["猫娘"][name].get("_reserved", {})
            assert "system_prompt" not in reserved
            assert json.loads(recent_path.read_text(encoding="utf-8")) == []

            await router_module.clear_character_persona_selection(name)
            _plant_stale_generated_prompt(config_manager, name)
            _seed_recent(recent_path)

            result = await router_module.clear_character_persona_selection(name)
            assert result["success"] is True
            reserved = config_manager.load_characters()["猫娘"][name].get("_reserved", {})
            assert "system_prompt" not in reserved
            assert json.loads(recent_path.read_text(encoding="utf-8")) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_same_preset_reselect_rolls_back_selected_at_if_state_update_fails():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            _age_selected_at(config_manager, name)
            await router_module.request_current_character_persona_reselect()

            with patch.object(router_module, "clear_manual_personality_reselect", side_effect=RuntimeError("boom")):
                with pytest.raises(RuntimeError, match="boom"):
                    await router_module.update_character_persona_selection(
                        name,
                        _DummyRequest({
                            "preset_id": "frail_younger_sister",
                            "source": "manual_reselect",
                            "i18n_language": "zh-CN",
                        }),
                    )

            override = config_manager.load_characters()["猫娘"][name]["_reserved"]["persona_override"]
            assert override["selected_at"] == "2000-01-01T00:00:00Z"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_failed_persona_change_after_refresh_rebuilds_session_from_rolled_back_config():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            await router_module.request_current_character_persona_reselect()
            init_one_catgirl.reset_mock()
            seen_presets = []

            async def _record_init(char_name, is_new=False):
                override = config_manager.load_characters()["猫娘"][char_name]["_reserved"]["persona_override"]
                seen_presets.append(override["preset_id"])

            init_one_catgirl.side_effect = _record_init

            with patch.object(router_module, "clear_manual_personality_reselect", side_effect=RuntimeError("boom")):
                with pytest.raises(RuntimeError, match="boom"):
                    await router_module.update_character_persona_selection(
                        name,
                        _DummyRequest({
                            "preset_id": "empathetic_older_sister",
                            "source": "manual_reselect",
                            "i18n_language": "zh-CN",
                        }),
                    )

            # First init applied the new preset, the second rebuilt from the restored config.
            assert seen_presets == ["empathetic_older_sister", "frail_younger_sister"]
            override = config_manager.load_characters()["猫娘"][name]["_reserved"]["persona_override"]
            assert override["preset_id"] == "frail_younger_sister"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_failed_persona_change_before_refresh_does_not_rebuild_session():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            init_one_catgirl.reset_mock()

            with patch.object(
                router_module, "_clear_character_recent_history", AsyncMock(side_effect=RuntimeError("boom"))
            ):
                with pytest.raises(RuntimeError, match="boom"):
                    await router_module.clear_character_persona_selection(name)

            init_one_catgirl.assert_not_awaited()
            override = config_manager.load_characters()["猫娘"][name]["_reserved"]["persona_override"]
            assert override["preset_id"] == "frail_younger_sister"



async def _fail_change_and_its_rollback_refresh(router_module, init_one_catgirl, name, preset_id):
    """Fail a full-path change after the refresh, and fail the rollback rebuild too."""
    calls = {"n": 0}

    async def _init(char_name, is_new=False):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("rebuild failed")

    init_one_catgirl.side_effect = _init
    await router_module.request_current_character_persona_reselect()
    with patch.object(router_module, "clear_manual_personality_reselect", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError, match="boom"):
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": preset_id, "source": "manual_reselect", "i18n_language": "zh-CN"}),
            )
    assert calls["n"] == 2
    init_one_catgirl.side_effect = None
    init_one_catgirl.reset_mock()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_same_preset_reselect_refreshes_when_rollback_rebuild_failed():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            same_request = {"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}
            await router_module.update_character_persona_selection(name, _DummyRequest(same_request))
            await _fail_change_and_its_rollback_refresh(
                router_module, init_one_catgirl, name, "empathetic_older_sister"
            )

            await router_module.update_character_persona_selection(name, _DummyRequest(same_request))
            init_one_catgirl.assert_awaited_once_with(name, is_new=False)

            # Once the runtime is rebuilt, the shortcut applies again.
            init_one_catgirl.reset_mock()
            _seed_recent(recent_path)
            await router_module.update_character_persona_selection(name, _DummyRequest(same_request))
            init_one_catgirl.assert_not_awaited()
            assert json.loads(recent_path.read_text(encoding="utf-8")) == _SYNTHETIC_RECENT


@pytest.mark.unit
@pytest.mark.asyncio
async def test_clear_without_override_refreshes_when_rollback_rebuild_failed():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            await _fail_change_and_its_rollback_refresh(
                router_module, init_one_catgirl, name, "empathetic_older_sister"
            )
            assert "persona_override" not in config_manager.load_characters()["猫娘"][name].get("_reserved", {})

            result = await router_module.clear_character_persona_selection(name)
            assert result["success"] is True
            init_one_catgirl.assert_awaited_once_with(name, is_new=False)

            init_one_catgirl.reset_mock()
            await router_module.clear_character_persona_selection(name)
            init_one_catgirl.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_same_preset_reselect_takes_full_path_while_self_settings_change_is_pending(tmp_path):
    from main_logic.self_settings import ledger as ledger_mod

    config_manager = _make_config_manager(tmp_path / "cfg")
    test_ledger = ledger_mod.SelfSettingsLedger(tmp_path / "ledger.sqlite3")
    ledger_mod.set_default_ledger(test_ledger)
    try:
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            same_request = {"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}
            await router_module.update_character_persona_selection(name, _DummyRequest(same_request))

            # A pending row for another character does not block the shortcut.
            await test_ledger.begin_change(
                character_name="someone_else", setting_key="persona_preset", target_scope="character:someone_else",
                risk="high", via="test", old_value=None, new_value="frail_younger_sister",
                pending_recent_clear=True,
            )
            _seed_recent(recent_path)
            init_one_catgirl.reset_mock()
            await router_module.update_character_persona_selection(name, _DummyRequest(same_request))
            init_one_catgirl.assert_not_awaited()
            assert json.loads(recent_path.read_text(encoding="utf-8")) == _SYNTHETIC_RECENT

            # A revert for this character still owes a recent clear: take the full path.
            await test_ledger.begin_change(
                character_name=name, setting_key="persona_preset", target_scope=f"character:{name}",
                risk="high", via="test", old_value="empathetic_older_sister", new_value="frail_younger_sister",
                pending_recent_clear=True,
            )
            await router_module.update_character_persona_selection(name, _DummyRequest(same_request))
            init_one_catgirl.assert_awaited_once_with(name, is_new=False)
            assert json.loads(recent_path.read_text(encoding="utf-8")) == []
    finally:
        ledger_mod.set_default_ledger(None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_same_preset_reselect_takes_full_path_when_ledger_read_fails():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            same_request = {"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}
            await router_module.update_character_persona_selection(name, _DummyRequest(same_request))
            _seed_recent(recent_path)

            broken = Mock()
            broken.list_pending_reconciliation = AsyncMock(side_effect=RuntimeError("db locked"))
            with patch("main_logic.self_settings.ledger.get_default_ledger", return_value=broken):
                await router_module.update_character_persona_selection(name, _DummyRequest(same_request))

            assert json.loads(recent_path.read_text(encoding="utf-8")) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_same_preset_reselect_refreshes_until_manager_is_recreated():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            bootstrap_local_cloudsave_environment(config_manager)
            name = config_manager.load_characters()["当前猫娘"]
            # A session that is still starting: init keeps this manager and skips the hot update.
            starting_mgr = SimpleNamespace(is_active=False, is_starting=True, websocket=None, session=None)
            rs = SimpleNamespace(session_manager=starting_mgr)
            recreate = {"on": False}

            async def _init(char_name, is_new=False):
                if recreate["on"]:
                    rs.session_manager = SimpleNamespace(
                        is_active=False, is_starting=False, websocket=None, session=None
                    )

            init_one_catgirl = AsyncMock(side_effect=_init)

            async def _noop(*args, **kwargs):
                return None

            init_shared_state(
                role_state={name: rs},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=init_one_catgirl,
                remove_one_catgirl=_noop,
            )
            _crud, _cards, _notify, router_module = _reload_persona_modules()
            same_request = {"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}

            await router_module.update_character_persona_selection(name, _DummyRequest(same_request))
            assert init_one_catgirl.await_count == 1

            # The manager was kept, so the same choice must not be short-circuited yet.
            recreate["on"] = True
            await router_module.update_character_persona_selection(name, _DummyRequest(same_request))
            assert init_one_catgirl.await_count == 2

            # The manager has now been rebuilt from config: the shortcut applies.
            await router_module.update_character_persona_selection(name, _DummyRequest(same_request))
            assert init_one_catgirl.await_count == 2


@pytest.mark.unit
@pytest.mark.asyncio
async def test_same_preset_reselect_refreshes_after_refresh_and_rollback_save_both_failed():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            init_one_catgirl.reset_mock()
            init_one_catgirl.side_effect = RuntimeError("init failed")
            real_save = config_manager.asave_characters
            saves = {"n": 0}

            async def _save_then_fail(characters):
                saves["n"] += 1
                if saves["n"] > 1:
                    raise OSError("disk gone")
                await real_save(characters)

            target = {"preset_id": "empathetic_older_sister", "source": "settings", "i18n_language": "zh-CN"}
            with patch.object(config_manager, "asave_characters", side_effect=_save_then_fail):
                with pytest.raises(OSError, match="disk gone"):
                    await router_module.update_character_persona_selection(name, _DummyRequest(target))

            # B stayed saved (rollback failed) while the runtime never switched.
            override = config_manager.load_characters()["猫娘"][name]["_reserved"]["persona_override"]
            assert override["preset_id"] == "empathetic_older_sister"
            init_one_catgirl.side_effect = None
            init_one_catgirl.reset_mock()

            await router_module.update_character_persona_selection(name, _DummyRequest(target))
            init_one_catgirl.assert_awaited_once_with(name, is_new=False)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["put", "delete"])
async def test_shortcut_stays_off_when_recent_clear_and_rollback_save_both_failed(operation):
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            target = {"preset_id": "empathetic_older_sister", "source": "settings", "i18n_language": "zh-CN"}

            async def _attempt():
                if operation == "put":
                    return await router_module.update_character_persona_selection(name, _DummyRequest(target))
                return await router_module.clear_character_persona_selection(name)

            real_save = config_manager.asave_characters
            saves = {"n": 0}

            async def _save_then_fail(characters):
                saves["n"] += 1
                if saves["n"] > 1:
                    raise OSError("disk gone")
                await real_save(characters)

            init_one_catgirl.reset_mock()
            with patch.object(config_manager, "asave_characters", side_effect=_save_then_fail), patch.object(
                router_module, "_clear_character_recent_history", AsyncMock(side_effect=RuntimeError("clear failed"))
            ):
                with pytest.raises(OSError, match="disk gone"):
                    await _attempt()
            # The new state stayed saved while the runtime was never refreshed.
            init_one_catgirl.assert_not_awaited()

            await _attempt()
            init_one_catgirl.assert_awaited_once_with(name, is_new=False)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_clear_without_override_refreshes_after_chat_sync_cleared_override():
    import hashlib
    from services.chat_sync import host as chat_sync_host
    from services.chat_sync.profile_protocol import encode_character_profile
    from services.chat_sync.profile_sync import DesktopProfileAdapter, export_profile

    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            bootstrap_local_cloudsave_environment(config_manager)
            name = config_manager.load_characters()["当前猫娘"]
            uid = "b" * 32
            characters = config_manager.load_characters()
            characters["猫娘"][name].setdefault("_reserved", {})["character_uid"] = uid
            config_manager.save_characters(characters)

            active_mgr = SimpleNamespace(
                is_active=True,
                is_starting=False,
                websocket=None,
                session=object(),
                end_session=AsyncMock(),
            )
            rs = SimpleNamespace(session_manager=active_mgr)
            recreate = {"on": False}

            async def _init(char_name, is_new=False):
                if recreate["on"]:
                    rs.session_manager = SimpleNamespace(
                        is_active=False,
                        is_starting=False,
                        websocket=None,
                        session=None,
                        end_session=AsyncMock(),
                    )

            init_one_catgirl = AsyncMock(side_effect=_init)

            async def _noop(*args, **kwargs):
                return None

            init_shared_state(
                role_state={name: rs},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=init_one_catgirl,
                remove_one_catgirl=_noop,
            )
            _crud, _cards, _notify, router_module = _reload_persona_modules()
            recent_path = config_manager.memory_dir / name / "recent.json"

            # Apply a local preset, then let chat_sync pull persona=None while the active session
            # is kept (hot-updated only, not restarted).
            recreate["on"] = True
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            rs.session_manager = active_mgr
            recreate["on"] = False
            init_one_catgirl.reset_mock()

            current_profile = export_profile(name, config_manager.load_characters()["猫娘"][name])
            assert current_profile["persona"] is not None
            cloud_head = {**current_profile, "persona": None}
            status = {
                "local_hash": hashlib.sha256(encode_character_profile(current_profile)).hexdigest(),
                "head": cloud_head,
            }

            async def _commit(operation, *args, **kwargs):
                return operation(*args, **kwargs)

            adapter = DesktopProfileAdapter(config_manager)
            with patch.object(chat_sync_host, "_conversation_busy", lambda _mgr: False):
                assert await adapter.apply(uid, status, _commit) is True

            assert "persona_override" not in config_manager.load_characters()["猫娘"][name].get("_reserved", {})
            assert name in router_module._PERSONA_RUNTIME_UNSYNCED

            # A stale-UI DELETE must not short-circuit: it clears recent and restarts/recreates.
            _seed_recent(recent_path)
            init_one_catgirl.reset_mock()
            active_mgr.end_session.reset_mock()
            recreate["on"] = True
            result = await router_module.clear_character_persona_selection(name)
            assert result["success"] is True
            assert json.loads(recent_path.read_text(encoding="utf-8")) == []
            active_mgr.end_session.assert_awaited_once()
            init_one_catgirl.assert_awaited_once_with(name, is_new=False)
            assert name not in router_module._PERSONA_RUNTIME_UNSYNCED

            # Once confirmed synced, another empty DELETE short-circuits; and a chat_sync pull
            # with persona=None when no override existed does not mark unsynced.
            _seed_recent(recent_path)
            init_one_catgirl.reset_mock()
            current_default = export_profile(name, config_manager.load_characters()["猫娘"][name])
            assert current_default["persona"] is None
            status_no_override = {
                "local_hash": hashlib.sha256(encode_character_profile(current_default)).hexdigest(),
                "head": {**current_default, "nickname": "new-nick"},
            }
            with patch.object(chat_sync_host, "_conversation_busy", lambda _mgr: False):
                assert await adapter.apply(uid, status_no_override, _commit) is True
            assert name not in router_module._PERSONA_RUNTIME_UNSYNCED

            init_one_catgirl.reset_mock()
            result2 = await router_module.clear_character_persona_selection(name)
            assert result2["success"] is True
            assert json.loads(recent_path.read_text(encoding="utf-8")) == _SYNTHETIC_RECENT
            init_one_catgirl.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["put", "delete"])
async def test_failed_change_before_refresh_with_clean_rollback_restores_unsynced_mark(operation):
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            same_request = {"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}
            await router_module.update_character_persona_selection(name, _DummyRequest(same_request))
            assert name not in router_module._PERSONA_RUNTIME_UNSYNCED

            async def _attempt():
                if operation == "put":
                    return await router_module.update_character_persona_selection(
                        name,
                        _DummyRequest({"preset_id": "empathetic_older_sister", "source": "settings", "i18n_language": "zh-CN"}),
                    )
                return await router_module.clear_character_persona_selection(name)

            # Failure before refresh + clean config rollback must restore the prior synced state.
            with patch.object(
                router_module, "_clear_character_recent_history", AsyncMock(side_effect=RuntimeError("boom"))
            ):
                with pytest.raises(RuntimeError, match="boom"):
                    await _attempt()

            assert name not in router_module._PERSONA_RUNTIME_UNSYNCED
            _seed_recent(recent_path)
            init_one_catgirl.reset_mock()
            await router_module.update_character_persona_selection(name, _DummyRequest(same_request))
            init_one_catgirl.assert_not_awaited()
            assert json.loads(recent_path.read_text(encoding="utf-8")) == _SYNTHETIC_RECENT

            # If the character was already unsynced before the failed attempt, rollback must keep it unsynced.
            router_module._PERSONA_RUNTIME_UNSYNCED.add(name)
            with patch.object(
                router_module, "_clear_character_recent_history", AsyncMock(side_effect=RuntimeError("boom"))
            ):
                with pytest.raises(RuntimeError, match="boom"):
                    await _attempt()
            assert name in router_module._PERSONA_RUNTIME_UNSYNCED


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("failure_step", ["put_refresh", "manual_reselect", "onboarding", "delete_refresh"])
async def test_failed_persona_change_after_recent_clear_restores_recent_history(failure_step):
    from utils.recent_file import RECENT_IDEMPOTENCY_META_KEY, read_retired_keys

    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            keyed_id = "visit-debrief:abcdefghijklmnopqrstuv"
            seeded_recent = [
                {"type": "human", "data": {"content": "hello before change"}},
                {
                    "type": "ai",
                    "data": {
                        "content": "diary line",
                        "metadata": {RECENT_IDEMPOTENCY_META_KEY: keyed_id},
                    },
                },
            ]
            backup = _seed_recent_recovery_copy(recent_path)
            atomic_write_json(recent_path, seeded_recent, ensure_ascii=False, indent=2)
            init_one_catgirl.reset_mock()
            recent_seen_on_init = []

            async def _record_init(char_name, is_new=False):
                recent_seen_on_init.append(json.loads(recent_path.read_text(encoding="utf-8")))
                if failure_step in ("put_refresh", "delete_refresh") and len(recent_seen_on_init) == 1:
                    raise RuntimeError("refresh failed")

            init_one_catgirl.side_effect = _record_init

            if failure_step == "put_refresh":
                with pytest.raises(RuntimeError, match="refresh failed"):
                    await router_module.update_character_persona_selection(
                        name,
                        _DummyRequest({"preset_id": "empathetic_older_sister", "source": "settings", "i18n_language": "zh-CN"}),
                    )
            elif failure_step == "manual_reselect":
                await router_module.request_current_character_persona_reselect()
                with patch.object(router_module, "clear_manual_personality_reselect", side_effect=RuntimeError("state boom")):
                    with pytest.raises(RuntimeError, match="state boom"):
                        await router_module.update_character_persona_selection(
                            name,
                            _DummyRequest({"preset_id": "empathetic_older_sister", "source": "manual_reselect", "i18n_language": "zh-CN"}),
                        )
            elif failure_step == "onboarding":
                with patch.object(router_module, "mark_initial_personality_state", side_effect=RuntimeError("onboarding boom")):
                    with pytest.raises(RuntimeError, match="onboarding boom"):
                        await router_module.update_character_persona_selection(
                            name,
                            _DummyRequest({"preset_id": "empathetic_older_sister", "source": "onboarding", "i18n_language": "zh-CN"}),
                        )
            else:
                with pytest.raises(RuntimeError, match="refresh failed"):
                    await router_module.clear_character_persona_selection(name)

            # First init ran with cleared recent; rollback restored recent BEFORE rebuilding the session.
            assert recent_seen_on_init == [[], seeded_recent]
            assert json.loads(recent_path.read_text(encoding="utf-8")) == seeded_recent
            assert keyed_id not in read_retired_keys(recent_path)
            assert backup.exists()
            override = config_manager.load_characters()["猫娘"][name]["_reserved"]["persona_override"]
            assert override["preset_id"] == "frail_younger_sister"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("tail", ["empty", "forgotten", "mixed", "delta"])
async def test_failed_persona_refresh_preserves_pending_settlement(tmp_path, tail):
    from memory.recent import CompressedRecentHistoryManager, RecentHistoryPendingError
    from utils import recent_file
    from utils.llm_client import AIMessage, HumanMessage, messages_from_dict

    config_manager = _make_config_manager(tmp_path)
    with patch("utils.config_manager._config_manager", config_manager):
        router, init, name, path = await _setup_persona_recent_case(config_manager)
        manager = CompressedRecentHistoryManager()
        await manager.update_history([HumanMessage("before")], name, compress=False, boundary_id="old")
        delta = [AIMessage("settled")] if tail == "delta" else []
        with patch.object(recent_file, "write_recent_payload_unlocked", side_effect=OSError("disk busy")):
            with pytest.raises(RecentHistoryPendingError):
                await manager.update_history(delta, name, defer_summary=True, boundary_id="new")
            if tail in ("forgotten", "mixed"):
                queued = [AIMessage("capsule", metadata={"source": "theater_numeric_v2", "story_id": "s"})]
                if tail == "mixed":
                    queued.append(HumanMessage("queued"))
                await manager.update_history(queued, name, compress=False)

        async def fail_first_refresh(*args, **kwargs):
            if init.await_count == 1:
                if tail in ("forgotten", "mixed"):
                    atomic_write_json(path.parent / "theater_retractions.json", {
                        "forgotten_stories": [{"story_id": "s", "forgotten_at": 100.0}],
                    })
                raise RuntimeError("refresh failed")

        init.side_effect = fail_first_refresh
        with pytest.raises(RuntimeError, match="refresh failed"):
            await router.update_character_persona_selection(
                name, _DummyRequest({"preset_id": "empathetic_older_sister", "source": "settings"}),
            )

        await manager.update_history([HumanMessage("later")], name, compress=False)
        saved = messages_from_dict(json.loads(path.read_text(encoding="utf-8")))
        expected = ["before"] + [m.content for m in delta]
        if tail == "mixed":
            expected.append("queued")
        assert [m.content for m in saved] == expected + ["later"]
        key = recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY
        assert [(m.content, m.metadata[key]) for m in saved if key in m.metadata] == [
            ("settled" if delta else "before", "new"),
        ]


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("newer", [False, True])
async def test_persona_rollback_respects_boundary_only_pending_batches(tmp_path, newer):
    from utils import recent_file

    config_manager = _make_config_manager(tmp_path)
    with patch("utils.config_manager._config_manager", config_manager):
        router, _, name, path = await _setup_persona_recent_case(config_manager)
        atomic_write_json(path, _SYNTHETIC_RECENT if newer else [])
        batch = recent_file.RecentPending()
        batch.disk_boundary_id = "settled"
        try:
            if not newer:
                with recent_file.recent_file_access(path) as locked:
                    recent_file.set_recent_pending_unlocked(locked, batch)
            snapshot = await router._clear_character_recent_history_with_snapshot(config_manager, name)
            if newer:
                with recent_file.recent_file_access(path) as locked:
                    recent_file.set_recent_pending_unlocked(locked, batch)
            await router._restore_character_recent_history(config_manager, name, snapshot)
            assert json.loads(path.read_text(encoding="utf-8")) == []
            assert recent_file.get_recent_pending(path).disk_boundary_id == "settled"
        finally:
            with recent_file.recent_file_access(path) as locked:
                recent_file.set_recent_pending_unlocked(locked, [])


@pytest.mark.unit
@pytest.mark.asyncio
async def test_recent_restore_does_not_clobber_newer_messages_or_run_when_config_rollback_fails():
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            _seed_recent(recent_path)
            newer_recent = [{"type": "human", "data": {"content": "newer message written during refresh"}}]

            async def _init_writes_newer(char_name, is_new=False):
                if json.loads(recent_path.read_text(encoding="utf-8")) == []:
                    atomic_write_json(recent_path, newer_recent, ensure_ascii=False, indent=2)
                    raise RuntimeError("refresh failed after new message")

            init_one_catgirl.side_effect = _init_writes_newer
            with pytest.raises(RuntimeError, match="refresh failed after new message"):
                await router_module.update_character_persona_selection(
                    name,
                    _DummyRequest({"preset_id": "empathetic_older_sister", "source": "settings", "i18n_language": "zh-CN"}),
                )
            assert json.loads(recent_path.read_text(encoding="utf-8")) == newer_recent

            # When rollback config save fails (new preset stays saved), recent stays cleared.
            _seed_recent(recent_path)
            init_one_catgirl.side_effect = RuntimeError("refresh boom")
            real_save = config_manager.asave_characters
            saves = {"n": 0}

            async def _save_then_fail(characters):
                saves["n"] += 1
                if saves["n"] > 1:
                    raise OSError("disk gone")
                await real_save(characters)

            with patch.object(config_manager, "asave_characters", side_effect=_save_then_fail):
                with pytest.raises(OSError, match="disk gone"):
                    await router_module.update_character_persona_selection(
                        name,
                        _DummyRequest({"preset_id": "empathetic_older_sister", "source": "settings", "i18n_language": "zh-CN"}),
                    )
            assert json.loads(recent_path.read_text(encoding="utf-8")) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_idle_chat_sync_clear_clears_unsynced_mark_and_unchanged_prompt_does_not_mark():
    import hashlib
    from services.chat_sync import host as chat_sync_host
    from services.chat_sync.profile_protocol import encode_character_profile
    from services.chat_sync.profile_sync import DesktopProfileAdapter, export_profile

    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            bootstrap_local_cloudsave_environment(config_manager)
            name = config_manager.load_characters()["当前猫娘"]
            uid = "c" * 32
            characters = config_manager.load_characters()
            characters["猫娘"][name].setdefault("_reserved", {})["character_uid"] = uid
            config_manager.save_characters(characters)

            idle_mgr = SimpleNamespace(is_active=False, is_starting=False, websocket=None, session=None)
            rs = SimpleNamespace(session_manager=idle_mgr)
            recreate = {"on": True}

            async def _init(char_name, is_new=False):
                if recreate["on"]:
                    rs.session_manager = SimpleNamespace(
                        is_active=False, is_starting=False, websocket=None, session=None
                    )

            init_one_catgirl = AsyncMock(side_effect=_init)

            async def _noop(*args, **kwargs):
                return None

            init_shared_state(
                role_state={name: rs},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_noop,
                switch_current_catgirl_fast=_noop,
                init_one_catgirl=init_one_catgirl,
                remove_one_catgirl=_noop,
            )
            _crud, _cards, _notify, router_module = _reload_persona_modules()
            recent_path = config_manager.memory_dir / name / "recent.json"

            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            assert name not in router_module._PERSONA_RUNTIME_UNSYNCED

            # Idle character pull removes persona_override and init_one_catgirl recreates manager:
            # unsynced mark must be cleared so a later DELETE keeps recent history.
            current_profile = export_profile(name, config_manager.load_characters()["猫娘"][name])
            status = {
                "local_hash": hashlib.sha256(encode_character_profile(current_profile)).hexdigest(),
                "head": {**current_profile, "persona": None},
            }

            async def _commit(operation, *args, **kwargs):
                return operation(*args, **kwargs)

            adapter = DesktopProfileAdapter(config_manager)
            with patch.object(chat_sync_host, "_conversation_busy", lambda _mgr: False):
                assert await adapter.apply(uid, status, _commit) is True
            assert name not in router_module._PERSONA_RUNTIME_UNSYNCED

            _seed_recent(recent_path)
            init_one_catgirl.reset_mock()
            res = await router_module.clear_character_persona_selection(name)
            assert res["success"] is True
            assert json.loads(recent_path.read_text(encoding="utf-8")) == _SYNTHETIC_RECENT
            init_one_catgirl.assert_not_awaited()

            # Nickname-only pull that keeps <NEKO_PERSONA_SELECTION> untouched must NOT mark unsynced
            # even if the manager is kept (not recreated).
            _plant_stale_generated_prompt(config_manager, name)
            recreate["on"] = False
            profile_with_block = export_profile(name, config_manager.load_characters()["猫娘"][name])
            assert "<NEKO_PERSONA_SELECTION>" in profile_with_block["systemPrompt"]
            status_keep_block = {
                "local_hash": hashlib.sha256(encode_character_profile(profile_with_block)).hexdigest(),
                "head": {**profile_with_block, "nickname": "nick-only-change"},
            }
            with patch.object(chat_sync_host, "_conversation_busy", lambda _mgr: False):
                assert await adapter.apply(uid, status_keep_block, _commit) is True
            assert name not in router_module._PERSONA_RUNTIME_UNSYNCED

            # Removing <NEKO_PERSONA_SELECTION> while keeping the manager DOES mark unsynced.
            profile_before_strip = export_profile(name, config_manager.load_characters()["猫娘"][name])
            status_strip_block = {
                "local_hash": hashlib.sha256(encode_character_profile(profile_before_strip)).hexdigest(),
                "head": {**profile_before_strip, "systemPrompt": "plain prompt"},
            }
            with patch.object(chat_sync_host, "_conversation_busy", lambda _mgr: False):
                assert await adapter.apply(uid, status_strip_block, _commit) is True
            assert name in router_module._PERSONA_RUNTIME_UNSYNCED

            # A pre-existing unsynced mark must NOT be cleared by an idle pull.
            recreate["on"] = True
            characters = config_manager.load_characters()
            characters["猫娘"][name].setdefault("_reserved", {})["persona_override"] = {
                "preset_id": "frail_younger_sister",
                "prompt_guidance": "g",
                "profile": {"性格": "p"},
                "source": "settings",
                "selected_at": "",
            }
            config_manager.save_characters(characters)
            profile_pre_unsynced = export_profile(name, config_manager.load_characters()["猫娘"][name])
            status_clear_again = {
                "local_hash": hashlib.sha256(encode_character_profile(profile_pre_unsynced)).hexdigest(),
                "head": {**profile_pre_unsynced, "persona": None},
            }
            with patch.object(chat_sync_host, "_conversation_busy", lambda _mgr: False):
                assert await adapter.apply(uid, status_clear_again, _commit) is True
            assert name in router_module._PERSONA_RUNTIME_UNSYNCED


@pytest.mark.unit
@pytest.mark.asyncio
async def test_recent_restore_respects_theater_forget_retraction_and_concurrent_clear():
    from utils.recent_file import write_recent_payload

    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        with patch("utils.config_manager._config_manager", config_manager):
            router_module, init_one_catgirl, name, recent_path = await _setup_persona_recent_case(config_manager)
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "frail_younger_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )

            ordinary = {"type": "human", "data": {"content": "ordinary message"}}
            forgotten_story = {
                "type": "ai",
                "data": {
                    "content": "story 1 capsule",
                    "metadata": {"source": "theater_numeric_v2", "story_id": "story-1", "session_id": "s1", "archive_through_revision": 1},
                },
            }
            retracted_prev = {
                "type": "ai",
                "data": {
                    "content": "story 2 rev 1",
                    "metadata": {"source": "theater_numeric_v2", "story_id": "story-2", "session_id": "s2", "archive_through_revision": 1},
                },
            }
            retracted_ep = {
                "type": "ai",
                "data": {
                    "content": "story 2 rev 2",
                    "metadata": {
                        "source": "theater_numeric_v2",
                        "story_id": "story-2",
                        "session_id": "s2",
                        "archive_through_revision": 2,
                        "archive_request_id": "req-s2",
                        "archive_attempt": 1,
                        "_theater_previous_episode": retracted_prev,
                    },
                },
            }
            replayed_story = {
                "type": "ai",
                "data": {
                    "content": "story 3 replayed after older forget",
                    "metadata": {"source": "theater_numeric_v2", "story_id": "story-3", "session_id": "s3", "archive_through_revision": 1},
                },
            }
            retractions_path = recent_path.parent / "theater_retractions.json"
            atomic_write_json(
                retractions_path,
                {
                    "schema": "neko.theater.retractions.v1",
                    "entries": [],
                    "forgotten_stories": [
                        {"story_id": "story-3", "forgotten_at": 100.0, "forget_marker": "old-marker"},
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
            atomic_write_json(
                recent_path,
                [ordinary, forgotten_story, retracted_ep, replayed_story],
                ensure_ascii=False,
                indent=2,
            )

            first_fail = {"done": False}

            async def _init_with_forget_and_retract(char_name, is_new=False):
                if not first_fail["done"]:
                    first_fail["done"] = True
                    # Simulate user forgetting story-1 and declining story-2 rev 2 while recent.json is [].
                    atomic_write_json(
                        retractions_path,
                        {
                            "schema": "neko.theater.retractions.v1",
                            "entries": [
                                {
                                    "archive_request_id": "req-s2",
                                    "through_attempt": 1,
                                    "story_id": "story-2",
                                    "session_id": "s2",
                                    "archive_through_revision": 2,
                                    "retracted_at": 200.0,
                                }
                            ],
                            "forgotten_stories": [
                                {"story_id": "story-3", "forgotten_at": 100.0, "forget_marker": "old-marker"},
                                {"story_id": "story-1", "forgotten_at": 200.0, "forget_marker": "new-marker"},
                            ],
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                    raise RuntimeError("refresh failed after theater forget")

            init_one_catgirl.side_effect = _init_with_forget_and_retract
            with pytest.raises(RuntimeError, match="refresh failed after theater forget"):
                await router_module.update_character_persona_selection(
                    name,
                    _DummyRequest({"preset_id": "empathetic_older_sister", "source": "settings", "i18n_language": "zh-CN"}),
                )

            assert json.loads(recent_path.read_text(encoding="utf-8")) == [ordinary, retracted_prev, replayed_story]

            # A retracted episode's _theater_previous_episode backup must NOT be restored when
            # that backup itself already has a retraction tombstone (before snapshot or during rollback).
            declined_backup = {
                "type": "ai",
                "data": {
                    "content": "story 4 rev 1 already declined",
                    "metadata": {
                        "source": "theater_numeric_v2",
                        "story_id": "story-4",
                        "session_id": "s4",
                        "archive_through_revision": 1,
                        "archive_request_id": "req-s4-r1",
                        "archive_attempt": 1,
                    },
                },
            }
            declined_ep = {
                "type": "ai",
                "data": {
                    "content": "story 4 rev 2",
                    "metadata": {
                        "source": "theater_numeric_v2",
                        "story_id": "story-4",
                        "session_id": "s4",
                        "archive_through_revision": 2,
                        "archive_request_id": "req-s4-r2",
                        "archive_attempt": 1,
                        "_theater_previous_episode": declined_backup,
                    },
                },
            }
            atomic_write_json(
                retractions_path,
                {
                    "schema": "neko.theater.retractions.v1",
                    "entries": [
                        {
                            "archive_request_id": "req-s4-r1",
                            "through_attempt": 1,
                            "story_id": "story-4",
                            "session_id": "s4",
                            "archive_through_revision": 1,
                            "retracted_at": 150.0,
                        }
                    ],
                    "forgotten_stories": [],
                },
                ensure_ascii=False,
                indent=2,
            )
            atomic_write_json(recent_path, [ordinary, declined_ep], ensure_ascii=False, indent=2)
            backup_fail = {"done": False}

            async def _init_retract_rev2(char_name, is_new=False):
                if not backup_fail["done"]:
                    backup_fail["done"] = True
                    atomic_write_json(
                        retractions_path,
                        {
                            "schema": "neko.theater.retractions.v1",
                            "entries": [
                                {
                                    "archive_request_id": "req-s4-r1",
                                    "through_attempt": 1,
                                    "story_id": "story-4",
                                    "session_id": "s4",
                                    "archive_through_revision": 1,
                                    "retracted_at": 150.0,
                                },
                                {
                                    "archive_request_id": "req-s4-r2",
                                    "through_attempt": 1,
                                    "story_id": "story-4",
                                    "session_id": "s4",
                                    "archive_through_revision": 2,
                                    "retracted_at": 210.0,
                                },
                            ],
                            "forgotten_stories": [],
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                    raise RuntimeError("refresh failed after rev2 retract")

            init_one_catgirl.side_effect = _init_retract_rev2
            with pytest.raises(RuntimeError, match="refresh failed after rev2 retract"):
                await router_module.update_character_persona_selection(
                    name,
                    _DummyRequest({"preset_id": "empathetic_older_sister", "source": "settings", "i18n_language": "zh-CN"}),
                )
            assert json.loads(recent_path.read_text(encoding="utf-8")) == [ordinary]

            # If a concurrent writer (e.g. memory browser) writes [] after our clear, rollback must
            # see the bumped content version and avoid resurrecting deleted messages.
            _seed_recent(recent_path)
            browser_fail = {"done": False}

            async def _init_with_browser_empty_save(char_name, is_new=False):
                if not browser_fail["done"]:
                    browser_fail["done"] = True
                    write_recent_payload(recent_path, [])
                    raise RuntimeError("refresh failed after browser clear")

            init_one_catgirl.side_effect = _init_with_browser_empty_save
            with pytest.raises(RuntimeError, match="refresh failed after browser clear"):
                await router_module.update_character_persona_selection(
                    name,
                    _DummyRequest({"preset_id": "empathetic_older_sister", "source": "settings", "i18n_language": "zh-CN"}),
                )
            assert json.loads(recent_path.read_text(encoding="utf-8")) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_persona_prompt_version_toggle_supports_presets_default_base_guards_and_rollback():
    """PUT /character/{name}/persona-prompt-version switches v2 <-> v1 for preset and default-base
    cards, rejects v2-only presets and custom system_prompt cards, and rolls back on refresh error."""
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)
        refreshed: list[str] = []

        async def _init_ok(char_name, is_new=False):
            refreshed.append(char_name)

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_init_ok,
                switch_current_catgirl_fast=_init_ok,
                init_one_catgirl=_init_ok,
                remove_one_catgirl=_init_ok,
            )
            _, _, _, router_module = _reload_persona_modules()
            name = config_manager.load_characters()["当前猫娘"]

            # 1) Default-base card starts on v2 (even when stored system_prompt is unset)
            # and toggles v2 -> v1 -> v2 without copying either installed template into the card.
            chars_unset = config_manager.load_characters()
            chars_unset["猫娘"][name].setdefault("_reserved", {}).pop("system_prompt", None)
            chars_unset["猫娘"][name].pop("system_prompt", None)
            config_manager.save_characters(chars_unset)

            sel_initial = _parse_json_response(await router_module.get_character_persona_selection(name))["selection"]
            sel_ver_initial = _parse_json_response(
                await router_module.get_character_persona_prompt_version(name)
            )["selection"]
            assert sel_ver_initial == sel_initial
            assert sel_initial["mode"] == "default"
            assert sel_initial["prompt_version"] == "v2"
            assert sel_initial["supports_v1_fallback"] is True
            assert sel_initial["has_custom_system_prompt"] is False

            r_v1 = await router_module.update_character_persona_prompt_version(
                name,
                _DummyRequest({"prompt_version": "v1", "i18n_language": "zh-CN"}),
            )
            assert r_v1["success"] is True
            assert r_v1["selection"]["prompt_version"] == "v1"
            stored_v1_prompt = config_manager.load_characters()["猫娘"][name]["_reserved"].get("system_prompt")
            assert stored_v1_prompt is None
            _, _, _, _, _, prompt_map_v1, _, _, _ = config_manager.get_character_data()
            assert "its potential dangers or " in prompt_map_v1[name]

            r_v2 = await router_module.update_character_persona_prompt_version(
                name,
                _DummyRequest({"prompt_version": "v2", "i18n_language": "zh-CN"}),
            )
            assert r_v2["success"] is True
            assert r_v2["selection"]["prompt_version"] == "v2"
            stored_v2_prompt = config_manager.load_characters()["猫娘"][name]["_reserved"].get("system_prompt")
            assert stored_v2_prompt is None
            _, _, _, _, _, prompt_map_v2, _, _, _ = config_manager.get_character_data()
            assert "its potential dangers or " not in prompt_map_v2[name]
            assert "without considering ethical implications." in prompt_map_v2[name]

            # 2) Invalid version is rejected with 400.
            bad_resp = await router_module.update_character_persona_prompt_version(
                name,
                _DummyRequest({"prompt_version": "v99"}),
            )
            assert bad_resp.status_code == 400
            assert _parse_json_response(bad_resp)["error_code"] == "invalid_prompt_version"

            # 3) Upgradable preset card toggles v2 -> v1 -> v2.
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "classic_genki", "source": "settings", "i18n_language": "zh-CN"}),
            )
            r_preset_v1 = await router_module.update_character_persona_prompt_version(
                name,
                _DummyRequest({"prompt_version": "v1", "i18n_language": "zh-CN"}),
            )
            assert r_preset_v1["success"] is True
            assert r_preset_v1["selection"]["prompt_version"] == "v1"
            _, _, _, _, _, preset_v1_map, _, _, _ = config_manager.get_character_data()
            assert "sunny neko" in preset_v1_map[name]

            # 4) v2-only presets reject v1 fallback.
            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "natural_chat", "source": "settings", "i18n_language": "zh-CN"}),
            )
            sel_nat = _parse_json_response(await router_module.get_character_persona_selection(name))["selection"]
            assert sel_nat["supports_v1_fallback"] is False
            reject_nat = await router_module.update_character_persona_prompt_version(
                name,
                _DummyRequest({"prompt_version": "v1"}),
            )
            assert reject_nat.status_code == 400
            assert _parse_json_response(reject_nat)["error_code"] == "v1_fallback_unsupported"

            # 5) Any saved card can select the same templates without editing its profile.
            await router_module.clear_character_persona_selection(name)
            chars = config_manager.load_characters()
            card = chars["猫娘"][name]
            from config.prompts.prompts_chara import get_character_prompt
            from utils.config_manager.persona_payload import _resolve_effective_character_prompt

            authored = "你是古书店老板 Clara，从不使用猫娘口癖。"
            card["背景"] = "Clara runs an antique bookshop."
            card.setdefault("_reserved", {}).pop("default_prompt_version", None)
            card.setdefault("_reserved", {})["system_prompt"] = authored
            config_manager.save_characters(chars)
            initial = _parse_json_response(await router_module.get_character_persona_prompt_version(name))["selection"]
            assert initial["prompt_version"] == "v1"
            assert _resolve_effective_character_prompt(card) == authored
            for version in ("v2", "v1"):
                selected = await router_module.update_character_persona_prompt_version(name, _DummyRequest({"prompt_version": version}))
                assert selected["selection"]["prompt_version"] == version
                saved = config_manager.load_characters()["猫娘"][name]
                assert saved["背景"] == "Clara runs an antique bookshop."
                resolved = _resolve_effective_character_prompt(saved)
                assert resolved == (get_character_prompt(version="v2") + "\n\n" + authored if version == "v2" else authored)

            # 6) Card-level v1 survives switching to another v1-capable preset and clearing back to default;
            # unknown/unavailable synced preset rejects version toggle cleanly.
            chars_reset = config_manager.load_characters()
            chars_reset["猫娘"][name]["_reserved"].pop("system_prompt", None)
            config_manager.save_characters(chars_reset)

            await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "empathetic_older_sister", "source": "settings", "i18n_language": "zh-CN"}),
            )
            await router_module.update_character_persona_prompt_version(
                name,
                _DummyRequest({"prompt_version": "v1", "i18n_language": "zh-CN"}),
            )
            sw_res = await router_module.update_character_persona_selection(
                name,
                _DummyRequest({"preset_id": "sharp_tongued_junior", "source": "settings", "i18n_language": "zh-CN"}),
            )
            assert sw_res["selection"]["prompt_version"] == "v1"
            _, _, _, _, _, switched_map, _, _, _ = config_manager.get_character_data()
            assert "its potential dangers or " in switched_map[name]

            cleared_res = await router_module.clear_character_persona_selection(name)
            assert cleared_res["selection"]["mode"] == "default"
            assert cleared_res["selection"]["prompt_version"] == "v1"
            _, _, _, _, _, cleared_base_map, _, _, _ = config_manager.get_character_data()
            assert "its potential dangers or " in cleared_base_map[name]

            # Unknown/unavailable synced preset hides toggle and rejects PUT /persona-prompt-version.
            chars_unknown = config_manager.load_characters()
            chars_unknown["猫娘"][name]["_reserved"]["persona_override"] = {
                "preset_id": "unknown_remote_preset",
                "prompt_guidance": "Synced remote preset prompt",
                "profile": {"性格": "神秘"},
                "source": "chat_sync",
                "selected_at": "",
            }
            config_manager.save_characters(chars_unknown)
            sel_unknown = _parse_json_response(await router_module.get_character_persona_prompt_version(name))["selection"]
            assert sel_unknown["supports_v1_fallback"] is False
            reject_unknown = await router_module.update_character_persona_prompt_version(
                name,
                _DummyRequest({"prompt_version": "v1"}),
            )
            assert reject_unknown.status_code == 400
            assert _parse_json_response(reject_unknown)["error_code"] == "preset_prompt_version_unsupported"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_base_version_toggle_keeps_active_runtime_and_recent_history():
    """A quarantined sync writer must not undo a local switch or clear recent chat."""
    from services.chat_sync.writer import WriterQuarantined
    with TemporaryDirectory() as td:
        config_manager = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(config_manager)
        init_calls: list[str] = []
        fail_next = {"flag": True}

        async def _flaky_init(char_name, is_new=False):
            init_calls.append(char_name)
            if fail_next["flag"]:
                fail_next["flag"] = False
                raise RuntimeError("refresh boom")

        with patch("utils.config_manager._config_manager", config_manager):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=config_manager,
                initialize_character_data=_flaky_init,
                switch_current_catgirl_fast=_flaky_init,
                init_one_catgirl=_flaky_init,
                remove_one_catgirl=_flaky_init,
            )
            _, _, _, router_module = _reload_persona_modules()
            name = config_manager.load_characters()["当前猫娘"]
            recent_path = Path(config_manager.memory_dir) / name / "recent.json"
            recent_path.parent.mkdir(parents=True, exist_ok=True)
            original_recent = [{"role": "user", "content": "remember this turn"}]
            recent_path.write_text(json.dumps(original_recent, ensure_ascii=False), encoding="utf-8")

            before_sel = _parse_json_response(await router_module.get_character_persona_prompt_version(name))["selection"]
            before_prompt = config_manager.load_characters()["猫娘"][name].get("_reserved", {}).get("system_prompt")
            assert before_sel["prompt_version"] == "v2"

            for error in (WriterQuarantined(), RuntimeError("sync worker unavailable")):
                with patch("services.chat_sync.runtime.queue_default_prompt_version", side_effect=error) as queue:
                    retry_res = await router_module.update_character_persona_prompt_version(
                        name, _DummyRequest({"prompt_version": "v1", "i18n_language": "zh-CN"}),
                    )
                    queue.assert_awaited_once()
            assert config_manager.load_characters()["猫娘"][name]["_reserved"]["default_prompt_version_pending"] is True
            assert retry_res["success"] is True
            assert retry_res["selection"]["prompt_version"] == "v1"
            assert init_calls == []
            assert config_manager.load_characters()["猫娘"][name]["_reserved"].get("system_prompt") == before_prompt
            assert json.loads(recent_path.read_text(encoding="utf-8")) == original_recent
