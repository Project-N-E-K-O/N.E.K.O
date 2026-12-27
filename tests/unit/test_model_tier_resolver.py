"""Contracts for read-only model selection from one core snapshot."""

from copy import deepcopy
from unittest.mock import Mock

import pytest

from utils import config_manager as facade
from utils.config_manager import core_config
from utils.config_manager.tier_resolver import (
    SNAPSHOT_SLOT_FIELDS,
    WHOLE_FOLLOW_SLOTS,
    TierResolver,
)
from utils.http.url import same_endpoint
from utils.subscriptions.overlay import TIER_MODEL_KEY, TIER_PREFIX

pytestmark = pytest.mark.unit


@pytest.fixture
def manager(monkeypatch):
    # No local configuration, keys, disk reads or region probes in these tests.
    cm = object.__new__(facade.ConfigManager)
    monkeypatch.setattr(cm, "get_core_config", Mock(side_effect=AssertionError("unexpected snapshot read")))
    monkeypatch.setattr(
        cm, "_check_non_mainland", Mock(side_effect=AssertionError("unexpected region probe"))
    )
    monkeypatch.setattr(facade, "get_assist_api_profiles", lambda: {})
    monkeypatch.setattr(facade, "get_core_api_profiles", lambda: {"core": {"PROVIDER_TYPE": "websocket"}})
    return cm


def _snapshot(**overrides):
    return {
        "CORE_API_TYPE": "core",
        "CORE_URL": "https://core.example.test/v1",
        "CORE_API_KEY": "demo-core",
        "CORE_MODEL": "default-core",
        "PROVIDER_TYPE": "anthropic",
        "OPENROUTER_URL": "https://assist.example.test/v1",
        "OPENROUTER_API_KEY": "demo-assist",
        "assistApi": "claude",
        **{model: model.lower() for _, model, _, _ in SNAPSHOT_SLOT_FIELDS},
        **overrides,
    }


def test_snapshot_slot_contract_matches_subscription_and_whole_follow_fields():
    assert core_config.WHOLE_FOLLOW_SLOTS is WHOLE_FOLLOW_SLOTS
    by_prefix = {prefix: (model, url, key) for prefix, model, url, key in SNAPSHOT_SLOT_FIELDS}
    assert len(by_prefix) == len(SNAPSHOT_SLOT_FIELDS) == 13
    # The two voice paths share one saved endpoint. Snapshot order matters
    # when a slot inherits fields already chosen for an earlier provider.
    assert list(by_prefix) == [
        "conversation",
        "memory",
        "gameMain",
        "gameSummary",
        "recognition",
        "gameRecognition",
        "decision",
        "vision",
        "agent",
        "agentSmall",
        "agentAdvanced",
        "omni",
        "tts",
    ]
    for tier, prefix in TIER_PREFIX.items():
        model = TIER_MODEL_KEY[tier]
        assert by_prefix[prefix] == (model, f"{model}_URL", f"{model}_API_KEY")
    for prefix, (tier, fallback, following, key) in WHOLE_FOLLOW_SLOTS.items():
        assert key == TIER_MODEL_KEY[tier] == by_prefix[prefix][0]
        assert fallback in following.values()


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize(
    "tier, source",
    [
        ("conversation", "conversation"),
        ("game_main", "conversation"),
        ("memory", "memory"),
        ("summary", "memory"),
        ("game_summary", "memory"),
        ("recognition", "recognition"),
        ("emotion", "recognition"),
        ("game_recognition", "recognition"),
        ("agent_small", "recognition"),
        ("agent", "agent"),
        ("agent_advanced", "agent"),
        ("decision", "decision"),
        ("vision", "vision"),
        ("tts_default", "core"),
        ("tts_custom", "core"),
        ("realtime", "core"),
    ],
)
def test_unset_slots_preserve_the_general_endpoints_and_original_model_defaults(
    manager, tier, source, enabled
):
    config = _snapshot(ENABLE_CUSTOM_API=enabled)
    before = deepcopy(config)
    result = manager.get_model_api_config(tier, _core_config=config)
    assert config == before
    core = tier in {"tts_default", "realtime"}
    assert result["model"] == ("default-core" if source == "core" else f"{source}_model")
    assert result["base_url"] == config["CORE_URL" if core else "OPENROUTER_URL"]
    assert result["api_key"] == config["CORE_API_KEY" if core else "OPENROUTER_API_KEY"]
    assert result["provider_type"] == ("websocket" if core else "anthropic")
    assert result["is_custom"] is False
    assert result.get("api_type") == ("core" if tier == "realtime" else None)
    assert result.get("api_protocol") == (None if source == "core" else "claude")


@pytest.mark.parametrize(
    "tier, prefix, target",
    [
        ("game_main", "gameMain", "memory"),
        ("game_summary", "gameSummary", "conversation"),
        ("agent_small", "agentSmall", "agent"),
        ("agent_advanced", "agentAdvanced", "agent"),
        ("game_recognition", "gameRecognition", "recognition"),
    ],
)
def test_following_inherits_the_whole_subscription_without_a_second_read(
    manager, monkeypatch, tier, prefix, target
):
    plan = {
        "model": "plan-model",
        "base_url": "https://plan.example.test/v1",
        "api_key": "demo-plan",
        "provider_type": "openai_compatible",
        "subscription": "qwen",
    }
    snapshot = _snapshot(
        ENABLE_CUSTOM_API=True,
        SUBSCRIPTION_OVERLAY={target: plan},
        **{f"{prefix}ModelProvider": f"follow_{target}"},
    )
    read = Mock(return_value=snapshot)
    monkeypatch.setattr(manager, "get_core_config", read)
    before = deepcopy(snapshot)
    assert manager.get_model_api_config(tier) == {
        **plan,
        "is_custom": True,
        "api_type": None,
        "api_protocol": "qwen",
    }
    read.assert_called_once_with()
    assert snapshot == before


def test_each_lookup_observes_live_profile_getters_on_the_config_manager_facade(manager, monkeypatch):
    config = _snapshot(
        ENABLE_CUSTOM_API=True,
        conversationModelProvider="vendor",
        CONVERSATION_MODEL_URL="https://vendor.example.test/v1",
        CONVERSATION_MODEL_API_KEY="demo-vendor",
    )
    for kind in ("anthropic", "chatgpt"):
        profile = {"PROVIDER_TYPE": kind, "OPENROUTER_URL": config["CONVERSATION_MODEL_URL"]}
        monkeypatch.setattr(facade, "get_assist_api_profiles", lambda: {"vendor": profile})
        monkeypatch.setattr(facade, "get_core_api_profiles", lambda: {"core": profile})
        assert manager.get_model_api_config("conversation", _core_config=config)["provider_type"] == kind
        assert manager.get_model_api_config("realtime", _core_config=config)["provider_type"] == kind


@pytest.mark.parametrize("active, other", [("qwen", "qwen_intl"), ("qwen_intl", "qwen")])
def test_custom_voice_uses_active_then_saved_sibling_region_without_mixing_keys(
    manager, monkeypatch, active, other
):
    profiles = {
        region: {
            "OPENROUTER_URL": f"https://{region}.example.test/v1",
            "OPENROUTER_URLS": [f"https://alt-{region}.example.test/v1"],
        }
        for region in (active, other)
    }
    monkeypatch.setattr(facade, "get_assist_api_profiles", lambda: profiles)
    active_key = f"ASSIST_API_KEY_{active.upper()}"
    other_key = f"ASSIST_API_KEY_{other.upper()}"
    config = _snapshot(
        assistApi=active,
        RESOLVED_PROVIDER_URLS={f"assist:{other}": profiles[other]["OPENROUTER_URLS"][0]},
        **{active_key: "demo-active", other_key: "demo-other"},
    )
    first = manager.get_model_api_config("tts_custom", _core_config=config)
    assert (first["api_key"], first["base_url"]) == ("demo-active", config["OPENROUTER_URL"])
    config[active_key] = ""
    second = manager.get_model_api_config("tts_custom", _core_config=config)
    assert (second["api_key"], second["base_url"]) == ("demo-other", profiles[other]["OPENROUTER_URLS"][0])


def test_resolver_representation_omits_the_snapshot(manager):
    resolver = TierResolver(manager, _snapshot(), lambda: {}, lambda: {}, same_endpoint)
    assert "demo-core" not in repr(resolver)
    assert "demo-assist" not in repr(resolver)
    assert resolver.resolve("image") == {"enabled": False}
    with pytest.raises(ValueError, match="Unknown model_type"):
        resolver.resolve("not_a_tier")


@pytest.mark.parametrize("provider", ["custom", " custom "])
@pytest.mark.parametrize("missing", ["CONVERSATION_MODEL", "CONVERSATION_MODEL_URL"])
@pytest.mark.parametrize("window", [2048, -1, "4096"])
def test_incomplete_custom_conversation_fallback_does_not_inherit_window(manager, provider, missing, window):
    snapshot = _snapshot(
        ENABLE_CUSTOM_API=True, conversationModelProvider=provider,
        CONVERSATION_MODEL="local-test", CONVERSATION_MODEL_URL="http://localhost:1234/v1",
        CONVERSATION_MODEL_CONTEXT_WINDOW=window,
    )
    snapshot[missing] = ""
    resolved = manager.get_model_api_config("conversation", _core_config=snapshot)
    assert resolved["is_custom"] is False
    assert resolved["base_url"] == snapshot["OPENROUTER_URL"]
    assert "context_window" not in resolved


@pytest.mark.parametrize("missing", ["GAME_MAIN_MODEL", "GAME_MAIN_MODEL_URL"])
@pytest.mark.parametrize("window", [2048, -1, "4096"])
def test_incomplete_game_main_custom_fallback_does_not_inherit_window(manager, missing, window):
    snapshot = _snapshot(
        ENABLE_CUSTOM_API=True, conversationModelProvider="custom",
        CONVERSATION_MODEL="local-test", CONVERSATION_MODEL_URL="http://localhost:1234/v1",
        CONVERSATION_MODEL_CONTEXT_WINDOW=window, gameMainModelProvider="custom",
        GAME_MAIN_MODEL="game-test", GAME_MAIN_MODEL_URL="http://localhost:5678/v1",
    )
    # Supply the resolved snapshot directly: the file loader fills missing
    # fields from defaults, which would otherwise bypass this fallback branch.
    snapshot[missing] = ""
    before = deepcopy(snapshot)
    conversation = manager.get_model_api_config("conversation", _core_config=snapshot)
    resolved = manager.get_model_api_config("game_main", _core_config=snapshot)
    assert conversation["context_window"] == window
    assert resolved == {key: value for key, value in conversation.items() if key != "context_window"}
    assert snapshot == before


@pytest.mark.parametrize("with_window", [False, True])
@pytest.mark.parametrize(
    "tier, prefix, provider, target, subscription",
    [
        ("game_main", "gameMain", "follow_conversation", "conversation", False),
        ("game_summary", "gameSummary", "follow_memory", "memory", False),
        ("game_main", "gameMain", "follow_memory", "memory", True),
        ("game_summary", "gameSummary", "follow_conversation", "conversation", True),
        ("game_main", "gameMain", "custom", "conversation", False),
        ("game_summary", "gameSummary", "custom", "memory", False),
        ("agent_small", "agentSmall", "follow_recognition", "recognition", False),
        ("agent_small", "agentSmall", "follow_agent", "agent", False),
        ("agent_advanced", "agentAdvanced", "follow_agent", "agent", False),
        ("game_recognition", "gameRecognition", "follow_recognition", "recognition", False),
    ],
)
def test_cross_slot_delegation_preserves_source_config(
    manager, monkeypatch, tier, prefix, provider, target, subscription, with_window
):
    snapshot = _snapshot(ENABLE_CUSTOM_API=True, **{f"{prefix}ModelProvider": provider})
    source = {
        "model": "source-model", "base_url": "https://source.example.test/v1",
        "api_key": "demo-source", "provider_type": "anthropic", "api_protocol": "claude",
        "is_custom": True,
    }
    if subscription:
        source["subscription"] = "claude"
    if with_window:
        source["context_window"] = "4096"
    before = deepcopy(source)
    lookup = Mock(return_value=source)
    monkeypatch.setattr(manager, "get_model_api_config", lookup)
    resolver = TierResolver(manager, snapshot, lambda: {}, lambda: {}, same_endpoint)

    resolved = resolver.resolve(tier)

    lookup.assert_called_once_with(target, _core_config=snapshot)
    assert resolved == {key: value for key, value in before.items() if key != "context_window"}
    assert source == before
    if with_window:
        assert resolved is not source
