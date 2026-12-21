"""Speech-recognition slot: config resolution, routing, requests and tooling."""

from __future__ import annotations

import asyncio
import base64
import io
import wave
from functools import partial
from typing import Any

import httpx2 as httpx
import pytest

import main_logic.asr_client as asr_client
from main_logic.asr_client import offline
from main_logic.asr_client._infra import AsrSessionConfig, _AsrWorkerEvent, _AsrWorkerRequest
from main_logic.asr_client._registry_meta import ASR_PROVIDER_REGISTRY, AsrProviderAvailability
from main_logic.asr_client.provider_policy import resolve_provider_policy
from main_logic.asr_client.slot import (
    ASR_SLOT_PROVIDER_KEYS,
    ASR_SLOT_ROUTES,
    AsrSlotEndpoint,
    custom_asr_models_base_url,
    is_asr_model_candidate,
    normalize_custom_asr_url,
    resolve_asr_slot,
)
from main_logic.asr_client.workers import slot_request
from main_logic.asr_client.workers._shared import AsrRequestFailure
from main_routers.config_router import asr_connectivity, model_catalog


# --------------------------------------------------------------------------
# Fakes


class _FakeResponse:
    def __init__(self, payload: Any, *, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.request = httpx.Request("POST", "https://provider.invalid/")

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "rejected",
                request=self.request,
                response=httpx.Response(self.status_code, request=self.request),
            )

    def json(self) -> Any:
        return self._payload


class _FakeHttpClient:
    def __init__(self, *outcomes: Any) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    async def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append({"url": url, **kwargs})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def aclose(self) -> None:
        self.closed = True


def _slot_config(**fields: Any) -> dict[str, Any]:
    return {"ENABLE_CUSTOM_API": True, **fields}


def _custom_endpoint(**overrides: Any) -> AsrSlotEndpoint:
    values: dict[str, Any] = {
        "vendor": "custom",
        "transport": "request",
        "provider_key": "custom",
        "protocol": "openai_multipart",
        "url": "http://lan-box:8081/v1/audio/transcriptions",
        "model": "gigaam-v3",
        "api_key": "",
    }
    values.update(overrides)
    return AsrSlotEndpoint(**values)


def _qwen_endpoint() -> AsrSlotEndpoint:
    return AsrSlotEndpoint(
        vendor="qwen",
        transport="request",
        provider_key="qwen_request",
        protocol="qwen_chat",
        url="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        model="qwen3-asr-flash",
        api_key="qwen-secret",
    )


@pytest.fixture
def core_config(monkeypatch):
    for name in ("ASR_PROVIDER", "ASR_USER_REGION", "SONIOX_API_KEY", "SONIOX_REGION"):
        monkeypatch.delenv(name, raising=False)
    config: dict[str, Any] = {}
    monkeypatch.setattr(asr_client, "_read_core_config", lambda: dict(config))
    return config


# --------------------------------------------------------------------------
# URL normalization and model filtering


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("http://lan-box:8081", "http://lan-box:8081/v1/audio/transcriptions"),
        ("http://lan-box:8081/", "http://lan-box:8081/v1/audio/transcriptions"),
        ("http://lan-box:8081/v1", "http://lan-box:8081/v1/audio/transcriptions"),
        ("http://lan-box:8081/v1/", "http://lan-box:8081/v1/audio/transcriptions"),
        ("https://asr.example/api/v2", "https://asr.example/api/v2/audio/transcriptions"),
        (
            " https://asr.example/v1/audio/transcriptions ",
            "https://asr.example/v1/audio/transcriptions",
        ),
        ("", ""),
        ("lan-box:8081", ""),
        ("ftp://lan-box/v1", ""),
        ("ws://lan-box:8081/v1", ""),
        ("http://localhost:8081", "http://localhost:8081/v1/audio/transcriptions"),
        ("http://[::1]:8081", "http://[::1]:8081/v1/audio/transcriptions"),
        ("https://asr.example/v1?tenant=a", "https://asr.example/v1/audio/transcriptions?tenant=a"),
        # A URL must name a host and, if it has a port, a valid one.
        ("http://:8081", ""),
        ("http://user@:8081", ""),
        ("http:///v1", ""),
        ("http://lan-box:0", ""),
        ("http://lan-box:99999", ""),
        # ASCII control characters pass urlsplit() but fail at request time.
        ("http://lan-box:8081/v1\x00", ""),
        ("http://lan-box:8081/v\x7f1", ""),
        ("http://lan-box:abc", ""),
        ("http://[::1", ""),
        ("http://lan box:8081", ""),
        # httpx cannot build an out-of-range IPv4 host, so it is refused here.
        ("http://256.1.1.1:8081", ""),
        ("http://192.168.1.5:8081", "http://192.168.1.5:8081/v1/audio/transcriptions"),
    ],
)
def test_custom_url_accepts_base_or_full_path(raw, expected) -> None:
    assert normalize_custom_asr_url(raw) == expected


def test_models_base_url_strips_the_transcription_path() -> None:
    assert custom_asr_models_base_url("http://lan-box:8081") == "http://lan-box:8081/v1"
    assert (
        custom_asr_models_base_url("https://asr.example/v1/audio/transcriptions")
        == "https://asr.example/v1"
    )
    assert custom_asr_models_base_url("not a url") == ""


@pytest.mark.parametrize(
    ("vendor", "model_id", "expected"),
    [
        ("qwen", "qwen3-asr-flash", True),
        ("qwen", "qwen3-asr-flash-2026-02-10", True),
        ("qwen", "qwen3-asr-flash-realtime", False),
        ("qwen", "qwen-plus", False),
        # Listed by DashScope, but compatible mode answers 400 "format is
        # empty": they need the native API, so the slot must not offer them.
        ("qwen", "qwen-audio-3.0-asr-flash", False),
        ("qwen", "fun-asr-flash-2026-06-15", False),
        ("qwen", "qwen3-asr-flash-filetrans", False),
        ("qwen_intl", "qwen-audio-3.0-asr-flash", False),
        ("openai", "gpt-4o-transcribe", True),
        ("openai", "whisper-1", True),
        ("openai", "gpt-realtime", False),
        ("openai", "gpt-4o-mini-tts", False),
        ("glm", "glm-asr-2512", True),
        ("glm", "glm-4.6", False),
        ("grok", "grok-voice-transcribe-2.0", True),
        ("gemini", "gemini-3.1-flash-lite", True),
        ("gemini", "gemini-embedding-001", False),
        ("gemini", "gemini-2.5-flash-live", False),
        # Live API only, although the id says neither "live" nor "realtime".
        ("gemini", "gemini-2.5-flash-native-audio-preview-12-2025", False),
        # A custom server's list is never filtered, so nothing is a "candidate".
        ("custom", "gigaam-v3", False),
        ("unknown", "whisper-1", False),
    ],
)
def test_model_candidates_exclude_streaming_and_non_asr_models(vendor, model_id, expected) -> None:
    assert is_asr_model_candidate(vendor, model_id) is expected


def test_every_vendor_default_model_passes_its_own_filter() -> None:
    from main_logic.asr_client.slot import ASR_SLOT_VENDORS

    for spec in ASR_SLOT_VENDORS.values():
        if spec.filters_models:
            assert is_asr_model_candidate(spec.vendor, spec.default_model), spec.vendor
        else:
            assert spec.vendor == "custom"


# --------------------------------------------------------------------------
# Slot resolution


@pytest.mark.parametrize(
    "config",
    [
        {},
        {"ENABLE_CUSTOM_API": False, "asrModelProvider": "custom", "asrModelUrl": "http://h"},
        _slot_config(),
        _slot_config(asrModelProvider="follow_core"),
    ],
)
def test_slot_is_unset_only_when_off_or_following_the_core(config) -> None:
    assert resolve_asr_slot(config) is None


@pytest.mark.parametrize(
    ("config", "provider_key"),
    [
        (_slot_config(asrModelProvider="deepseek"), "custom"),
        (_slot_config(asrModelProvider="custom", asrModelUrl=""), "custom"),
        (_slot_config(asrModelProvider="custom", asrModelUrl="192.168.1.5:8081"), "custom"),
        (_slot_config(asrModelProvider="glm", asrModelTransport="stream"), "glm_request"),
    ],
)
def test_a_chosen_slot_that_cannot_run_is_misconfigured_not_unset(config, provider_key) -> None:
    # "Configured but unusable" must never read as "no slot": that would send
    # the audio to the Core's provider behind the user's back.
    endpoint = resolve_asr_slot(config)
    assert endpoint is not None
    assert endpoint.availability is AsrProviderAvailability.MISCONFIGURED
    assert endpoint.provider_key == provider_key
    assert endpoint.provider_key in ASR_PROVIDER_REGISTRY


def test_custom_slot_resolves_with_optional_key() -> None:
    endpoint = resolve_asr_slot(
        _slot_config(
            asrModelProvider="custom",
            asrModelUrl="http://lan-box:8081/v1",
            asrModelId="gigaam-v3",
        )
    )
    assert endpoint is not None
    assert endpoint.provider_key == "custom"
    assert endpoint.url == "http://lan-box:8081/v1/audio/transcriptions"
    assert endpoint.model == "gigaam-v3"
    assert endpoint.api_key == ""
    assert endpoint.availability is AsrProviderAvailability.IMPLEMENTED


def test_vendor_slot_reads_its_key_book_entry_and_default_model() -> None:
    endpoint = resolve_asr_slot(
        _slot_config(asrModelProvider="qwen_intl", ASR_MODEL_API_KEY="intl-key")
    )
    assert endpoint is not None
    assert endpoint.provider_key == "qwen_request"
    assert endpoint.url.startswith("https://dashscope-intl.aliyuncs.com/")
    assert endpoint.model == "qwen3-asr-flash"
    assert endpoint.api_key == "intl-key"


def test_vendor_slot_ignores_the_derived_assist_keys() -> None:
    # ASSIST_API_KEY_* may hold another vendor's coreApiKey; only the
    # snapshot's ASR_MODEL_API_KEY counts.
    endpoint = resolve_asr_slot(
        _slot_config(asrModelProvider="glm", ASSIST_API_KEY_GLM="borrowed-core-key")
    )
    assert endpoint is not None
    assert endpoint.api_key == ""
    assert endpoint.availability is AsrProviderAvailability.MISSING_CREDENTIALS


def _write_core_config(cm, data: dict) -> None:
    import json

    with open(str(cm.get_runtime_config_path("core_config.json")), "w", encoding="utf-8") as f:
        json.dump(data, f)
    cm._core_config_cache = None


@pytest.fixture
def config_manager(clean_user_data_dir):
    # The manager and its config directory are shared by the whole session:
    # put core_config.json back as it was, so a damaged or missing file one
    # test leaves behind cannot change what a later test reads.
    from utils.config_manager import get_config_manager, read_cache

    cm = get_config_manager("N.E.K.O")
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    path = cm.config_dir / "core_config.json"
    saved = path.read_bytes() if path.exists() else None
    try:
        yield cm
    finally:
        if saved is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(saved)
        cm._core_config_cache = None
        read_cache.invalidate()


_VENDOR_KEY_CASES = [
    # Assist provider is qwen but its Key Book entry is empty: the chat
    # layer borrows the OpenAI coreApiKey, the ASR slot must not.
    ({"coreApi": "openai", "assistApi": "qwen", "coreApiKey": "sk-openai"}, ""),
    ({"coreApi": "openai", "coreApiKey": "sk-openai", "assistApiKeyQwen": "sk-qwen"}, "sk-qwen"),
    # The Core itself is the selected vendor: its key is that vendor's key.
    ({"coreApi": "qwen", "coreApiKey": "sk-core-qwen"}, "sk-core-qwen"),
    # An older config without coreApi runs on the default Core (qwen).
    ({"coreApiKey": "sk-core-default"}, "sk-core-default"),
    ({"coreApiKey": "free-access"}, ""),
]


@pytest.mark.parametrize(("saved", "expected"), _VENDOR_KEY_CASES)
def test_snapshot_vendor_slot_key_is_scoped_to_the_vendor(config_manager, saved, expected) -> None:
    _write_core_config(
        config_manager,
        {"enableCustomApi": True, "asrModelProvider": "qwen", **saved},
    )
    snapshot = config_manager.get_core_config()
    assert snapshot["ASR_MODEL_API_KEY"] == expected
    endpoint = resolve_asr_slot(snapshot)
    assert endpoint is not None
    assert endpoint.api_key == expected


@pytest.mark.parametrize(("saved", "expected"), _VENDOR_KEY_CASES)
def test_connectivity_test_finds_the_key_the_running_slot_sends(saved, expected) -> None:
    # The test's "saved key" (the mask) and the running slot read one rule:
    # a test that passes means the slot finds the same key, and a test that
    # asks for a key means the slot would have none.
    from utils.api_config_loader import get_config as get_api_config

    request = asr_connectivity.AsrConnectivityTestRequest(
        provider_key="qwen", api_key="__NEKO_SECRET_MASKED__"
    )
    outcome = asr_connectivity._resolve_test_endpoint(
        request, {"asrModelProvider": "qwen", **saved}, get_api_config()
    )
    if expected:
        assert isinstance(outcome, AsrSlotEndpoint)
        assert outcome.api_key == expected
    else:
        assert outcome["error_code"] == "key_required"


def test_every_slot_route_is_a_non_streaming_registry_key() -> None:
    assert set(ASR_SLOT_ROUTES.values()) == ASR_SLOT_PROVIDER_KEYS
    for provider_key in ASR_SLOT_PROVIDER_KEYS:
        meta = ASR_PROVIDER_REGISTRY[provider_key]
        assert meta.category == "segmented_request", provider_key
        assert meta.supported_endpointing_modes == {"manual"}, provider_key
        assert meta.user_selectable is False, provider_key
        assert meta.offline.mode == "request", provider_key
        policy = resolve_provider_policy(provider_key, "manual")
        assert policy.transport == "segmented"
        assert policy.smart_turn_required is True
        # The watchdog must outlast the worker's own request timeout.
        assert policy.provider_final_timeout_ms > meta.offline.request_timeout_ms


# --------------------------------------------------------------------------
# Realtime selection


def test_slot_overrides_the_free_core(core_config) -> None:
    core_config.update(_slot_config(asrModelProvider="custom", asrModelUrl="http://lan-box:8081"))
    selection = asr_client._resolve_asr_selection("free")
    assert selection.provider_key == "custom"
    assert selection.endpointing_mode == "manual"
    assert selection.availability is AsrProviderAvailability.IMPLEMENTED
    assert isinstance(selection._worker_fn, partial)
    assert selection._worker_fn.keywords["endpoint"].url == (
        "http://lan-box:8081/v1/audio/transcriptions"
    )


def test_slot_wins_over_local_preference_and_core_route(core_config) -> None:
    core_config.update(
        _slot_config(asrModelProvider="glm", ASR_MODEL_API_KEY="glm-key", ASSIST_API_KEY_QWEN="q")
    )
    selection = asr_client._resolve_asr_selection("qwen", provider_preference="faster_whisper")
    assert selection.provider_key == "glm_request"
    assert selection._api_key == "glm-key"


def test_vendor_slot_without_key_fails_closed_instead_of_following_the_core(core_config) -> None:
    core_config.update(_slot_config(asrModelProvider="openai", ASSIST_API_KEY_QWEN="q"))
    selection = asr_client._resolve_asr_selection("qwen")
    assert selection.provider_key == "openai_request"
    assert selection.availability is AsrProviderAvailability.MISSING_CREDENTIALS


def test_unset_slot_keeps_the_core_route(core_config) -> None:
    core_config.update(_slot_config(asrModelProvider="follow_core", ASSIST_API_KEY_QWEN="q"))
    assert asr_client._resolve_asr_selection("qwen").provider_key == "qwen"


# --------------------------------------------------------------------------
# Unreadable core config: the slot is unknown, so no audio may leave this
# machine. These pin the rule for every Core and every entry point.


def _broken_read() -> dict:
    raise asr_client.AsrConfigUnreadable("ASR_INVALID_CONFIG: core config unreadable")


def test_only_faster_whisper_is_declared_local() -> None:
    # Adding a local provider must be a deliberate, reviewed change.
    local = {key for key, meta in ASR_PROVIDER_REGISTRY.items() if meta.runs_locally}
    assert local == {"faster_whisper"}


@pytest.mark.parametrize("core_type", sorted(asr_client._CORE_ASR_ROUTES))
@pytest.mark.parametrize("preference", [None, "faster_whisper"])
def test_unreadable_config_never_selects_a_remote_route(monkeypatch, core_type, preference) -> None:
    for name in ("ASR_PROVIDER", "ASR_USER_REGION", "SONIOX_API_KEY", "SONIOX_REGION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(asr_client, "_read_core_config", _broken_read)

    try:
        selection = asr_client._resolve_asr_selection(core_type, provider_preference=preference)
    except asr_client.AsrConfigUnreadable:
        pass
    else:
        assert ASR_PROVIDER_REGISTRY[selection.provider_key].runs_locally, selection.provider_key

    try:
        transcriber = offline.resolve_offline_transcriber(core_type, provider_preference=preference)
    except offline.AsrOfflineError as exc:
        assert exc.code in {"ASR_INVALID_CONFIG", "ASR_DEPENDENCY_MISSING"}, exc.code
    else:
        assert ASR_PROVIDER_REGISTRY[transcriber.provider_key].runs_locally

    with pytest.raises(asr_client.AsrConfigUnreadable):
        asr_client.get_asr_slot_override()


def test_unreadable_config_still_allows_the_local_preference(monkeypatch) -> None:
    monkeypatch.delenv("ASR_PROVIDER", raising=False)
    monkeypatch.setattr(asr_client, "_read_core_config", _broken_read)
    selection = asr_client._resolve_asr_selection("qwen", provider_preference="faster_whisper")
    assert selection.provider_key == "faster_whisper"
    with pytest.raises(asr_client.AsrConfigUnreadable):
        asr_client._resolve_asr_selection("qwen")


def test_asr_client_reads_the_core_config_only_through_the_strict_reader() -> None:
    # Any other reader would reintroduce a path where "could not read" looks
    # like "no slot".
    import ast
    from pathlib import Path

    package = Path(asr_client.__file__).parent
    offenders = []
    strict_reads = []
    for path in package.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(func):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"get_core_config", "aget_core_config"}
                ):
                    continue
                if func.name != "_read_core_config":
                    offenders.append(f"{path.name}:{func.name}")
                    continue
                # The reader itself must be the strict, single read: a plain
                # read (or a check plus a second read) turns a failure into
                # the defaults, where the slot is off.
                strict_reads.append(
                    any(
                        kw.arg == "strict"
                        and isinstance(kw.value, ast.Constant)
                        and kw.value.value is True
                        for kw in node.keywords
                    )
                )
    assert offenders == []
    assert strict_reads == [True]
    assert not hasattr(asr_client, "_load_core_config")


def test_strict_reader_reads_the_file_once(config_manager, monkeypatch) -> None:
    # A check followed by a second read could pass the check and then come
    # back with defaults from the second read (Windows sharing violation
    # during a save): one read is the whole decision.
    _write_core_config(config_manager, {"enableCustomApi": True})
    reads = []
    cls = type(config_manager)
    original_file_read = cls._read_core_config_file
    original_json_read = cls.load_json_config

    def counting_file_read(self, **kwargs):
        reads.append("snapshot")
        return original_file_read(self, **kwargs)

    def counting_json_read(self, filename, *args, **kwargs):
        if filename == "core_config.json":
            reads.append("raw")
        return original_json_read(self, filename, *args, **kwargs)

    monkeypatch.setattr(cls, "_read_core_config_file", counting_file_read)
    monkeypatch.setattr(cls, "load_json_config", counting_json_read)
    asr_client._read_core_config()
    assert reads == ["snapshot"]


def test_strict_reader_raises_when_the_read_itself_fails(config_manager, monkeypatch) -> None:
    # The failure Codex/CodeRabbit traced: the file is fine, the read fails
    # (PermissionError from a concurrent os.replace). Strict raises; the plain
    # read other callers use still logs and returns the defaults.
    _write_core_config(config_manager, {
        "enableCustomApi": True, "asrModelProvider": "custom", "asrModelUrl": "http://lan-box:8081",
    })

    def failing_read(self, **_kwargs):
        raise PermissionError("sharing violation")

    monkeypatch.setattr(type(config_manager), "_read_core_config_file", failing_read)
    with pytest.raises(asr_client.AsrConfigUnreadable):
        asr_client._read_core_config()
    assert config_manager.get_core_config()["ENABLE_CUSTOM_API"] is False
    with pytest.raises(asr_client.AsrConfigUnreadable):
        asr_client.get_asr_slot_override()


def test_strict_reader_retries_a_passing_sharing_lock_once(config_manager, monkeypatch) -> None:
    # Windows: an antivirus scan or an editor can hold the file for a moment.
    # Failing closed on that would stop the microphone even with no slot, so
    # one short retry reads the file once it is free again.
    _write_core_config(config_manager, {
        "enableCustomApi": True, "asrModelProvider": "custom", "asrModelUrl": "http://lan-box:8081",
    })
    monkeypatch.setattr(asr_client, "_CORE_CONFIG_READ_RETRY_DELAY_S", 0)
    original = type(config_manager)._read_core_config_file
    attempts = []

    def locked_once(self, **kwargs):
        attempts.append("read")
        if len(attempts) == 1:
            raise PermissionError("sharing violation")
        return original(self, **kwargs)

    monkeypatch.setattr(type(config_manager), "_read_core_config_file", locked_once)
    config = asr_client._read_core_config()
    assert attempts == ["read", "read"]
    assert config["asrModelUrl"] == "http://lan-box:8081"


@pytest.mark.parametrize("failure, expected_attempts", [
    (PermissionError("still locked"), 2),
    (ValueError("damaged json"), 1),  # a damaged file will not mend itself
])
def test_strict_reader_stops_retrying_and_fails_closed(
    config_manager, monkeypatch, failure, expected_attempts
) -> None:
    _write_core_config(config_manager, {"enableCustomApi": True})
    monkeypatch.setattr(asr_client, "_CORE_CONFIG_READ_RETRY_DELAY_S", 0)
    attempts = []

    def failing_read(self, **_kwargs):
        attempts.append("read")
        raise failure

    monkeypatch.setattr(type(config_manager), "_read_core_config_file", failing_read)
    with pytest.raises(asr_client.AsrConfigUnreadable):
        asr_client._read_core_config()
    assert len(attempts) == expected_attempts


def test_strict_read_holds_the_update_lock_only_for_the_file_read(
    config_manager, monkeypatch
) -> None:
    from utils.config_manager.json_update import json_config_lock

    _write_core_config(config_manager, {"enableCustomApi": True})
    lock = json_config_lock("core_config.json")
    held_during_read = []
    original = type(config_manager)._read_core_config_file

    def observing_read(self, **kwargs):
        held_during_read.append(lock.locked())
        return original(self, **kwargs)

    monkeypatch.setattr(type(config_manager), "_read_core_config_file", observing_read)
    asr_client._read_core_config()
    assert held_during_read == [True]
    assert not lock.locked()


def test_strict_read_inside_a_core_config_mutator_fails_closed_not_deadlocks(
    config_manager,
) -> None:
    from utils.config_manager.json_update import update_json_config

    _write_core_config(config_manager, {"enableCustomApi": True})
    outcome = []

    def mutator(_doc):
        try:
            asr_client._read_core_config()
        except asr_client.AsrConfigUnreadable:
            outcome.append("unreadable")

    update_json_config(config_manager, "core_config.json", mutator)
    assert outcome == ["unreadable"]


def test_strict_read_asks_the_file_not_a_cached_copy(config_manager, monkeypatch) -> None:
    # The read cache answers from memory for a while, then compares only the
    # file's metadata: a file that became unreadable without changing them is
    # still served. Strict is about the file as it is now; plain reads keep
    # the cache.
    import builtins
    import os

    from utils.config_manager import read_cache

    monkeypatch.setenv("NEKO_CONFIG_READ_CACHE", "1")
    _write_core_config(config_manager, {
        "enableCustomApi": True, "asrModelProvider": "custom", "asrModelUrl": "http://lan-box:8081",
    })
    read_cache.invalidate()
    assert config_manager.get_core_config()["ENABLE_CUSTOM_API"] is True  # now cached

    config_path = os.path.normcase(str(config_manager.get_config_path("core_config.json")))
    real_open = builtins.open

    def open_refusing_core_config(file, *args, **kwargs):
        if isinstance(file, (str, os.PathLike)) and os.path.normcase(os.fspath(file)) == config_path:
            raise PermissionError("read access revoked")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", open_refusing_core_config)
    assert config_manager.get_core_config()["ENABLE_CUSTOM_API"] is True
    with pytest.raises(asr_client.AsrConfigUnreadable):
        asr_client._read_core_config()
    with pytest.raises(asr_client.AsrConfigUnreadable):
        asr_client.get_asr_slot_override()


def test_resolver_decides_on_the_read_it_is_given(monkeypatch) -> None:
    # The realtime start reads once (slot decision) and hands that read to
    # the resolver: a second read that disagrees must not be consulted.
    for name in ("ASR_PROVIDER", "ASR_USER_REGION", "SONIOX_API_KEY", "SONIOX_REGION"):
        monkeypatch.delenv(name, raising=False)

    def second_read() -> dict:
        raise AssertionError("the resolver read the config again")

    monkeypatch.setattr(asr_client, "_read_core_config", second_read)
    slot_config = _slot_config(asrModelProvider="custom", asrModelUrl="http://lan-box:8081")
    read = asr_client.AsrConfigRead(
        config=slot_config, slot=asr_client._resolve_asr_slot(slot_config),
    )
    assert asr_client._resolve_asr_selection("free", asr_config=read).provider_key == "custom"
    # Unreadable at the start stays unreadable: only the local preference.
    unreadable = asr_client.AsrConfigRead(config=None)
    with pytest.raises(asr_client.AsrConfigUnreadable):
        asr_client._resolve_asr_selection("qwen", asr_config=unreadable)
    local = asr_client._resolve_asr_selection(
        "qwen", provider_preference="faster_whisper", asr_config=unreadable,
    )
    assert local.provider_key == "faster_whisper"


def test_offline_route_is_decided_on_one_read(core_config, monkeypatch) -> None:
    # No slot: the route falls through to the final resolver, which must
    # reuse the first read instead of reading again.
    reads = []

    def counting_read() -> dict:
        reads.append(1)
        return dict(core_config)

    core_config.update({"ASSIST_API_KEY_OPENAI": "sk-openai"})
    monkeypatch.setattr(asr_client, "_read_core_config", counting_read)
    # No try/except: failing before the route is chosen must fail the test,
    # not pass it with its single read.
    transcriber = offline.resolve_offline_transcriber("openai")
    assert transcriber._selection._slot_endpoint is None
    assert transcriber._api_key == "sk-openai"
    assert len(reads) == 1


def test_asr_config_read_never_shows_the_config_in_its_repr() -> None:
    read = asr_client.AsrConfigRead(config={"ASR_MODEL_API_KEY": "sk-secret"})
    assert "sk-secret" not in repr(read)


def test_a_slot_endpoint_never_shows_its_url_in_a_repr() -> None:
    # A custom URL may carry credentials; any object holding the endpoint
    # (the read, a mock call's arguments) must not print them.
    config = _slot_config(
        asrModelProvider="custom",
        asrModelUrl="http://user:url-pass@lan-box:8081/v1?token=url-token",
        ASR_MODEL_API_KEY="sk-secret",
    )
    endpoint = asr_client._resolve_asr_slot(config)
    assert endpoint is not None and "url-token" in endpoint.url
    read = asr_client.AsrConfigRead(config=config, slot=endpoint)
    for shown in (repr(endpoint), repr(read), repr(((), {"asr_config": read}))):
        for secret in ("url-pass", "url-token", "sk-secret"):
            assert secret not in shown
    # The URL the request is sent to is unchanged.
    assert endpoint.url == "http://user:url-pass@lan-box:8081/v1/audio/transcriptions?token=url-token"


@pytest.mark.parametrize(
    ("content", "unreadable"),
    [
        (None, False),  # no file: defaults are legitimate
        ('{"enableCustomApi": true}', False),
        ('{"enableCustomApi": tru', True),
        ("[1, 2]", True),
    ],
)
def test_strict_reader_rejects_a_damaged_file(config_manager, content, unreadable) -> None:
    path = config_manager.config_dir / "core_config.json"
    if content is None:
        path.unlink(missing_ok=True)
        project_copy = config_manager.project_config_dir / "core_config.json"
        if project_copy.exists():
            pytest.skip("a bundled core_config.json stands in for a missing file")
    else:
        path.write_text(content, encoding="utf-8")
    config_manager._core_config_cache = None
    if unreadable:
        # get_core_config alone hides the damage behind defaults...
        assert config_manager.get_core_config()["ENABLE_CUSTOM_API"] is False
        # ...the ASR reader must not.
        with pytest.raises(asr_client.AsrConfigUnreadable):
            asr_client._read_core_config()
    else:
        assert isinstance(asr_client._read_core_config(), dict)


async def _noop_async(*_args: Any) -> None:
    return None


def test_misconfigured_slot_fails_closed_on_the_free_core(core_config) -> None:
    core_config.update(_slot_config(asrModelProvider="custom", asrModelUrl="192.168.1.5:8081"))
    selection = asr_client._resolve_asr_selection("free")
    assert selection.provider_key == "custom"
    assert selection.availability is AsrProviderAvailability.MISCONFIGURED
    assert selection._worker_fn is None
    with pytest.raises(RuntimeError, match="ASR_INVALID_CONFIG"):
        asr_client._create_asr_session_from_selection(
            "free",
            selection=selection,
            on_input_transcript=_noop_async,
            on_connection_error=_noop_async,
        )


def test_get_asr_slot_override_propagates_read_failures(monkeypatch) -> None:
    # "Could not read" must stay distinguishable from "no slot".
    def broken() -> dict:
        raise RuntimeError("config unreadable")

    monkeypatch.setattr(asr_client, "_read_core_config", broken)
    with pytest.raises(RuntimeError, match="config unreadable"):
        asr_client.get_asr_slot_override()


# --------------------------------------------------------------------------
# Offline (voice messages)


def test_offline_uses_the_slot_on_the_free_core(core_config, monkeypatch) -> None:
    core_config.update(_slot_config(asrModelProvider="custom", asrModelUrl="http://lan-box:8081"))
    transcriber = offline.resolve_offline_transcriber("free")
    assert transcriber.provider_key == "custom"
    assert transcriber.spec.mode == "request"

    client = _FakeHttpClient(_FakeResponse({"text": " privet "}))
    monkeypatch.setattr(offline, "_create_http_client", lambda _timeout: client)
    pcm16 = (b"\x00\x30" + b"\x00\xd0") * 8_000  # 1 s, well above the silence gate
    text = asyncio.run(transcriber.transcribe(pcm16, language="ru-RU"))

    assert text == "privet"
    call = client.calls[0]
    assert call["url"] == "http://lan-box:8081/v1/audio/transcriptions"
    # No key configured: no Authorization header at all.
    assert call["headers"] == {}
    assert call["data"] == {"language": "ru"}


@pytest.mark.parametrize(
    "change",
    [
        {"asrModelUrl": "http://lan-box:9090"},  # fixed the address
        {"asrModelId": "gigaam-v3-ctc"},  # picked another model
    ],
)
def test_slot_fingerprint_follows_the_endpoint_not_just_the_key(core_config, change) -> None:
    # A 401/403 is about the key at that endpoint: fixing the URL or the model
    # with the same key is a new credential, not the rejected one.
    base = _slot_config(
        asrModelProvider="custom", asrModelUrl="http://lan-box:8081",
        asrModelId="gigaam-v3", ASR_MODEL_API_KEY="same-key",
    )
    core_config.update(base)
    before = offline.resolve_offline_transcriber("free").credential_fingerprint
    core_config.update(change)
    after = offline.resolve_offline_transcriber("free").credential_fingerprint
    assert before and after and before != after
    # Equivalent spellings of one endpoint are one credential.
    core_config.update(base, asrModelUrl="http://lan-box:8081/v1/")
    assert offline.resolve_offline_transcriber("free").credential_fingerprint == before


def test_non_slot_fingerprint_is_unchanged(core_config) -> None:
    # Routes without a slot keep the old digest, so their remembered
    # rejections mean exactly what they meant before.
    import hashlib

    core_config.update({"ASSIST_API_KEY_OPENAI": "sk-openai"})
    transcriber = offline.resolve_offline_transcriber("openai")
    assert transcriber._selection._slot_endpoint is None
    expected = hashlib.sha256(
        f"{transcriber.provider_key}:{transcriber._api_key}".encode()
    ).hexdigest()[:16]
    assert transcriber.credential_fingerprint == expected


def test_voice_messages_return_once_the_rejected_slot_url_is_fixed(
    core_config, monkeypatch
) -> None:
    from main_routers import audio_message_router

    monkeypatch.setattr(audio_message_router, "_REJECTED_CREDENTIALS", set())
    core_config.update(_slot_config(
        asrModelProvider="custom", asrModelUrl="http://proxy/wrong-path",
        ASR_MODEL_API_KEY="same-key",
    ))
    rejected = offline.resolve_offline_transcriber("free").credential_fingerprint
    audio_message_router._REJECTED_CREDENTIALS.add(rejected)
    assert audio_message_router._offline_status("free", None)["error_code"] == (
        "ASR_CREDENTIALS_REJECTED"
    )
    core_config.update(asrModelUrl="http://proxy/v1")
    assert audio_message_router._offline_status("free", None) == {
        "supported": True, "provider": "custom", "error_code": None,
    }


def test_offline_misconfigured_slot_reports_invalid_config(core_config) -> None:
    core_config.update(_slot_config(asrModelProvider="custom", asrModelUrl="lan-box:8081"))
    with pytest.raises(offline.AsrOfflineError) as caught:
        offline.resolve_offline_transcriber("free")
    assert caught.value.code == "ASR_INVALID_CONFIG"


def test_offline_vendor_slot_without_key_reports_missing_credentials(core_config) -> None:
    core_config.update(_slot_config(asrModelProvider="gemini"))
    with pytest.raises(offline.AsrOfflineError) as caught:
        offline.resolve_offline_transcriber("free")
    assert caught.value.code == "ASR_CREDENTIALS_MISSING"


# --------------------------------------------------------------------------
# Requests


async def test_custom_request_sends_model_language_and_bearer_key() -> None:
    client = _FakeHttpClient(_FakeResponse({"text": "hello"}))
    endpoint = _custom_endpoint(api_key="lan-key")
    text = await slot_request.request_slot_transcript(
        client, endpoint, "lan-key", b"RIFF", language="en-US"
    )
    assert text == "hello"
    call = client.calls[0]
    assert call["headers"] == {"Authorization": "Bearer lan-key"}
    assert call["data"] == {"model": "gigaam-v3", "language": "en"}
    assert call["files"]["file"][0] == "audio.wav"


async def test_custom_request_rejects_a_non_json_transcript() -> None:
    client = _FakeHttpClient(_FakeResponse(["not", "a", "transcript"]))
    with pytest.raises(AsrRequestFailure) as caught:
        await slot_request.request_slot_transcript(client, _custom_endpoint(), "", b"RIFF")
    assert caught.value.code == "ASR_CUSTOM_PROTOCOL_ERROR"
    assert caught.value.kind == "invalid_response"


async def test_qwen_request_posts_input_audio_and_reads_the_message() -> None:
    client = _FakeHttpClient(
        _FakeResponse({"choices": [{"message": {"content": " 你好 "}}]})
    )
    text = await slot_request.request_slot_transcript(
        client, _qwen_endpoint(), "qwen-secret", b"RIFFwav", language="zh-CN"
    )
    assert text == "你好"
    call = client.calls[0]
    assert call["url"].endswith("/compatible-mode/v1/chat/completions")
    assert call["headers"] == {"Authorization": "Bearer qwen-secret"}
    body = call["json"]
    assert body["model"] == "qwen3-asr-flash"
    assert body["stream"] is False
    assert body["asr_options"] == {"enable_itn": False, "language": "zh"}
    part = body["messages"][0]["content"][0]
    assert part["type"] == "input_audio"
    assert part["input_audio"]["data"] == (
        "data:audio/wav;base64," + base64.b64encode(b"RIFFwav").decode("ascii")
    )


async def test_qwen_request_omits_an_unsupported_language_hint() -> None:
    client = _FakeHttpClient(_FakeResponse({"choices": [{"message": {"content": "x"}}]}))
    await slot_request.request_slot_transcript(
        client, _qwen_endpoint(), "k", b"RIFF", language="tlh"
    )
    assert client.calls[0]["json"]["asr_options"] == {"enable_itn": False}


@pytest.mark.parametrize(
    ("status", "code", "kind"),
    [
        (401, "ASR_CREDENTIALS_REJECTED", "auth"),
        (429, "ASR_QWEN_REQUEST_ERROR", "rate_limited"),
        (400, "ASR_QWEN_REQUEST_ERROR", "rejected"),
        (500, "ASR_QWEN_REQUEST_ERROR", "server_error"),
        (503, "ASR_QWEN_REQUEST_ERROR", "rate_limited"),
    ],
)
async def test_qwen_request_classifies_http_failures(status, code, kind) -> None:
    client = _FakeHttpClient(_FakeResponse({}, status_code=status))
    with pytest.raises(AsrRequestFailure) as caught:
        await slot_request.request_slot_transcript(client, _qwen_endpoint(), "k", b"RIFF")
    assert (caught.value.code, caught.value.kind) == (code, kind)


async def test_qwen_request_reads_the_dashscope_list_shape() -> None:
    content = [{"text": " 你"}, {"text": "好 "}]
    client = _FakeHttpClient(_FakeResponse({"choices": [{"message": {"content": content}}]}))
    text = await slot_request.request_slot_transcript(client, _qwen_endpoint(), "k", b"RIFF")
    assert text == "你好"


@pytest.mark.parametrize("content", ["", [], [{"text": "  "}]])
async def test_qwen_request_reads_an_empty_transcript_in_either_shape(content) -> None:
    # Silence: no text is a result, not a protocol error that stops the worker.
    client = _FakeHttpClient(_FakeResponse({"choices": [{"message": {"content": content}}]}))
    assert await slot_request.request_slot_transcript(client, _qwen_endpoint(), "k", b"RIFF") == ""


@pytest.mark.parametrize(
    "content",
    [
        [{"text": {"unexpected": True}}],  # not text: must not become "{...}"
        [{}],  # no text: not an empty transcript
        [{"text": "x"}, {}],  # one part without text spoils the list
        ["plain"],
        {"text": "x"},
        None,
        7,
    ],
)
async def test_qwen_request_rejects_a_transcript_of_the_wrong_type(content) -> None:
    client = _FakeHttpClient(_FakeResponse({"choices": [{"message": {"content": content}}]}))
    with pytest.raises(AsrRequestFailure) as caught:
        await slot_request.request_slot_transcript(client, _qwen_endpoint(), "k", b"RIFF")
    assert caught.value.kind == "invalid_response"


async def test_qwen_request_rejects_a_missing_message() -> None:
    client = _FakeHttpClient(_FakeResponse({"choices": []}))
    with pytest.raises(AsrRequestFailure) as caught:
        await slot_request.request_slot_transcript(client, _qwen_endpoint(), "k", b"RIFF")
    assert caught.value.code == "ASR_QWEN_REQUEST_PROTOCOL_ERROR"


# --------------------------------------------------------------------------
# Realtime worker


async def _next_event(queue: asyncio.Queue[_AsrWorkerEvent], kind: str) -> _AsrWorkerEvent:
    while True:
        event = await asyncio.wait_for(queue.get(), 1)
        if event.kind == kind:
            return event


async def test_worker_posts_one_wav_per_commit_and_emits_one_final() -> None:
    client = _FakeHttpClient(_FakeResponse({"text": "privet"}))
    requests: asyncio.Queue[_AsrWorkerRequest] = asyncio.Queue()
    responses: asyncio.Queue[_AsrWorkerEvent] = asyncio.Queue()
    task = asyncio.create_task(
        slot_request.slot_request_asr_worker(
            requests,
            responses,
            "",
            AsrSessionConfig(language="ru"),
            endpoint=_custom_endpoint(),
            client_factory=lambda endpoint, key: client,
        )
    )
    try:
        await _next_event(responses, "ready")
        pcm = b"\x01\x02" * 320
        key = {"generation": 0, "buffer_epoch": 0, "utterance_id": 1}
        await requests.put(_AsrWorkerRequest(kind="audio", audio=pcm, **key))
        await requests.put(_AsrWorkerRequest(kind="commit", **key))
        final = await _next_event(responses, "final")
        assert final.text == "privet"

        await requests.put(_AsrWorkerRequest(kind="commit", **key))
        await asyncio.wait_for(requests.join(), 1)
        await asyncio.sleep(0)
        assert len(client.calls) == 1
        call = client.calls[0]
        assert call["data"] == {"model": "gigaam-v3", "language": "ru"}
        with wave.open(io.BytesIO(call["files"]["file"][1]), "rb") as wav_file:
            assert wav_file.getframerate() == 16_000
            assert wav_file.readframes(wav_file.getnframes()) == pcm

        await requests.put(_AsrWorkerRequest(kind="shutdown", generation=0))
        # Everything after the first final, up to closing: a repeated commit
        # must not re-send the last final (one request is not enough to show
        # that, since a re-sent final needs no request).
        later = []
        while not later or later[-1].kind != "closed":
            later.append(await asyncio.wait_for(responses.get(), 1))
        assert [event.kind for event in later].count("final") == 0
        await asyncio.wait_for(task, 1)
        assert client.closed is True
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_worker_reports_a_request_failure_and_stops() -> None:
    client = _FakeHttpClient(_FakeResponse({}, status_code=503))
    requests: asyncio.Queue[_AsrWorkerRequest] = asyncio.Queue()
    responses: asyncio.Queue[_AsrWorkerEvent] = asyncio.Queue()
    task = asyncio.create_task(
        slot_request.slot_request_asr_worker(
            requests,
            responses,
            "",
            AsrSessionConfig(),
            endpoint=_custom_endpoint(),
            client_factory=lambda endpoint, key: client,
        )
    )
    try:
        await _next_event(responses, "ready")
        key = {"generation": 0, "buffer_epoch": 0, "utterance_id": 1}
        await requests.put(_AsrWorkerRequest(kind="audio", audio=b"\x01\x02" * 320, **key))
        await requests.put(_AsrWorkerRequest(kind="commit", **key))
        error = await _next_event(responses, "error")
        assert error.error_code == "ASR_CUSTOM_ERROR"
        await _next_event(responses, "closed")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_vendor_worker_without_key_fails_before_any_request() -> None:
    created: list[Any] = []
    requests: asyncio.Queue[_AsrWorkerRequest] = asyncio.Queue()
    responses: asyncio.Queue[_AsrWorkerEvent] = asyncio.Queue()
    await slot_request.slot_request_asr_worker(
        requests,
        responses,
        "",
        AsrSessionConfig(),
        endpoint=_qwen_endpoint(),
        client_factory=lambda endpoint, key: created.append(key),
    )
    error = await _next_event(responses, "error")
    assert error.error_code == "ASR_CREDENTIALS_MISSING"
    assert created == []


# --------------------------------------------------------------------------
# Settings tooling


def test_model_list_tags_asr_models_first() -> None:
    result = model_catalog._tag_asr_models(
        {
            "success": True,
            "models": [
                {"id": "qwen-plus"},
                {"id": "qwen3-asr-flash-realtime"},
                {"id": "qwen3-asr-flash"},
            ],
        },
        "qwen",
    )
    assert [entry["id"] for entry in result["models"]] == [
        "qwen3-asr-flash",
        "qwen-plus",
        "qwen3-asr-flash-realtime",
    ]
    assert result["models"][0]["asr"] is True
    assert "asr" not in result["models"][1]


def test_qwen_model_list_offers_only_what_the_slot_can_call() -> None:
    # Ids observed in a live DashScope /models listing (2026-11-28): the
    # slot's default qwen3-asr-flash is missing and two other ASR models need
    # the native API.
    listed = {"success": True, "models": [
        {"id": "qwen-plus"},
        {"id": "qwen-audio-3.0-asr-flash"},
        {"id": "fun-asr-flash-2026-06-15"},
        {"id": "qwen3-asr-flash-realtime"},
    ]}
    result = model_catalog._tag_asr_models(listed, "qwen")
    assert result["asr_filtered"] is True
    tagged = [entry["id"] for entry in result["models"] if entry.get("asr")]
    assert tagged == ["qwen3-asr-flash"]
    assert result["models"][0] == {"id": "qwen3-asr-flash", "asr": True}
    # Nothing is hidden: the rest stays reachable behind "show all".
    assert len(result["models"]) == 5


def test_every_vendor_listing_includes_its_default_model() -> None:
    from main_logic.asr_client.slot import ASR_SLOT_VENDORS

    for spec in ASR_SLOT_VENDORS.values():
        result = model_catalog._tag_asr_models({"success": True, "models": []}, spec.vendor)
        ids = [entry["id"] for entry in result["models"]]
        assert ids == ([spec.default_model] if spec.filters_models else []), spec.vendor


def test_custom_model_list_is_returned_untagged() -> None:
    listed = {"success": True, "models": [{"id": "gigaam-v3"}, {"id": "sensevoice-small"}]}
    result = model_catalog._tag_asr_models(listed, "custom")
    assert result["asr_filtered"] is False
    assert result["models"] == listed["models"]


def test_failed_model_list_is_passed_through() -> None:
    failure = {"success": False, "error_code": "timeout"}
    assert model_catalog._tag_asr_models(failure, "qwen") == failure


@pytest.mark.parametrize(
    ("core_cfg", "provider_key", "submitted_key", "expected_key"),
    [
        # Legacy config without coreApi: defaults to qwen, matching asr_slot_vendor_key.
        ({"coreApiKey": "legacy-qwen-key"}, "qwen", "__NEKO_SECRET_MASKED__", "legacy-qwen-key"),
        ({"coreApiKey": "legacy-qwen-key"}, "openai", "__NEKO_SECRET_MASKED__", ""),
        ({"coreApiKey": "free-access"}, "qwen", "__NEKO_SECRET_MASKED__", ""),
        # Explicit Key Book entry wins over coreApiKey when masked.
        (
            {"coreApi": "qwen", "coreApiKey": "core-qwen", "assistApiKeyQwen": "book-qwen"},
            "qwen",
            "__NEKO_SECRET_MASKED__",
            "book-qwen",
        ),
        # Blank key means cleared in the form: never silently reuse the saved key.
        ({"assistApiKeyQwen": "book-qwen"}, "qwen", "", ""),
        ({"assistApiKeyQwen": "book-qwen"}, "qwen", "   ", ""),
        # Typed plaintext key wins directly.
        ({"assistApiKeyQwen": "book-qwen"}, "qwen", "typed-qwen", "typed-qwen"),
    ],
)
def test_asr_model_list_resolves_vendor_key_like_connectivity_test(
    core_cfg, provider_key, submitted_key, expected_key
) -> None:
    api_config = {
        "assist_api_providers": {
            "qwen": {"openrouter_url": "https://dashscope.aliyuncs.com/compatible-mode/v1"},
            "openai": {"openrouter_url": "https://api.openai.com/v1"},
        },
        "api_key_registry": {
            "qwen": {"config_field": "assistApiKeyQwen"},
            "openai": {"config_field": "assistApiKeyOpenai"},
        },
    }
    target = model_catalog._resolve_provider_target(
        model_catalog.ModelListRequest(
            provider_key=provider_key, api_key=submitted_key, model_type="asr"
        ),
        core_cfg,
        api_config,
    )
    assert target["api_key"] == expected_key

    # Parity check with the connectivity test whenever a key is expected.
    conn_outcome = asr_connectivity._resolve_test_endpoint(
        asr_connectivity.AsrConnectivityTestRequest(
            provider_key=provider_key, api_key=submitted_key
        ),
        core_cfg,
        api_config,
    )
    if expected_key:
        assert isinstance(conn_outcome, AsrSlotEndpoint)
        assert conn_outcome.api_key == expected_key
    else:
        assert conn_outcome["error_code"] == "key_required"


async def test_asr_model_list_seeds_default_model_on_successful_empty_catalog(
    config_manager, monkeypatch
) -> None:
    _write_core_config(config_manager, {"coreApiKey": "legacy-qwen"})
    resolved = "https://dashscope.aliyuncs.com/compatible-mode/v1"

    async def empty_fetch(url, api_key, provider_type, dialect=""):
        return {
            "success": False,
            "error": "上游没有返回任何模型",
            "error_code": "empty",
            "resolved_url": url,
        }

    monkeypatch.setattr(model_catalog, "_fetch_models", empty_fetch)

    # Named ASR vendor with a default model succeeds with the default seeded.
    asr_result = await model_catalog.list_models(
        model_catalog.ModelListRequest(
            provider_key="qwen", api_key="__NEKO_SECRET_MASKED__", model_type="asr"
        )
    )
    assert asr_result["success"] is True
    assert asr_result["asr_filtered"] is True
    assert asr_result["models"] == [{"id": "qwen3-asr-flash", "asr": True}]
    assert asr_result["resolved_url"] == resolved

    # Non-ASR and custom ASR endpoints still report empty as a failure.
    chat_result = await model_catalog.list_models(
        model_catalog.ModelListRequest(
            provider_key="qwen", api_key="__NEKO_SECRET_MASKED__", model_type="conversation"
        )
    )
    assert chat_result["success"] is False
    assert chat_result["error_code"] == "empty"

    custom_result = await model_catalog.list_models(
        model_catalog.ModelListRequest(
            url="http://lan-box:8081/v1", api_key="", model_type="asr"
        )
    )
    assert custom_result["success"] is False
    assert custom_result["error_code"] == "empty"

    # Real failures (e.g. auth) are never turned into a seeded default list.
    async def auth_fail(url, api_key, provider_type, dialect=""):
        return {"success": False, "error": "unauthorized", "error_code": "auth_failed"}

    monkeypatch.setattr(model_catalog, "_fetch_models", auth_fail)
    failed = await model_catalog.list_models(
        model_catalog.ModelListRequest(
            provider_key="qwen", api_key="__NEKO_SECRET_MASKED__", model_type="asr"
        )
    )
    assert failed["success"] is False
    assert failed["error_code"] == "auth_failed"


def test_model_list_reads_the_custom_base_url(monkeypatch) -> None:
    target = model_catalog._resolve_custom_target(
        model_catalog.ModelListRequest(
            url="http://lan-box:8081/v1/audio/transcriptions",
            api_key="k",
            model_type="asr",
        ),
        {},
    )
    assert target["urls"] == ["http://lan-box:8081/v1"]


def test_model_list_keeps_the_saved_asr_key_across_url_spellings() -> None:
    saved = {
        "asrModelUrl": "https://asr.example/v1/audio/transcriptions",
        "asrModelApiKey": "saved-key",
    }
    target = model_catalog._resolve_custom_target(
        model_catalog.ModelListRequest(
            url="https://asr.example/v1", api_key="__NEKO_SECRET_MASKED__", model_type="asr"
        ),
        saved,
    )
    assert target["api_key"] == "saved-key"
    assert target["urls"] == ["https://asr.example/v1"]

    moved = model_catalog._resolve_custom_target(
        model_catalog.ModelListRequest(
            url="https://other.example/v1", api_key="__NEKO_SECRET_MASKED__", model_type="asr"
        ),
        saved,
    )
    assert moved["error_code"] == "key_required"


def _capture_sent_requests(monkeypatch, body: dict) -> list:
    # Below every client (the slot's own and the OpenAI SDK's): the headers
    # recorded here are the ones that really go out, after httpx auth.
    sent = []

    async def handle(self, request):
        sent.append(request)
        return httpx.Response(200, json=body)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    return sent


_URL_CREDENTIALS_CASES = [
    # (slot key, URL has user:pw@, expected Authorization)
    ("lan-key", True, "Bearer lan-key"),
    ("", True, "Basic " + base64.b64encode(b"user:pw").decode()),
    ("lan-key", False, "Bearer lan-key"),
    ("", False, None),
]


@pytest.mark.parametrize(("key", "with_credentials", "authorization"), _URL_CREDENTIALS_CASES)
async def test_the_slot_key_wins_over_credentials_in_a_custom_url(
    monkeypatch, key, with_credentials, authorization
) -> None:
    # httpx turns user:pw@ into Basic auth that replaces the Bearer header;
    # a key typed into the slot is the explicit choice, so it goes out.
    sent = _capture_sent_requests(monkeypatch, {"text": "ok"})
    host = "user:pw@lan-box:8081" if with_credentials else "lan-box:8081"
    endpoint = _custom_endpoint(url=f"http://{host}/v1/audio/transcriptions")
    client = slot_request.create_slot_client(endpoint, key)
    try:
        assert await slot_request.request_slot_transcript(client, endpoint, key, b"RIFF") == "ok"
    finally:
        await client.aclose()
    (request,) = sent
    assert request.headers.get("Authorization") == authorization
    assert request.url.host == "lan-box"
    assert request.url.path == "/v1/audio/transcriptions"
    if key:
        assert request.url.userinfo == b""


@pytest.mark.parametrize(("key", "with_credentials", "authorization"), _URL_CREDENTIALS_CASES[:3])
async def test_the_asr_model_list_follows_the_same_credential_rule(
    monkeypatch, key, with_credentials, authorization
) -> None:
    sent = _capture_sent_requests(monkeypatch, {"object": "list", "data": [{"id": "gigaam-v3", "object": "model"}]})
    host = "user:pw@lan-box:8081" if with_credentials else "lan-box:8081"
    target = model_catalog._resolve_custom_target(
        model_catalog.ModelListRequest(url=f"http://{host}/v1", api_key=key, model_type="asr"),
        {},
    )
    result = await model_catalog._fetch_models(target["urls"][0], target["api_key"], target["provider_type"])
    assert result["success"] is True, result
    (request,) = sent
    assert request.url.path == "/v1/models"
    # Without a slot key the URL credentials are still what authenticates.
    assert request.headers.get("Authorization") == authorization
    if key:
        assert request.url.userinfo == b""


@pytest.mark.parametrize(("saved_key", "sent"), [("lan-key", "lan-key"), (0, "0"), (None, None)])
def test_the_asr_model_list_reads_the_saved_key_as_the_slot_does(saved_key, sent) -> None:
    # A hand-edited 0 is a key the slot, its snapshot and its test all send;
    # the model list must not report it as missing.
    saved = {"asrModelUrl": "http://lan-box:8081/v1", "asrModelApiKey": saved_key}
    target = model_catalog._resolve_custom_target(
        model_catalog.ModelListRequest(
            url="http://lan-box:8081/v1", api_key="__NEKO_SECRET_MASKED__", model_type="asr",
        ),
        saved,
    )
    if sent is None:
        assert target["error_code"] == "key_required"
    else:
        assert target["api_key"] == sent


def test_asr_test_endpoint_keeps_a_saved_key_on_its_own_url() -> None:
    saved = {"asrModelUrl": "http://lan-box:8081/v1", "asrModelApiKey": "lan-key"}
    request = asr_connectivity.AsrConnectivityTestRequest(
        provider_key="custom", url="http://lan-box:8081", api_key="__NEKO_SECRET_MASKED__"
    )
    endpoint = asr_connectivity._resolve_test_endpoint(request, saved, {})
    assert isinstance(endpoint, AsrSlotEndpoint)
    assert endpoint.api_key == "lan-key"

    moved = asr_connectivity.AsrConnectivityTestRequest(
        provider_key="custom", url="http://elsewhere:9000", api_key="__NEKO_SECRET_MASKED__"
    )
    refused = asr_connectivity._resolve_test_endpoint(moved, saved, {})
    assert refused["error_code"] == "key_required"


@pytest.mark.parametrize(
    ("submitted", "expected"),
    [
        ("__NEKO_SECRET_MASKED__", "saved-qwen"),  # the mask: the saved key
        ("typed-qwen", "typed-qwen"),  # typed but not saved yet
        ("", None),  # cleared in the form: not the saved key
        ("   ", None),
    ],
)
def test_asr_test_endpoint_uses_a_vendors_saved_key_only_for_the_mask(
    submitted, expected
) -> None:
    saved = {"assistApiKeyQwen": "saved-qwen"}
    api_config = {"api_key_registry": {"qwen": {"config_field": "assistApiKeyQwen"}}}
    request = asr_connectivity.AsrConnectivityTestRequest(provider_key="qwen", api_key=submitted)
    outcome = asr_connectivity._resolve_test_endpoint(request, saved, api_config)
    if expected is None:
        assert outcome["error_code"] == "key_required"
    else:
        assert isinstance(outcome, AsrSlotEndpoint)
        assert outcome.api_key == expected


def test_asr_test_endpoint_rejects_unknown_vendors() -> None:
    request = asr_connectivity.AsrConnectivityTestRequest(provider_key="deepseek")
    assert asr_connectivity._resolve_test_endpoint(request, {}, {})["error_code"] == "unsupported"


def test_asr_test_endpoint_sends_silence_through_the_slot_request(monkeypatch) -> None:
    client = _FakeHttpClient(_FakeResponse({"text": ""}))
    monkeypatch.setattr(slot_request, "create_slot_client", lambda endpoint, key: client)
    result = asyncio.run(
        asr_connectivity.test_asr_connectivity(
            asr_connectivity.AsrConnectivityTestRequest(
                provider_key="custom", url="http://lan-box:8081", api_key="k", model="m"
            )
        )
    )
    assert result == {"success": True}
    assert client.calls[0]["url"] == "http://lan-box:8081/v1/audio/transcriptions"
    assert client.closed is True


def test_every_failure_kind_has_an_offline_code_and_a_test_message() -> None:
    from typing import get_args

    from main_logic.asr_client.workers._shared import AsrRequestFailureKind

    kinds = set(get_args(AsrRequestFailureKind))
    assert kinds == set(offline._FAILURE_KIND_CODES)
    assert kinds == set(asr_connectivity._FAILURE_KIND_ERRORS)


@pytest.mark.parametrize(
    ("status", "kind"),
    [(400, "rejected"), (404, "rejected"), (429, "rate_limited"), (500, "server_error"),
     (502, "server_error"), (503, "rate_limited"), (None, "failed")],
)
def test_http_failure_kind_is_shared(status, kind) -> None:
    from main_logic.asr_client.workers._shared import http_failure_kind

    assert http_failure_kind(status) == kind


@pytest.mark.parametrize(
    ("outcome", "error_code"),
    [
        (_FakeResponse({}, status_code=500), "server_error"),
        (httpx.ConnectError("refused"), "connection_refused"),
        (RuntimeError("bug"), "unknown"),
    ],
)
def test_asr_test_endpoint_tells_server_errors_from_unreachable(monkeypatch, outcome, error_code) -> None:
    client = _FakeHttpClient(outcome)
    monkeypatch.setattr(slot_request, "create_slot_client", lambda endpoint, key: client)
    result = asyncio.run(
        asr_connectivity.test_asr_connectivity(
            asr_connectivity.AsrConnectivityTestRequest(
                provider_key="custom", url="http://lan-box:8081", api_key="k"
            )
        )
    )
    assert result["error_code"] == error_code


def test_asr_test_endpoint_maps_auth_failures(monkeypatch) -> None:
    client = _FakeHttpClient(_FakeResponse({}, status_code=401))
    monkeypatch.setattr(slot_request, "create_slot_client", lambda endpoint, key: client)
    result = asyncio.run(
        asr_connectivity.test_asr_connectivity(
            asr_connectivity.AsrConnectivityTestRequest(
                provider_key="custom", url="http://lan-box:8081", api_key="bad"
            )
        )
    )
    assert result["success"] is False
    assert result["error_code"] == "auth_failed"


# --- vendor metadata for the settings page ---------------------------------


def test_ui_metadata_lists_every_vendor_with_its_routes():
    from main_logic.asr_client.slot import ASR_SLOT_ROUTES, ASR_SLOT_VENDORS, asr_slot_ui_metadata

    entries = asr_slot_ui_metadata()
    assert [entry["key"] for entry in entries] == list(ASR_SLOT_VENDORS)
    for entry in entries:
        spec = ASR_SLOT_VENDORS[entry["key"]]
        assert entry["transports"], entry["key"]
        for transport in entry["transports"]:
            assert ASR_SLOT_ROUTES[(entry["key"], transport)] in ASR_PROVIDER_REGISTRY
        assert entry["default_url"] == spec.default_url
        assert entry["default_model"] == spec.default_model
        assert entry["filters_models"] == spec.filters_models
        custom = entry["key"] == "custom"
        assert entry["url_editable"] is custom
        assert entry["key_source"] == ("slot" if custom else "key_book")


def test_ui_metadata_vendor_keys_are_key_book_providers():
    """The page looks a vendor's key up in the Key Book by the vendor key."""
    from main_logic.asr_client.slot import asr_slot_ui_metadata
    from utils.api_config_loader import get_config

    registry = get_config(force_reload=True).get("api_key_registry", {})
    for entry in asr_slot_ui_metadata():
        if entry["key_source"] == "key_book":
            assert entry["key"] in registry, entry["key"]


def test_api_providers_endpoint_serves_the_slot_vendors():
    from main_logic.asr_client.slot import asr_slot_ui_metadata
    from main_routers.config_router import core_config as router

    result = asyncio.run(router.get_api_providers_config())
    assert result["success"] is True
    assert result["asr_slot_vendors"] == asr_slot_ui_metadata()


# --------------------------------------------------------------------------
# Review follow-ups (#4216 CodeRabbit)


async def test_worker_never_sends_an_utterance_revoked_before_its_request() -> None:
    # A scope-advancing clear queued behind the commit retires the utterance's
    # delivery records at enqueue time. The request must then not go out, and
    # the revoked utterance must not stop the worker with an error.
    from main_logic.asr_client._infra import _AsrRequestQueue
    from main_logic.voice_turn.audio_delivery import AudioDeliverySpan, AudioDeliveryTag

    stages: list = []
    client = _FakeHttpClient(_FakeResponse({"text": "kept"}))
    requests = _AsrRequestQueue()
    responses: asyncio.Queue[_AsrWorkerEvent] = asyncio.Queue()
    task = asyncio.create_task(
        slot_request.slot_request_asr_worker(
            requests,
            responses,
            "",
            AsrSessionConfig(),
            endpoint=_custom_endpoint(),
            client_factory=lambda endpoint, key: client,
        )
    )

    def audio(tag, *, epoch, utterance):
        return _AsrWorkerRequest(
            kind="audio", generation=0, buffer_epoch=epoch, utterance_id=utterance,
            audio=b"\x01\x00" * tag.sample_count,
            delivery_spans=(AudioDeliverySpan(tag, 0, tag.sample_count),),
        )

    try:
        await _next_event(responses, "ready")
        revoked = AudioDeliveryTag(320, stages.append)
        # All three are queued before the worker takes the first one.
        requests.put_nowait(audio(revoked, epoch=0, utterance=1))
        requests.put_nowait(_AsrWorkerRequest(kind="commit", generation=0, buffer_epoch=0, utterance_id=1))
        requests.put_nowait(_AsrWorkerRequest(kind="clear", generation=0, buffer_epoch=1))
        await asyncio.wait_for(requests.join(), 1)
        for _ in range(5):
            await asyncio.sleep(0)
        assert client.calls == []

        # A protected utterance after the clear still goes out once.
        kept = AudioDeliveryTag(320, lambda _stage: None)
        await requests.put(audio(kept, epoch=1, utterance=2))
        await requests.put(_AsrWorkerRequest(kind="commit", generation=0, buffer_epoch=1, utterance_id=2))
        final = await _next_event(responses, "final")
        assert (final.utterance_id, final.text) == (2, "kept")
        assert len(client.calls) == 1

        await requests.put(_AsrWorkerRequest(kind="shutdown", generation=0))
        later = []
        while not later or later[-1].kind != "closed":
            later.append(await asyncio.wait_for(responses.get(), 1))
        # No late final for the revoked utterance 1 after utterance 2's.
        kinds = [event.kind for event in later]
        assert "error" not in kinds
        assert "final" not in kinds
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize(
    ("model", "level"),
    [
        ("gemini-3-pro-preview", "low"),
        ("gemini-3.1-pro-preview", "low"),
        ("gemini-3.1-pro-preview-customtools", "low"),
        ("models/gemini-3.1-pro-preview-customtools", "low"),
        ("gemini-3-flash-preview", "minimal"),
        ("gemini-3.8-flash", "low"),
        # 3.7 / 3.8 Flash variants refuse minimal like the exact ids.
        ("gemini-3.7-flash-preview", "low"),
        ("gemini-3.8-flash-preview-11-2026", "low"),
        ("models/gemini-3.8-flash-preview", "low"),
        ("GEMINI-3.8-FLASH-PREVIEW", "low"),
        # Flash-Lite and other Flash versions take minimal.
        ("gemini-3.8-flash-lite", "minimal"),
        ("gemini-3.8-flash-lite-preview", "minimal"),
        ("gemini-3.1-flash-lite", "minimal"),
        ("gemini-3.5-flash-preview", "minimal"),
        ("gemini-3.80-flash", "minimal"),
    ],
)
def test_gemini_slot_thinking_level_respects_every_model_floor(model, level) -> None:
    from main_logic.asr_client.workers import gemini

    assert gemini._thinking_config(model) == {"thinking_config": {"thinking_level": level}}


def test_connectivity_test_reports_an_unreadable_config_as_such(config_manager, monkeypatch) -> None:
    # A damaged core_config.json is a read failure, not "no key yet".
    path = config_manager.config_dir / "core_config.json"
    path.write_text('{"assistApiKeyQwen": "sk-q', encoding="utf-8")
    config_manager._core_config_cache = None
    client = _FakeHttpClient(_FakeResponse({"choices": [{"message": {"content": ""}}]}))
    monkeypatch.setattr(slot_request, "create_slot_client", lambda endpoint, key: client)
    result = asyncio.run(
        asr_connectivity.test_asr_connectivity(
            asr_connectivity.AsrConnectivityTestRequest(
                provider_key="qwen", api_key="__NEKO_SECRET_MASKED__"
            )
        )
    )
    assert result["error_code"] == "config_unreadable"
    assert client.calls == []


# --------------------------------------------------------------------------
# Review follow-ups, second round (#4200 / #4216 CodeRabbit)


async def _run_worker_until_closed(requests, responses) -> list:
    events = []
    while not events or events[-1].kind != "closed":
        events.append(await asyncio.wait_for(responses.get(), 2))
    return events


async def test_worker_error_exit_settles_the_audio_it_drops() -> None:
    # Utterance 1 is buffered but never committed; utterance 2 fails with a
    # 401 and stops the worker. Utterance 1 was never sent, and the worker
    # settles it itself instead of leaving it to the queue's shutdown.
    from main_logic.asr_client._infra import _AsrRequestQueue
    from main_logic.voice_turn.audio_delivery import AudioDeliverySpan, AudioDeliveryTag
    from main_logic.voice_turn.interception_events import InterceptionDeliveryStage

    dropped_stages: list = []
    client = _FakeHttpClient(_FakeResponse({}, status_code=401))
    requests = _AsrRequestQueue()
    responses: asyncio.Queue[_AsrWorkerEvent] = asyncio.Queue()
    task = asyncio.create_task(
        slot_request.slot_request_asr_worker(
            requests, responses, "", AsrSessionConfig(),
            endpoint=_custom_endpoint(), client_factory=lambda endpoint, key: client,
        )
    )

    def audio(tag, utterance):
        return _AsrWorkerRequest(
            kind="audio", generation=0, buffer_epoch=0, utterance_id=utterance,
            audio=b"\x01\x00" * tag.sample_count,
            delivery_spans=(AudioDeliverySpan(tag, 0, tag.sample_count),),
        )

    try:
        await _next_event(responses, "ready")
        await requests.put(audio(AudioDeliveryTag(320, dropped_stages.append), 1))
        await requests.put(audio(AudioDeliveryTag(320, lambda _stage: None), 2))
        await requests.put(_AsrWorkerRequest(kind="commit", generation=0, buffer_epoch=0, utterance_id=2))
        events = await _run_worker_until_closed(requests, responses)
        assert "error" in [event.kind for event in events]
        assert InterceptionDeliveryStage.NOT_SENT in dropped_stages
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_worker_settles_an_utterance_dropped_as_too_long() -> None:
    from main_logic.asr_client._infra import _AsrRequestQueue
    from main_logic.asr_client.workers._shared import MAX_SEGMENT_PCM_BYTES
    from main_logic.voice_turn.audio_delivery import AudioDeliverySpan, AudioDeliveryTag
    from main_logic.voice_turn.interception_events import InterceptionDeliveryStage

    stages: list = []
    requests = _AsrRequestQueue()
    responses: asyncio.Queue[_AsrWorkerEvent] = asyncio.Queue()
    task = asyncio.create_task(
        slot_request.slot_request_asr_worker(
            requests, responses, "", AsrSessionConfig(),
            endpoint=_custom_endpoint(),
            client_factory=lambda endpoint, key: _FakeHttpClient(),
        )
    )
    samples = MAX_SEGMENT_PCM_BYTES // 2 + 1
    tag = AudioDeliveryTag(samples, stages.append)
    try:
        await _next_event(responses, "ready")
        await requests.put(_AsrWorkerRequest(
            kind="audio", generation=0, buffer_epoch=0, utterance_id=1,
            audio=b"\x01\x00" * samples,
            delivery_spans=(AudioDeliverySpan(tag, 0, samples),),
        ))
        events = await _run_worker_until_closed(requests, responses)
        assert [event.error_code for event in events if event.kind == "error"][0].endswith("_AUDIO_TOO_LONG")
        assert InterceptionDeliveryStage.NOT_SENT in stages
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("drop", ["same_scope_clear", "newer_epoch_audio", "shutdown_request"])
async def test_worker_settles_buffered_audio_however_it_is_dropped(drop) -> None:
    # Utterance 1 is buffered, then dropped before any commit. It was never
    # sent, so the worker settles it right away and the queue holds no record
    # of it. A same-scope clear keeps the queue's records for its scope, so
    # only the worker can do this; audio after the drop must still go out.
    from main_logic.asr_client._infra import _AsrRequestQueue
    from main_logic.asr_client.delivery import delivery_evidence
    from main_logic.voice_turn.audio_delivery import AudioDeliverySpan, AudioDeliveryTag
    from main_logic.voice_turn.interception_events import InterceptionDeliveryStage

    dropped_stages: list = []
    client = _FakeHttpClient(_FakeResponse({"text": "kept"}))
    requests = _AsrRequestQueue()
    responses: asyncio.Queue[_AsrWorkerEvent] = asyncio.Queue()
    task = asyncio.create_task(
        slot_request.slot_request_asr_worker(
            requests, responses, "", AsrSessionConfig(),
            endpoint=_custom_endpoint(), client_factory=lambda endpoint, key: client,
        )
    )

    def audio(tag, *, epoch, utterance):
        return _AsrWorkerRequest(
            kind="audio", generation=0, buffer_epoch=epoch, utterance_id=utterance,
            audio=b"\x01\x00" * tag.sample_count,
            delivery_spans=(AudioDeliverySpan(tag, 0, tag.sample_count),),
        )

    later_epoch = 1 if drop == "newer_epoch_audio" else 0
    try:
        await _next_event(responses, "ready")
        await requests.put(audio(AudioDeliveryTag(320, dropped_stages.append), epoch=0, utterance=1))
        if drop == "same_scope_clear":
            await requests.put(_AsrWorkerRequest(kind="clear", generation=0, buffer_epoch=0))
        elif drop == "newer_epoch_audio":
            await requests.put(audio(AudioDeliveryTag(320, lambda _stage: None), epoch=1, utterance=2))
        else:
            await requests.put(_AsrWorkerRequest(kind="shutdown", generation=0))
        await asyncio.wait_for(requests.join(), 1)
        for _ in range(5):
            await asyncio.sleep(0)
        assert InterceptionDeliveryStage.NOT_SENT in dropped_stages
        assert (0, 0, 1) not in delivery_evidence(requests).pending_intervals
        assert client.calls == []

        if drop != "shutdown_request":
            if drop == "same_scope_clear":
                await requests.put(audio(AudioDeliveryTag(320, lambda _stage: None), epoch=0, utterance=2))
            await requests.put(_AsrWorkerRequest(
                kind="commit", generation=0, buffer_epoch=later_epoch, utterance_id=2,
            ))
            final = await _next_event(responses, "final")
            assert (final.utterance_id, final.text) == (2, "kept")
            assert len(client.calls) == 1
            await requests.put(_AsrWorkerRequest(kind="shutdown", generation=0))
        events = await _run_worker_until_closed(requests, responses)
        assert "error" not in [event.kind for event in events]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize(("saved", "expected"), [(0, "0"), (" k ", "k"), (None, ""), ("", "")])
def test_custom_key_keeps_a_hand_edited_zero(config_manager, saved, expected) -> None:
    # Like the other slots' *ModelApiKey fields: only a missing key is empty.
    fields = {"enableCustomApi": True, "asrModelProvider": "custom", "asrModelUrl": "http://lan-box:8081/v1"}
    if saved is not None:
        fields["asrModelApiKey"] = saved
    _write_core_config(config_manager, fields)
    assert config_manager.get_core_config()["ASR_MODEL_API_KEY"] == expected

    request = asr_connectivity.AsrConnectivityTestRequest(
        provider_key="custom", url="http://lan-box:8081/v1", api_key="__NEKO_SECRET_MASKED__"
    )
    endpoint = asr_connectivity._resolve_test_endpoint(request, fields, {})
    assert isinstance(endpoint, AsrSlotEndpoint)
    assert endpoint.api_key == expected
