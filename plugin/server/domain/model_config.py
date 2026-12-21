"""Persisted, host-owned model slots for plugin use (no runtime clients)."""
from __future__ import annotations

from typing import Annotated, Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictStr,
    field_validator,
    model_validator,
)

from plugin.config.schema import ModelCapability, PluginModelUsageId

SECRET_MASK = "__NEKO_SECRET_MASKED__"

# Main-app model tiers a host-follow slot may follow. Plugins and task agents
# are one thing in the main app, so plugins draw only on the familiar (agent)
# tiers; the chat, memory and voice tiers stay the main app's own. Each value
# is the ``model_type`` passed to ``ConfigManager.get_model_api_config``;
# adding a tier here (and to ``HostApi``) is all a new followable tier needs.
HOST_API_MODEL_TYPES: dict[str, str] = {
    "agent_advanced": "agent_advanced",
    "agent": "agent",
    "agent_small": "agent_small",
}
HostApi = Literal["agent_advanced", "agent", "agent_small"]
MAX_OUTPUT_TOKENS = 1_000_000
SlotId = Annotated[StrictStr, Field(pattern=r"^slot_[0-9a-f]{32}$")]
PluginId = Annotated[StrictStr, Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")]


def secret_preview(value: str) -> str:
    """Never reveal a complete short credential or overlapping visible parts."""
    if not value:
        return ""
    preview = value[:6] + "......" + value[-4:] if len(value) > 10 else "******"
    return ("••••••" if value == "******" else "******") if preview == value else preview


# Fields a slot's defaults no longer have. Plugin model requests carry no
# temperature (scripts/check_no_temperature.py), so a saved document or
# an older client may still carry one: it is dropped here instead of failing
# validation. The store and the service log a warning when they see it.
RETIRED_DEFAULT_FIELDS = frozenset({"temperature"})


def has_retired_defaults(defaults: object) -> bool:
    return isinstance(defaults, dict) and not RETIRED_DEFAULT_FIELDS.isdisjoint(defaults)


class ModelDefaults(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    max_output_tokens: int | None = Field(default=None, ge=1, le=MAX_OUTPUT_TOKENS)

    @model_validator(mode="before")
    @classmethod
    def drop_retired_fields(cls, value: object) -> object:
        if has_retired_defaults(value):
            return {key: item for key, item in value.items() if key not in RETIRED_DEFAULT_FIELDS}
        return value


def wire_protocol(protocol: str) -> str:
    """The API a slot protocol is spoken over: ``chat_template`` and ``dashscope`` are Chat Completions."""
    return "openai_chat" if protocol in ("chat_template", "dashscope") else protocol


class ModelSlot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    name: str = Field(min_length=1, max_length=128)
    source: Literal["manual", "host_follow"] = "manual"
    host_api: HostApi | None = None
    # ``chat_template`` is OpenAI Chat Completions on the wire with the thinking
    # switch in ``chat_template_kwargs`` (llama.cpp / vLLM / SGLang), see
    # config.providers.apply_api_protocol_thinking. ``dashscope`` is Chat
    # Completions spoken the way Alibaba DashScope (Bailian) expects it.
    protocol: Literal["openai_chat", "anthropic_messages", "chat_template", "dashscope"] = "openai_chat"
    # Request dialect of a materialised host-follow slot: the followed tier's
    # ``api_protocol`` (config.providers.normalize_api_dialect). Set only by
    # materialize_host_slot; never stored or shown.
    api_dialect: str = Field(default="", max_length=64, exclude=True)
    base_url: str = Field(default="", max_length=2048)
    model: str = Field(default="", max_length=256)
    api_key: str = Field(default="", max_length=4096, repr=False)
    capabilities: list[ModelCapability] = Field(default_factory=lambda: ["text"])
    defaults: ModelDefaults = Field(default_factory=ModelDefaults)
    timeout_seconds: float = Field(default=60, gt=0, le=300)
    fallback_slot_id: SlotId | None = None

    @model_validator(mode="after")
    def validate_source_fields(self) -> ModelSlot:
        if self.api_dialect:
            raise ValueError("api_dialect is resolved from the main app, not configured")
        if self.source == "host_follow":
            if self.host_api is None:
                raise ValueError("A host-follow slot must select a main-app model tier")
            if self.base_url or self.model or self.api_key:
                raise ValueError("A host-follow slot must not store endpoint, model or credentials")
        elif self.host_api is not None:
            raise ValueError("Only a host-follow slot may set host_api")
        elif not self.base_url or not self.model:
            raise ValueError("A manual slot requires base_url and model")
        return self

    @field_validator("name", "model", "api_key", mode="before")
    @classmethod
    def strip_strings(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("api_key")
    @classmethod
    def validate_key(cls, value: str) -> str:
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("API key must not contain control characters")
        if not value.isascii():
            # Credentials are sent as HTTP header values, which the gateway encodes as ASCII.
            raise ValueError("API key must contain only ASCII characters")
        return value

    @field_validator("base_url")
    @classmethod
    def normalize_url(cls, value: str) -> str:
        value = value.strip()
        if not value:
            # Host-follow slots store no endpoint; source validation enforces non-empty for manual slots.
            return value
        if any(char.isspace() or ord(char) < 32 for char in value):
            raise ValueError("base_url must be an HTTP(S) base URL")
        try:
            parsed = urlsplit(value)
            _ = parsed.port
            valid = (
                parsed.scheme in {"http", "https"}
                and parsed.hostname
                and parsed.username is None
                and parsed.password is None
                and not parsed.query
                and not parsed.fragment
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("base_url must be HTTP(S), without userinfo, query or fragment")
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))

    @field_validator("capabilities")
    @classmethod
    def normalize_capabilities(cls, value: list[ModelCapability]) -> list[ModelCapability]:
        return list(dict.fromkeys(["text", *value]))


class PluginModelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1] = 1
    # Highest default-slot seeding generation already applied. Persisted so a
    # user-deleted default slot is never resurrected by a later list call.
    seed_version: int = Field(default=0, ge=0)
    # Highest manual-slot protocol migration already applied
    # (utils.config_manager.api_protocol_migration.migrate_plugin_slot_protocols):
    # a protocol the user picks after it is never migrated again.
    protocol_migration_version: int = Field(default=0, ge=0)
    slots: dict[SlotId, ModelSlot] = Field(default_factory=dict)
    bindings: dict[PluginId, dict[PluginModelUsageId, SlotId]] = Field(default_factory=dict)

    # Keep revisions after unbinding, so an old request cannot resurrect a binding.
    binding_versions: dict[PluginId, dict[PluginModelUsageId, Annotated[int, Field(ge=0)]]] = Field(default_factory=dict)

    @field_validator("schema_version", mode="before")
    @classmethod
    def validate_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("schema_version must be an integer")
        return value

    @model_validator(mode="after")
    def validate_references(self) -> PluginModelsConfig:
        for slot_id, slot in self.slots.items():
            seen = {slot_id}
            fallback = slot.fallback_slot_id
            while fallback is not None:
                if fallback not in self.slots:
                    raise ValueError("Fallback slot does not exist")
                if fallback in seen:
                    raise ValueError("Fallback slots must not form a cycle")
                seen.add(fallback)
                fallback = self.slots[fallback].fallback_slot_id
        for bindings in self.bindings.values():
            if any(slot_id not in self.slots for slot_id in bindings.values()):
                raise ValueError("Bound model slot does not exist")
        return self
