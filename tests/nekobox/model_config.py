"""Model endpoint configuration for the roles nekobox itself drives.

nekobox calls a model in two places only:

- **simuser** -- the simulated user, which writes the human side of every turn.
- **judge**   -- the scoring model of the evaluation phase.

The NEKO side is not configured here: the stack under test runs with its own
production configuration (the free tier by default), written into the
isolated data root by ``tests/nekobox/stack``.

Each role is a :class:`ModelGroupConfig`: any OpenAI-compatible endpoint. The
``api_key`` is held in memory in plain text because requests need it;
:meth:`ModelGroupConfig.summary` is the only form that may be written to a
record or a log.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

GroupKey = Literal["simuser", "judge"]
GROUP_KEYS: tuple[GroupKey, ...] = ("simuser", "judge")


class ModelGroupConfig(BaseModel):
    """One OpenAI-compatible endpoint configuration."""

    provider: str | None = Field(
        default=None,
        description="Free-form label for the endpoint (e.g. 'openai'). Not sent on the wire.",
    )
    base_url: str = Field(default="", description="OpenAI-compatible base URL.")
    api_key: str = Field(default="", description="Plaintext API key; never written to a record.")
    model: str = Field(default="", description="Model name to send in the request body.")
    # No temperature field: nekobox sets none and the provider default applies
    # (scripts/check_no_temperature.py).
    max_tokens: int | None = Field(
        default=None,
        ge=1,
        description="Optional cap on response tokens. None sends no cap.",
    )
    timeout: float | None = Field(
        default=60.0,
        ge=1.0,
        description="Client-side request timeout in seconds, in real time.",
    )

    @field_validator("base_url")
    @classmethod
    def _strip_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/") if v else v

    def is_configured(self) -> bool:
        """Enough fields are filled that a request can be attempted."""
        return bool(self.base_url and self.model)

    def summary(self) -> dict[str, Any]:
        """The form that is safe to record: no key, only whether one is set."""
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "max_tokens": self.max_tokens,
            "timeout": self.timeout,
            "api_key_configured": bool(self.api_key),
            "is_configured": self.is_configured(),
        }


class ModelConfigBundle(BaseModel):
    """Both roles as one value, so a run configuration loads in one step."""

    simuser: ModelGroupConfig = Field(default_factory=ModelGroupConfig)
    judge: ModelGroupConfig = Field(default_factory=ModelGroupConfig)

    def get(self, group: GroupKey) -> ModelGroupConfig:
        return getattr(self, group)

    def set(self, group: GroupKey, value: ModelGroupConfig) -> None:
        setattr(self, group, value)

    def summary(self) -> dict[str, Any]:
        return {key: self.get(key).summary() for key in GROUP_KEYS}


__all__ = [
    "GROUP_KEYS",
    "GroupKey",
    "ModelConfigBundle",
    "ModelGroupConfig",
]
