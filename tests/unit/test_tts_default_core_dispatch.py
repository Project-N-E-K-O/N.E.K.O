"""Priority, key ownership and late binding at the TTS core fallback boundary."""

from functools import partial

import pytest

from main_logic import tts_client
from utils import api_config_loader
from utils.tts import provider_registry


class _Config:
    def __init__(self):
        self.cfg = {
            "CORE_API_KEY": "core-key",
            "ASSIST_API_KEY_QWEN": " domestic ",
            "ASSIST_API_KEY_QWEN_INTL": " international ",
            "ttsModelProvider": "vllm_omni",
            "ttsModelUrl": "http://localhost:8091",
            "ttsModelId": "speech",
            "ttsVoiceId": "preset",
        }
        self.stored = {}
        self.cross_slot = set()
        self.raw_reads = []
        self.meta_reads = 0

    def get_core_config(self):
        return self.cfg

    def get_model_api_config(self, tier):
        return {"is_custom": True, "api_key": f"{tier}-key", "base_url": ""}

    def get_voices_for_current_api(self):
        self.meta_reads += 1
        return self.stored

    def voice_id_exists_in_any_storage(self, voice_id):
        return voice_id in self.cross_slot

    def get_cosyvoice_clone_runtime(self, provider):
        return {"api_key": f"{provider}-key"}

    def load_json_config(self, filename, default=None):
        self.raw_reads.append(filename)
        return {**self.cfg, "ttsModelApiKey": " endpoint-key "}


@pytest.fixture
def cm(monkeypatch):
    manager = _Config()
    monkeypatch.setattr(tts_client, "get_config_manager", lambda: manager)
    monkeypatch.setattr(api_config_loader, "get_free_voices", lambda: {"free": "free-preset"})
    return manager


_DEFAULTS = [
    ("qwen", "qwen_realtime_tts_worker", None, "qwen"),
    ("qwen_intl", "qwen_realtime_tts_worker", None, "qwen"),
    ("free", "free_realtime_tts_worker", None, "free"),
    ("step", "step_realtime_tts_worker", None, "step"),
    ("glm", "cogtts_tts_worker", None, "cogtts"),
    ("gemini", "gemini_tts_worker", None, "gemini"),
    ("openai", "openai_realtime_tts_worker", "core-key", "openai"),
    ("grok", "grok_streaming_tts_worker", "core-key", "grok"),
    ("unknown", "dummy_tts_worker", None, None),
]


@pytest.mark.parametrize("core,worker_name,key,provider", _DEFAULTS)
@pytest.mark.parametrize("enable_custom_api", [False, True])
@pytest.mark.parametrize("enable_gsv", [False, True])
def test_dispatch_priority_matrix(cm, core, worker_name, key, provider, enable_custom_api, enable_gsv):
    """The default applies only after configured workers, native and custom voices."""
    cm.cfg.update(ENABLE_CUSTOM_API=enable_custom_api, GPTSOVITS_ENABLED=enable_gsv)
    for has_custom, voice in [
        (False, ""), (True, ""), (False, "unlisted"),
        (True, "free-preset"), (True, "remote-clone"),
    ]:
        worker, override, selected = tts_client.get_tts_worker(core, has_custom, voice)
        if enable_gsv:
            assert (worker, override, selected) == (tts_client.gptsovits_tts_worker, None, "gptsovits")
        elif enable_custom_api:
            assert isinstance(worker, partial)
            assert (worker.func, override, selected) == (
                tts_client.vllm_omni_tts_worker, "endpoint-key", "vllm_omni",
            )
            assert worker.keywords["voice"] == "preset"
        elif voice == "remote-clone":
            assert (worker, override, selected) == (
                tts_client.cosyvoice_vc_tts_worker, "cosyvoice-key", "cosyvoice",
            )
        else:
            assert (worker, override, selected) == (getattr(tts_client, worker_name), key, provider)
    if enable_gsv:
        assert (cm.raw_reads, cm.meta_reads) == ([], 0)
    elif enable_custom_api:
        assert cm.raw_reads == ["core_config.json"] * 5


@pytest.mark.parametrize("core,worker_name,key,provider", _DEFAULTS)
def test_default_worker_is_late_bound_and_does_not_claim_ui_selection(
    cm, monkeypatch, core, worker_name, key, provider,
):
    def replacement(*_args):
        pytest.fail("dispatch must not run the worker")

    monkeypatch.setattr(tts_client, worker_name, replacement)
    assert tts_client.get_tts_worker(core) == (replacement, key, provider)
    assert provider_registry.selected_provider_key({"CORE_API_TYPE": core}, cm) is None


@pytest.mark.parametrize("core,expected", [
    ("qwen", "domestic"), ("qwen_intl", "international"),
])
def test_failed_configured_endpoint_uses_only_the_regional_assist_key(cm, core, expected):
    cm.cfg["ENABLE_CUSTOM_API"] = True
    excluded = {"vllm_omni"}
    assert tts_client.get_tts_worker(core, excluded_provider_keys=excluded) == (
        tts_client.qwen_realtime_tts_worker, expected, "qwen",
    )
    cm.cfg.update(ASSIST_API_KEY_QWEN=" ", ASSIST_API_KEY_QWEN_INTL=None)
    _, override, provider = tts_client.get_tts_worker(core, excluded_provider_keys=excluded)
    assert override == ""
    assert tts_client.resolve_tts_api_key(provider, override, {"api_key": "wrong-key"}) == ""


@pytest.mark.parametrize("core,expected", [("openai", None), ("grok", "")])
def test_core_key_reread_distinguishes_missing_key_from_no_override(cm, monkeypatch, core, expected):
    reads = iter([cm.cfg, {}])
    monkeypatch.setattr(cm, "get_core_config", lambda: next(reads))
    _, override, provider = tts_client.get_tts_worker(core, True, "free-preset")
    assert (override, provider) == (expected, core)


@pytest.mark.parametrize("core", ["openai", "grok"])
def test_core_key_reread_error_is_not_swallowed(cm, monkeypatch, core):
    def read_core():
        if not cm.cfg:
            raise LookupError("config unavailable")
        cfg, cm.cfg = cm.cfg, {}
        return cfg

    monkeypatch.setattr(cm, "get_core_config", read_core)
    with pytest.raises(LookupError, match="config unavailable"):
        tts_client.get_tts_worker(core, True, "free-preset")


@pytest.mark.parametrize("voice,metadata,cross_slot,uses_grok", [
    ("a1bc2345", {}, set(), True),
    ("a1bc2345", {"a1bc2345": {"provider": "legacy"}}, set(), False),
    ("A1bc2345", {}, set(), False),
    ("male", {}, set(), True),
    ("male", {"leo": {"provider": "legacy"}}, set(), False),
    ("male", {}, {"leo"}, False),
])
def test_grok_custom_voice_respects_canonical_clone_collisions(cm, voice, metadata, cross_slot, uses_grok):
    cm.stored = metadata
    cm.cross_slot = cross_slot
    expected = (
        (tts_client.grok_streaming_tts_worker, "core-key", "grok")
        if uses_grok else (tts_client.cosyvoice_vc_tts_worker, "cosyvoice-key", "cosyvoice")
    )
    assert tts_client.get_tts_worker("grok", True, voice) == expected


@pytest.mark.parametrize("core", [["grok"], {"provider": "grok"}])
@pytest.mark.parametrize("voice", ["a1bc2345", "free-preset", ""])
def test_malformed_core_preserves_legacy_custom_voice_fallbacks(cm, core, voice):
    expected = (
        (tts_client.cosyvoice_vc_tts_worker, "cosyvoice-key", "cosyvoice")
        if voice == "a1bc2345" else (tts_client.dummy_tts_worker, None, None)
    )
    assert tts_client.get_tts_worker(core, True, voice) == expected


def test_native_voice_has_its_own_resolver_before_default(cm):
    assert tts_client.get_tts_worker("gemini", False, "Puck") == (
        tts_client.gemini_tts_worker, "core-key", "gemini",
    )
    assert tts_client.get_tts_worker("gemini", True, "Puck") == (
        tts_client.cosyvoice_vc_tts_worker, "cosyvoice-key", "cosyvoice",
    )


def test_disable_short_circuits_every_resolver(cm):
    cm.cfg.update(DISABLE_TTS=True, ENABLE_CUSTOM_API=True, GPTSOVITS_ENABLED=True)
    assert tts_client.get_tts_worker("grok", True, "a1bc2345") == (tts_client.dummy_tts_worker, None, None)
    assert (cm.raw_reads, cm.meta_reads) == ([], 0)


def test_excluding_every_provider_still_reads_metadata_once_before_presets(cm, monkeypatch):
    excluded = {entry.key for entry in provider_registry.all_providers()}
    cm.stored["a1bc2345"] = {"provider": "legacy"}

    def read_presets():
        assert cm.meta_reads == 1
        return {}

    monkeypatch.setattr(api_config_loader, "get_free_voices", read_presets)
    assert tts_client.get_tts_worker("grok", True, "a1bc2345", excluded_provider_keys=excluded) == (
        tts_client.cosyvoice_vc_tts_worker, "cosyvoice-key", "cosyvoice",
    )
    assert cm.meta_reads == 1


def test_new_core_default_routes_without_ui_or_catalog_registration(cm, monkeypatch):
    monkeypatch.setattr(provider_registry, "_DEFAULT_CORE_WORKERS", {})
    provider_registry.register_default_core_worker("future", provider_registry.DefaultCoreWorker(
        "engine", lambda: tts_client.step_realtime_tts_worker,
        resolve_key=lambda ctx, fallback: ctx.core_config["CORE_API_KEY"] if fallback else None,
        accepts_unstored_voice=lambda ctx: ctx.voice_id == "remote",
    ))
    assert tts_client.get_tts_worker("future", True, "remote", excluded_provider_keys={"custom"}) == (
        tts_client.step_realtime_tts_worker, "core-key", "engine",
    )
    assert tts_client.get_tts_worker("future", True, "other")[2] == "cosyvoice"
    assert provider_registry.selected_provider_key({"CORE_API_TYPE": "future"}, cm) is None
    assert not any(row["key"] == "future" for row in provider_registry.ui_metadata())
