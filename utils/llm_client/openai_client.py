# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""OpenAI-compatible chat client."""

from __future__ import annotations
import inspect
import os
import weakref
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable, Callable

if TYPE_CHECKING:
    pass

from .cache_control import (
    _extract_full_cache_hints,
    _has_openai_cache_control,
    _inject_cache_control,
    _is_cache_control_rejection,
    _split_system_prefix_blocks_with_static,
    _strip_openai_cache_control,
)

_OPENAI_SENTINEL = object()
from .lifecycle import (
    _active_character, _dialog_slop_lang, _close_async_openai_client_from_sync_best_effort,
    _close_chat_openai_clients_best_effort, _get_default_ssl_context,
    _substitute_character_placeholders,
)
from .messages import LLMResponse, LLMStreamChunk, ToolCallAggregate, _normalize_messages
from .thinking import strip_thinking_segments


def top_logprobs_of(choice_logprobs: Any) -> list[list[tuple[str, float]]]:
    """Candidate tokens of every content token in a choice's ``logprobs``.

    Accepts the SDK object or its plain-dict form. Returns one
    ``[(token, logprob), ...]`` list per content token, best candidate first as
    the server sent them; empty when the reply carries no ``logprobs``.
    """
    if choice_logprobs is None:
        return []
    content = (
        choice_logprobs.get("content") if isinstance(choice_logprobs, dict)
        else getattr(choice_logprobs, "content", None)
    )
    out: list[list[tuple[str, float]]] = []
    for tok in content or []:
        tops = tok.get("top_logprobs") if isinstance(tok, dict) else getattr(tok, "top_logprobs", None)
        cands: list[tuple[str, float]] = []
        for top in tops or []:
            text = top.get("token") if isinstance(top, dict) else getattr(top, "token", None)
            logprob = top.get("logprob") if isinstance(top, dict) else getattr(top, "logprob", None)
            if isinstance(text, str) and isinstance(logprob, (int, float)) and not isinstance(logprob, bool):
                cands.append((text, float(logprob)))
        out.append(cands)
    return out


def first_token_top_logprobs(raw_response: Any) -> list[tuple[str, float]]:
    """Candidate tokens of the first content token of a raw chat completion.

    *raw_response* is what :meth:`ChatOpenAI.ainvoke_raw` returns for a request
    sent with ``logprobs=True`` and ``top_logprobs=N``. Empty when the reply has
    no choice or no ``logprobs`` (many providers ignore the parameters).
    """
    choices = getattr(raw_response, "choices", None) or []
    if not choices:
        return []
    per_token = top_logprobs_of(getattr(choices[0], "logprobs", None))
    return per_token[0] if per_token else []


def _dump_usage(usage: Any) -> dict:
    """Convert an OpenAI SDK usage object into a plain dict, preserving ``model_extra``."""
    if usage is None:
        return {}
    result = _plain_dict(usage) or {}
    extra = getattr(usage, "model_extra", None)
    if isinstance(extra, dict):
        for k, v in extra.items():
            result.setdefault(k, v)
    return result


def _plain_dict(value: Any) -> dict | None:
    """Best-effort "SDK object → plain JSON-ish dict" for passthrough fields.

    Unknown response fields land on the openai-python model as raw dicts
    (``extra="allow"``), but a future SDK version may materialize them as
    models; ``model_dump`` / ``to_dict`` cover that. Anything else (a
    scalar, ``None``) yields ``None`` so callers can just skip it."""
    if isinstance(value, dict):
        return dict(value)
    for attr in ("model_dump", "to_dict", "dict"):
        fn = getattr(value, attr, None)
        if callable(fn):
            try:
                dumped = fn()
            except Exception:
                continue
            if isinstance(dumped, dict):
                return dumped
    return None


def _is_mock_object(obj: Any) -> bool:
    """Return True when ``obj`` is a unittest.mock proxy (avoids infinite attr trees)."""
    return getattr(type(obj), "__module__", "").startswith("unittest.mock")


def _filter_results_triggered(results: Any, _depth: int = 0) -> bool:
    """Return True if Azure/OpenAI-compatible filter metadata marks content filtered."""
    if not results or _depth > 3 or isinstance(results, (str, bytes, bool, int, float)):
        return False
    items = results if isinstance(results, list) else [results]
    for item in items:
        if item is None or isinstance(item, (str, bytes, bool, int, float)):
            continue
        plain = item if isinstance(item, dict) else _plain_dict(item)
        if isinstance(plain, dict):
            nested = plain.get("content_filter_results")
            if nested is not None and _filter_results_triggered(nested, _depth + 1):
                return True
            if plain.get("filtered") is True:
                return True
            for val in plain.values():
                val_dict = val if isinstance(val, dict) else _plain_dict(val)
                if isinstance(val_dict, dict) and val_dict.get("filtered") is True:
                    return True
            continue

        if getattr(item, "filtered", None) is True:
            return True
        nested = getattr(item, "content_filter_results", None)
        if nested is not None and (
            isinstance(nested, (dict, list)) or not _is_mock_object(nested)
        ):
            if _filter_results_triggered(nested, _depth + 1):
                return True
        if not _is_mock_object(item) and isinstance(getattr(item, "__dict__", None), dict):
            for val in vars(item).values():
                if getattr(val, "filtered", None) is True:
                    return True
    return False


def _has_explicit_output_safety_filter(container: Any, choice: Any) -> bool:
    """Return True when choice/container carries explicit output filter metadata."""
    if choice is not None and _filter_results_triggered(
        getattr(choice, "content_filter_results", None)
    ):
        return True
    return container is not None and _filter_results_triggered(
        getattr(container, "content_filter_results", None)
    )


def _has_openai_safety_filter_signal(container: Any, choice: Any, msg_or_delta: Any) -> bool:
    """Return True when OpenAI-compatible payload carries refusal/content_filter metadata."""
    refusal = getattr(msg_or_delta, "refusal", None) if msg_or_delta is not None else None
    if isinstance(refusal, str) and bool(refusal.strip()):
        return True
    if _has_explicit_output_safety_filter(container, choice):
        return True
    if container is not None and _filter_results_triggered(
        getattr(container, "prompt_filter_results", None)
    ):
        return True
    return False


def _merge_extra_content(old: dict | None, new: dict) -> dict:
    """Merge a streamed ``extra_content`` fragment into the accumulated one.

    Providers send it whole today, but a split across chunks must not make
    one vendor namespace clobber another — so dict values merge recursively
    and only leaf conflicts take the newer value."""
    if not old:
        return dict(new)
    merged = dict(old)
    for k, v in new.items():
        prev = merged.get(k)
        if isinstance(prev, dict) and isinstance(v, dict):
            merged[k] = _merge_extra_content(prev, v)
        else:
            merged[k] = v
    return merged


def _empty_sync_api_key() -> str:
    """Return an empty API key so openai >= 2.54 allows keyless local endpoints."""
    return ""


async def _empty_async_api_key() -> str:
    """Return an empty API key so openai >= 2.54 allows keyless local endpoints."""
    return ""


class ChatOpenAI:
    """OpenAI-compatible chat client with streaming, invoke, and resource management."""

    def __init__(
        self,
        model: str = "",
        base_url: str | None = None,
        api_key: str | None = None,
        # Keyword-only from here: removing ``temperature`` (once the fourth
        # parameter) must not let an old positional call shift into ``streaming``.
        *,
        streaming: bool = False,
        max_retries: int = 2,
        extra_body: dict | None = None,
        max_completion_tokens: int | None = None,
        max_tokens: int | None = None,
        model_kwargs: dict | None = None,
        timeout: float | Any | None = None,
        request_timeout: float | Any | None = None,
        default_headers: dict | None = None,
        enable_cache_control: bool = False,
        cache_conversation: bool = False,
        rolling_tail: bool = False,
        tools: list[dict] | None = None,
        tool_choice: str | dict | None = None,
        keepalive_expiry: float | None = None,
        use_shared_http_pool: bool = True,
        api_protocol: str | None = None,
        thinking_on: bool = False,
        **_kwargs: Any,
    ):
        """``keepalive_expiry`` keeps idle connections open that many seconds
        (httpx closes them after 5 s by default), for a client kept and reused
        across calls that come further apart than that."""
        self.model = model
        self.base_url = base_url
        # Tool-calling defaults baked into instance; per-call ``overrides``
        # in ``_params()`` can still substitute a different list (e.g. when
        # the caller wants to suppress tools mid-conversation).
        self.tools = list(tools) if tools else None
        self.tool_choice = tool_choice
        # Project rule: this client never sends a temperature; every provider
        # uses its own default (scripts/check_no_temperature.py enforces it in CI).
        self.extra_body: dict = extra_body or {}
        # Request dialect of the slot (config.providers.normalize_api_dialect):
        # the chosen provider key, or a custom slot's protocol. Provider-specific
        # request shaping is looked up by it; "" adds nothing provider-specific.
        from config.providers import normalize_api_dialect
        self.api_protocol = normalize_api_dialect(api_protocol)
        # Whether calls on this client are Focus (thinking-on) turns unless a call
        # says otherwise; read only by the chat_template protocol.
        self.thinking_on = bool(thinking_on)
        self.max_completion_tokens = max_completion_tokens
        self.max_tokens = max_tokens
        # When True, _params() stamps body-level cache_control markers onto the
        # leading system prefix (and, when cache_conversation=True, the last
        # non-ephemeral user message; or when rolling_tail=True, the last
        # non-ephemeral non-system message). Activated by create_chat_llm for
        # providers with requires_body_flag=True when a caller opts in via
        # explicit_cache / cache_conversation.
        self.enable_cache_control = enable_cache_control
        self.cache_conversation = cache_conversation
        self.rolling_tail = rolling_tail
        self._cache_control_rejected = False
        self._provider_supports_cache_control: bool | None = None

        if model_kwargs and "extra_body" in model_kwargs:
            self.extra_body = {**self.extra_body, **model_kwargs["extra_body"]}

        from utils.http.pool_utils import (
            build_async_proxy_mounts,
            build_split_http_timeout,
            install_stale_connection_retry,
            make_stateless_cookie_jar,
        )
        from .http_pool import (
            SHARED_LLM_HTTP_POOL_KEEPALIVE_SECONDS,
            acquire_shared_async_http_client,
            get_active_shared_http_pool_context,
        )

        _api_key = "sk-placeholder" if api_key is None else api_key
        effective_base_url = (
            base_url
            if base_url is not None
            else os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
        )
        _timeout = build_split_http_timeout(timeout)
        if _timeout is None:
            _timeout = build_split_http_timeout(request_timeout)
        client_kw: dict[str, Any] = dict(base_url=effective_base_url, api_key=_api_key, max_retries=max_retries)
        if _timeout is not None:
            client_kw["timeout"] = _timeout
        # Inject neko/<version> User-Agent, overriding SDK UA (AsyncOpenAI/Python x.y.z),
        # avoiding custom endpoints' Cloudflare "Manage AI bots" blocking.
        from utils.http_client import ensure_user_agent
        client_kw["default_headers"] = ensure_user_agent(default_headers)
        from openai import AsyncOpenAI, DefaultAsyncHttpxClient, DefaultHttpxClient, Omit, OpenAI

        has_default_auth = any(
            str(k).lower() == "authorization" and not isinstance(v, Omit)
            for k, v in client_kw["default_headers"].items()
        )
        self._omit_authorization = _api_key == "" and not has_default_auth

        ssl_context = _get_default_ssl_context()
        http_kw: dict[str, Any] = {"verify": ssl_context}
        if keepalive_expiry is not None:
            import httpx2 as httpx
            from openai import DEFAULT_CONNECTION_LIMITS

            http_kw["limits"] = httpx.Limits(
                max_connections=DEFAULT_CONNECTION_LIMITS.max_connections,
                max_keepalive_connections=DEFAULT_CONNECTION_LIMITS.max_keepalive_connections,
                keepalive_expiry=keepalive_expiry,
            )

        self._borrowed_async_http = False
        self._borrowed_http_release: Any = None
        self._closed = False
        async_http = None
        release_borrowed: Any = None
        pool_ctx = (
            get_active_shared_http_pool_context()
            if (keepalive_expiry is None and use_shared_http_pool)
            else None
        )
        if pool_ctx is not None:
            pool_loop, pool_epoch = pool_ctx

            def _make_shared_async_http(proxy_mount_map: dict[str, str | None]):
                import httpx2 as httpx
                from openai import DEFAULT_CONNECTION_LIMITS

                limits = httpx.Limits(
                    max_connections=DEFAULT_CONNECTION_LIMITS.max_connections,
                    max_keepalive_connections=DEFAULT_CONNECTION_LIMITS.max_keepalive_connections,
                    keepalive_expiry=SHARED_LLM_HTTP_POOL_KEEPALIVE_SECONDS,
                )
                return DefaultAsyncHttpxClient(
                    verify=ssl_context,
                    limits=limits,
                    cookies=make_stateless_cookie_jar(),
                    mounts=build_async_proxy_mounts(
                        proxy_mount_map,
                        verify=ssl_context,
                        limits=limits,
                    ),
                    trust_env=False,
                )

            async_http, release_borrowed = acquire_shared_async_http_client(
                pool_loop,
                family="openai",
                base_url=effective_base_url,
                api_key=_api_key,
                default_headers=client_kw["default_headers"],
                ssl_context=ssl_context,
                make_client=_make_shared_async_http,
                label="LLM HTTP",
                expected_epoch=pool_epoch,
            )

        borrowed = async_http is not None
        if async_http is None:
            async_http = DefaultAsyncHttpxClient(**http_kw)
            # Only opt pooled/warm clients (explicit keepalive_expiry) into
            # stale-connection retry; one-shot cold clients keep pre-PR semantics.
            if keepalive_expiry is not None:
                async_http = install_stale_connection_retry(async_http, label="LLM HTTP")

        sync_http = None
        created_aclient = None
        try:
            sync_http = DefaultHttpxClient(**http_kw)
            if keepalive_expiry is not None:
                sync_http = install_stale_connection_retry(sync_http, label="LLM HTTP")

            # openai >= 2.54 rejects a literal empty string api_key with
            # OpenAIError unless credentials come from a provider callable.
            # Using a callable that returns "" keeps auth_headers empty (no
            # Bearer header for keyless local endpoints) and ignores
            # OPENAI_API_KEY across openai 2.x while keeping the string key
            # above for HTTP pool keying.
            async_client_kw = {
                **client_kw,
                "api_key": _empty_async_api_key if _api_key == "" else _api_key,
                "http_client": async_http,
            }
            created_aclient = AsyncOpenAI(**async_client_kw)
            sync_client_kw = {
                **client_kw,
                "api_key": _empty_sync_api_key if _api_key == "" else _api_key,
                "http_client": sync_http,
            }
            created_client = OpenAI(**sync_client_kw)
        except BaseException:
            if release_borrowed is not None:
                release_borrowed()
            elif created_aclient is not None:
                _close_async_openai_client_from_sync_best_effort(created_aclient)
            elif not borrowed:
                _close_async_openai_client_from_sync_best_effort(async_http)
            if sync_http is not None:
                try:
                    sync_http.close()
                except Exception:
                    # Best-effort cleanup when constructor fails midway.
                    pass
            raise

        self._borrowed_async_http = borrowed
        self._borrowed_http_release = release_borrowed
        self._aclient = created_aclient
        self._client = created_client
        self._client_finalizer = weakref.finalize(
            self,
            _close_chat_openai_clients_best_effort,
            self._client,
            None if self._borrowed_async_http else self._aclient,
            self._borrowed_http_release,
        )

    def _is_anthropic(self) -> bool:
        from config.providers import is_anthropic_official_dialect
        return is_anthropic_official_dialect(getattr(self, "api_protocol", ""))

    def _token_limit_field(self) -> str:
        """Output-cap field for this slot's dialect, resolved on first use and
        cached (the dialect does not change after construction)."""
        field = self.__dict__.get("_resolved_token_limit_field")
        if field is None:
            if self._is_anthropic():
                field = "max_tokens"
            else:
                from config.providers import get_token_limit_field
                field = get_token_limit_field(getattr(self, "api_protocol", ""))
            self._resolved_token_limit_field = field
        return field

    def _apply_keyless_extra_headers(self, extra_headers: Any) -> Any:
        """Add request-level Authorization omission for explicit empty api_key.

        openai >= 2.54 validates in ``_validate_headers()`` that every request
        either carries an ``Authorization`` header or explicitly omits it in
        per-request ``custom_headers`` (``extra_headers``).
        """
        if not getattr(self, "_omit_authorization", False):
            return extra_headers
        if isinstance(extra_headers, dict) or hasattr(extra_headers, "items"):
            if any(str(k).lower() == "authorization" for k in extra_headers):
                return extra_headers
            merged = dict(extra_headers)
        else:
            merged = {}
        from openai import Omit

        merged["Authorization"] = Omit()
        return merged

    def _params(self, messages: Any, *, stream: bool = False, **overrides: Any) -> dict:
        """Build the request body. ``overrides`` lets per-call invokers
        substitute ``max_completion_tokens`` / ``max_tokens`` / ``extra_body``
        (and any other SDK-accepted kwarg) without mutating the instance —
        critical when a single ChatOpenAI is shared across concurrent code
        paths (e.g. background ping vs. main task in computer_use)."""
        raw_messages = (
            messages if isinstance(messages, (list, tuple, str))
            else list(messages)
        )
        explicit_cache_override = overrides.pop("explicit_cache", _OPENAI_SENTINEL)
        cache_conv_override = overrides.pop("cache_conversation", _OPENAI_SENTINEL)
        rolling_tail_override = overrides.pop("rolling_tail", _OPENAI_SENTINEL)

        cache_rejected = bool(getattr(self, "_cache_control_rejected", False))
        provider_supports_cache = getattr(self, "_provider_supports_cache_control", None)
        explicit_disabled_by_override = False
        if cache_rejected:
            effective_enable_cache = False
        elif explicit_cache_override is _OPENAI_SENTINEL and cache_conv_override is _OPENAI_SENTINEL:
            effective_enable_cache = bool(getattr(self, "enable_cache_control", False))
        else:
            req_explicit = (
                bool(getattr(self, "enable_cache_control", False))
                if explicit_cache_override is _OPENAI_SENTINEL
                else bool(explicit_cache_override)
            )
            req_conv = (
                False
                if cache_conv_override is _OPENAI_SENTINEL
                else bool(cache_conv_override)
            )
            requested_enable = bool(req_explicit or req_conv)
            explicit_disabled_by_override = not requested_enable
            effective_enable_cache = requested_enable and (
                provider_supports_cache is not False
            )

        prefix_splits: dict[int, int] = {}
        static_system_indices: set[int] = set()
        ephemeral_indices: set[int] = set()
        if effective_enable_cache:
            prefix_splits, static_system_indices, ephemeral_indices = _extract_full_cache_hints(
                raw_messages
            )

        p: dict[str, Any] = {
            "model": self.model,
            "messages": _normalize_messages(raw_messages),
            "stream": stream,
        }
        split_system_indices: set[int] = set()
        if prefix_splits:
            (
                p["messages"],
                split_system_indices,
                static_system_indices,
                ephemeral_indices,
            ) = _split_system_prefix_blocks_with_static(
                p["messages"], prefix_splits, ephemeral_indices, static_system_indices
            )
        # Provider-aware routing of token-limit field:
        #   Anthropic SDK / Anthropic-compat endpoints → max_tokens
        #   OpenAI-compat endpoints → whatever config.providers registers for the
        #   host (DeepSeek / GLM / SiliconFlow silently ignore
        #   max_completion_tokens, so they get max_tokens); unknown hosts keep
        #   max_completion_tokens.
        # Per-call overrides take precedence over instance attrs so concurrent
        # callers on the same client don't corrupt each other's budgets.
        token_limit = overrides.pop("max_completion_tokens", None)
        if token_limit is None:
            token_limit = overrides.pop("max_tokens", None)
        if token_limit is None:
            token_limit = self.max_completion_tokens or self.max_tokens
        limit_field: str | None = None
        limit_value: int | None = None
        if token_limit:
            limit_field = self._token_limit_field()
            limit_value = int(token_limit)
            p[limit_field] = limit_value
        extra_body = overrides.pop("extra_body", self.extra_body)
        # Focus (thinking-on) turn marker, set by the Focus callers next to their
        # focus_extra_body override; only the chat_template protocol reads it.
        thinking_on = bool(overrides.pop("thinking_on", getattr(self, "thinking_on", False)))
        # Router providers that want a top-level reasoning_effort (Requesty, Opper;
        # see config.providers.ROUTER_REASONING). Applied at request time so
        # Focus overrides use the same wire dialect.
        from config.providers import apply_api_protocol_thinking, rewrite_router_reasoning
        extra_body, router_effort = rewrite_router_reasoning(
            getattr(self, "api_protocol", ""), self.model, extra_body,
        )
        extra_body = apply_api_protocol_thinking(
            getattr(self, "api_protocol", ""), extra_body, thinking_on=thinking_on,
        )
        if router_effort is not None:
            p['reasoning_effort'] = router_effort
        if extra_body:
            p["extra_body"] = extra_body
        # Tool calling: per-call overrides take priority over instance default
        # so callers can disable tools (``tools=[]`` or ``tools=None``) for
        # special turns (e.g. explicit no-tools prompt_ephemeral).
        tools = overrides.pop("tools", self.tools)
        if tools:
            p["tools"] = tools
            tool_choice = overrides.pop("tool_choice", self.tool_choice)
            if tool_choice is not None:
                p["tool_choice"] = tool_choice
            if "extra_body" in p:
                from config.providers import chat_tools_extra_body
                p["extra_body"] = chat_tools_extra_body(
                    self.model, getattr(self, "api_protocol", ""), p["extra_body"],
                )
        else:
            # Don't leak tool_choice without tools — some endpoints 400 on it.
            overrides.pop("tool_choice", None)
        if stream:
            p["stream_options"] = {"include_usage": True}
        skip_cache_write = bool(overrides.pop("skip_cache_write", False))
        if "timeout" in overrides:
            raw_timeout = overrides.pop("timeout")
            if raw_timeout is None:
                p["timeout"] = None
            else:
                from utils.http.pool_utils import build_split_http_timeout

                split_timeout = build_split_http_timeout(raw_timeout)
                if split_timeout is not None:
                    p["timeout"] = split_timeout
        # Anything else the caller passed (e.g. logit_bias) goes
        # straight through to the SDK call.
        p.update(overrides)
        if getattr(self, "_omit_authorization", False):
            p["extra_headers"] = self._apply_keyless_extra_headers(p.get("extra_headers"))

        # Resolve {MASTER_NAME}/{LANLAN_NAME} placeholders that arrived
        # from plugin-supplied prompt fragments (cue text / nudge prompt /
        # plugin descriptions etc.) before the leak check and wire send.
        # The dialog LLM path resolves these in
        # ``main_logic.core._render_callback_inner_item``; brain pipeline
        # LLM calls don't go through that renderer, so without this step
        # the literal placeholder leaks all the way through.
        # ``set_active_character`` sets the contextvar at brain entry;
        # this reads + substitutes. No-op if no character is active
        # (e.g. callers outside the brain pipeline) — the leak check
        # below will then fire its WARNING the same as before.
        active = _active_character.get()
        if active is not None:
            master, character = active
            if master or character:
                p["messages"] = _substitute_character_placeholders(
                    p["messages"], master, character
                )

        slop_lang = _dialog_slop_lang.get()
        if slop_lang:
            try:
                from utils.slop_filter import apply_slop_reduction
                p["messages"] = apply_slop_reduction(p["messages"], slop_lang)
            except Exception:
                # Prompt-only rewriting is best effort and must not break an LLM call.
                pass

        # Body-level cache flag: stamp cache_control breakpoints onto the
        # leading system prefix (and optionally the latest non-ephemeral user
        # turn). Runs after placeholder substitution so marked text is already
        # resolved (while prefix_splits was computed before substitution so raw
        # string offsets stay exact), and before the leak check (which scans
        # list-of-parts content).
        if effective_enable_cache:
            if cache_conv_override is not _OPENAI_SENTINEL:
                effective_cache_conv = bool(cache_conv_override)
            elif explicit_cache_override is not _OPENAI_SENTINEL:
                # Passing explicit_cache=True alone requests BP1-only, matching create_chat_llm.
                effective_cache_conv = False
            else:
                effective_cache_conv = bool(getattr(self, "cache_conversation", False))
            if rolling_tail_override is not _OPENAI_SENTINEL:
                effective_rolling_tail = bool(rolling_tail_override) and not effective_cache_conv
            elif (
                explicit_cache_override is not _OPENAI_SENTINEL
                and cache_conv_override is _OPENAI_SENTINEL
            ):
                # Explicit BP1-only per-call override does not inherit instance rolling_tail=True.
                effective_rolling_tail = False
            else:
                effective_rolling_tail = (
                    bool(getattr(self, "rolling_tail", False)) and not effective_cache_conv
                )
            bp1_system_only = bool(
                (
                    explicit_cache_override is not _OPENAI_SENTINEL
                    or cache_conv_override is not _OPENAI_SENTINEL
                )
                and not effective_cache_conv
                and not effective_rolling_tail
            )
            p["messages"] = _inject_cache_control(
                p["messages"],
                cache_conversation=effective_cache_conv,
                rolling_tail=effective_rolling_tail,
                skip_cache_write=skip_cache_write,
                system_only=bp1_system_only,
                split_system_indices=split_system_indices,
                static_system_indices=static_system_indices,
                ephemeral_indices=ephemeral_indices,
            )
        elif (cache_rejected or explicit_disabled_by_override) and _has_openai_cache_control(
            p["messages"]
        ):
            p["messages"] = _strip_openai_cache_control(p["messages"])

        # Catch prompt-template leaks: literal {placeholder} that should have
        # been .format()-ed before reaching the wire. See
        # utils/llm_prompt_leak_check.py for the rationale and severity
        # contract (raise in tests, warn in prod).
        try:
            from utils import llm_prompt_leak_check
            llm_prompt_leak_check.check_messages_for_leaks(
                p["messages"], context=f"ChatOpenAI._params model={self.model}"
            )
        except AssertionError:
            raise
        except Exception:
            # Detector bugs must never break the LLM call itself.
            pass

        if "timeout" in p and isinstance(p["timeout"], (int, float)) and not isinstance(p["timeout"], bool):
            from utils.http.pool_utils import build_split_http_timeout

            resolved_timeout = build_split_http_timeout(p["timeout"])
            if resolved_timeout is None:
                p.pop("timeout", None)
            else:
                p["timeout"] = resolved_timeout

        # TEMPORARY: prompt audit log (env NEKO_LLM_PROMPT_AUDIT=1). Remove with
        # utils/llm_prompt_audit.py once budget tuning is done.
        try:
            from utils import llm_prompt_audit
            if llm_prompt_audit.is_enabled():
                llm_prompt_audit.record_llm_request(
                    model=self.model,
                    base_url=self.base_url,
                    params=p,
                    field_name=limit_field,
                    field_value=limit_value,
                )
        except Exception:
            # Audit hook is debug-only and must never bubble up — a broken
            # logger should not break LLM calls. Intentionally swallowed;
            # this whole try/except disappears when the audit module is
            # removed.
            pass
        return p

    def _ensure_not_closed(self) -> None:
        if getattr(self, "_closed", False):
            raise RuntimeError("Cannot send a request, as the client has been closed.")

    def _can_retry_without_cache_control(self, params: dict[str, Any], exc: BaseException) -> bool:
        """Return True when a 400/422 error warrants a single stripped retry for this request.

        Stateless across concurrent callers: each request's local ``downgraded``
        flag caps retries to at most one per call so concurrent in-flight
        requests can all recover cleanly on a cache-rejecting endpoint before
        ``_cache_control_rejected`` latches on the first successful fallback.
        """
        if not _has_openai_cache_control(params.get("messages")):
            return False
        if _is_cache_control_rejection(exc):
            return True
        status = getattr(exc, "status_code", None)
        if status not in (400, 422):
            return False
        low = str(exc).lower()
        return not any(
            marker in low
            for marker in (
                "context length",
                "too long",
                "maximum context",
                "token limit",
                "exceed",
                "input_schema",
                "api key",
                "unauthorized",
                "rate limit",
                "data_inspection_failed",
                "content_filter",
                "content management policy",
                "inappropriate content",
                "moderation",
            )
        )

    async def _acreate_with_cache_fallback(self, params: dict[str, Any]) -> Any:
        downgraded = False
        for _attempt in range(2):
            try:
                resp = await self._aclient.chat.completions.create(**params)
                if downgraded:
                    self._cache_control_rejected = True
                return resp
            except Exception as exc:
                if downgraded or not self._can_retry_without_cache_control(params, exc):
                    raise
                params = {
                    **params,
                    "messages": _strip_openai_cache_control(params["messages"]),
                }
                downgraded = True
        raise RuntimeError("unreachable cache fallback retry state")

    def _create_with_cache_fallback(self, params: dict[str, Any]) -> Any:
        downgraded = False
        for _attempt in range(2):
            try:
                resp = self._client.chat.completions.create(**params)
                if downgraded:
                    self._cache_control_rejected = True
                return resp
            except Exception as exc:
                if downgraded or not self._can_retry_without_cache_control(params, exc):
                    raise
                params = {
                    **params,
                    "messages": _strip_openai_cache_control(params["messages"]),
                }
                downgraded = True
        raise RuntimeError("unreachable cache fallback retry state")

    # --- sync / async invoke ---

    async def ainvoke(self, messages: Any, **overrides: Any) -> LLMResponse:
        """``overrides`` (e.g. ``max_completion_tokens=1100``) flow through
        ``_params()`` so concurrent callers on the same client don't
        clobber each other's budgets. See ``ainvoke_raw`` for details."""
        self._ensure_not_closed()
        resp = await self._acreate_with_cache_fallback(self._params(messages, **overrides))
        # Defensive read: some upstreams (e.g. free-agent-model) return valid nonempty choices
        # with message=None; direct .message.content would crash with NoneType.
        choice = resp.choices[0] if resp.choices else None
        msg = choice.message if choice else None
        content = strip_thinking_segments(getattr(msg, "content", None))
        finish_reason = getattr(choice, "finish_reason", None) if choice else None
        if finish_reason in (None, "stop") and (
            _has_explicit_output_safety_filter(resp, choice)
            or (
                not content
                and not getattr(msg, "tool_calls", None)
                and _has_openai_safety_filter_signal(resp, choice, msg)
            )
        ):
            finish_reason = "content_filter"
        usage_dict = _dump_usage(resp.usage)
        # Preserve only the signal if a gateway omits the finish reason.
        has_tools = bool(getattr(msg, "tool_calls", None) or getattr(msg, "function_call", None))
        return LLMResponse(
            content=content,
            response_metadata={
                **({"has_tool_calls": True} if has_tools else {}),
                "token_usage": usage_dict,
                "finish_reason": finish_reason,
            },
        )

    def invoke(self, messages: Any, **overrides: Any) -> LLMResponse:
        """Sync twin of ``ainvoke``. See its docstring for ``overrides``."""
        resp = self._create_with_cache_fallback(self._params(messages, **overrides))
        choice = resp.choices[0] if resp.choices else None
        msg = choice.message if choice else None
        content = strip_thinking_segments(getattr(msg, "content", None))
        finish_reason = getattr(choice, "finish_reason", None) if choice else None
        if finish_reason in (None, "stop") and (
            _has_explicit_output_safety_filter(resp, choice)
            or (
                not content
                and not getattr(msg, "tool_calls", None)
                and _has_openai_safety_filter_signal(resp, choice, msg)
            )
        ):
            finish_reason = "content_filter"
        usage_dict = _dump_usage(resp.usage)
        # Preserve only the signal if a gateway omits the finish reason.
        has_tools = bool(getattr(msg, "tool_calls", None) or getattr(msg, "function_call", None))
        return LLMResponse(
            content=content,
            response_metadata={
                **({"has_tool_calls": True} if has_tools else {}),
                "token_usage": usage_dict,
                "finish_reason": finish_reason,
            },
        )

    # --- raw-resp invoke (for callers needing reasoning_content / raw choices) ---

    async def ainvoke_raw(self, messages: Any, **overrides: Any):
        """Async invoke that returns the underlying SDK ChatCompletion
        response. Parameter routing still flows through `_params()`
        (Anthropic → max_tokens, others → max_completion_tokens). Use only
        when you need fields beyond `LLMResponse` (e.g. thinking models'
        ``reasoning_content``); prefer `ainvoke` otherwise.

        ``overrides`` lets the caller provide per-call values for
        ``max_completion_tokens`` / ``max_tokens`` / ``extra_body`` / SDK
        kwargs like ``timeout`` without touching ``self.*`` — required when
        a single client is shared across concurrent code paths."""
        self._ensure_not_closed()
        return await self._acreate_with_cache_fallback(
            self._params(messages, **overrides)
        )

    def invoke_raw(self, messages: Any, **overrides: Any):
        """Sync twin of `ainvoke_raw`. See its docstring for ``overrides``."""
        return self._create_with_cache_fallback(
            self._params(messages, **overrides)
        )

    # --- async streaming ---

    async def astream(
        self,
        messages: Any,
        *,
        before_cache_retry: Callable[[], Awaitable[bool]] | None = None,
        **overrides: Any,
    ) -> AsyncIterator[LLMStreamChunk]:
        """Stream chunks. Yields:

        - text-content chunks (``content`` non-empty)
        - tool_calls fragments (``tool_call_deltas`` non-None) — caller
          accumulates ``[].function.arguments`` per ``index`` until the
          chunk with ``finish_reason == "tool_calls"`` arrives, then runs
          the tools and appends a fresh assistant + tool turn before
          calling ``astream`` again.
        - terminal usage chunk

        ``before_cache_retry``: an endpoint that rejects ``cache_control``
        before the first chunk gets the same request once more without the
        markers. When given, it is awaited first; ``False`` vetoes that resend
        and the original error is raised instead.
        """
        self._ensure_not_closed()
        params = self._params(messages, stream=True, **overrides)
        yielded_any = False
        downgraded = False
        for _attempt in range(2):
            stream = None
            safety_filtered_seen = False
            try:
                stream = await self._aclient.chat.completions.create(**params)
                async for chunk in stream:
                    choice = chunk.choices[0] if chunk.choices else None
                    delta = choice.delta if choice else None
                    content = delta.content if delta and delta.content else ""
                    tool_call_deltas: list[dict] | None = None
                    if delta is not None:
                        raw_tool_calls = getattr(delta, "tool_calls", None) or []
                        if raw_tool_calls:
                            tool_call_deltas = []
                            for tc in raw_tool_calls:
                                # SDK objects → plain dicts. ``index`` ties fragments
                                # of the same call together across chunks.
                                fn = getattr(tc, "function", None)
                                frag = {
                                    "index": getattr(tc, "index", 0),
                                    "id": getattr(tc, "id", "") or "",
                                    "type": getattr(tc, "type", "function") or "function",
                                    "function": {
                                        "name": getattr(fn, "name", "") if fn else "",
                                        "arguments": getattr(fn, "arguments", "") if fn else "",
                                    },
                                }
                                # Nonstandard ``extra_content``: Gemini OpenAI-compatible
                                # endpoints (including lanlan.app overseas free routes) put thought_signature
                                # here and require verbatim return with the tool call next turn; dropping it
                                # consistently yields 400 INVALID_ARGUMENT. Pass through only, without parsing:
                                # preserve whatever other providers put here too.
                                extra_content = _plain_dict(getattr(tc, "extra_content", None))
                                if extra_content:
                                    frag["extra_content"] = extra_content
                                tool_call_deltas.append(frag)
                    # Thinking models place reasoning in nonstandard ``delta.reasoning_content``
                    # (openai-python BaseModel extra=allow permits unknown fields via
                    # getattr). Ordinary endpoints lack it; getattr returns None.
                    reasoning_content = (
                        getattr(delta, "reasoning_content", None) if delta else None
                    )
                    finish_reason = getattr(choice, "finish_reason", None) if choice else None
                    explicit_filter = _has_explicit_output_safety_filter(chunk, choice)
                    if finish_reason in (None, "stop") and (
                        explicit_filter
                        or (
                            not content
                            and not tool_call_deltas
                            and _has_openai_safety_filter_signal(chunk, choice, delta)
                        )
                    ):
                        finish_reason = "content_filter"
                    if finish_reason and finish_reason != "stop" and (
                        finish_reason == "content_filter"
                        or explicit_filter
                        or _has_openai_safety_filter_signal(chunk, choice, delta)
                    ):
                        safety_filtered_seen = True
                    elif (
                        safety_filtered_seen
                        and finish_reason == "stop"
                        and not tool_call_deltas
                    ):
                        finish_reason = "content_filter"
                    # Only present when the request asked for logprobs.
                    top_logprobs = top_logprobs_of(getattr(choice, "logprobs", None)) if choice else []
                    if not any(top_logprobs):
                        top_logprobs = []  # logprobs without top_logprobs: nothing to pass on
                    if content or tool_call_deltas or finish_reason or reasoning_content or top_logprobs:
                        if downgraded:
                            self._cache_control_rejected = True
                        yielded_any = True
                        yield LLMStreamChunk(
                            content=content,
                            tool_call_deltas=tool_call_deltas,
                            finish_reason=finish_reason,
                            reasoning_content=reasoning_content,
                            top_logprobs=top_logprobs or None,
                        )
                    # Terminal chunk with usage info (stream_options={"include_usage": True})
                    if chunk.usage is not None:
                        if downgraded:
                            self._cache_control_rejected = True
                        usage_dict = _dump_usage(chunk.usage)
                        yielded_any = True
                        yield LLMStreamChunk(
                            content="",
                            usage_metadata=usage_dict,
                            response_metadata={"token_usage": usage_dict},
                        )
                if downgraded:
                    self._cache_control_rejected = True
                return
            except Exception as exc:
                if (
                    yielded_any
                    or downgraded
                    or not self._can_retry_without_cache_control(params, exc)
                ):
                    raise
                # The retry resends the request built before the first attempt;
                # a caller whose request carries consent-bound content (screen
                # captures) may veto it, and then the original error stands.
                if before_cache_retry is not None and not await before_cache_retry():
                    raise
                params = {
                    **params,
                    "messages": _strip_openai_cache_control(params["messages"]),
                }
                downgraded = True
            finally:
                if stream is not None:
                    close_fn = getattr(stream, "aclose", None)
                    if not callable(close_fn):
                        close_fn = getattr(stream, "close", None)
                    if callable(close_fn):
                        try:
                            res = close_fn()
                            if inspect.isawaitable(res):
                                await res
                        except Exception:
                            # Best-effort stream cleanup on exit.
                            pass

    @staticmethod
    def collect_tool_calls(deltas_per_chunk: list[list[dict] | None]) -> list[ToolCallAggregate]:
        """Combine per-chunk tool_call deltas (in arrival order) into the
        final list of completed tool calls. Caller passes the
        ``tool_call_deltas`` field of every chunk in the order yielded.

        Multiple parallel calls are kept distinct via ``index`` (the OpenAI
        Chat Completions schema guarantees one ``index`` per call).

        ⚠️ Aggregation slots with an empty ``name`` are dropped — broken fragments
        produced by SDK bugs / prematurely interrupted streams / some small models.
        Written into the ``tool_calls`` history unfiltered, the next round's call
        would be rejected by the server as schema invalid. Dropping here lets the
        upper layer take the normal "the model called no tool this round" branch.
        """
        import logging as _logging
        _logger = _logging.getLogger(__name__)
        merged: dict[int, dict] = {}
        for fragments in deltas_per_chunk:
            if not fragments:
                continue
            for frag in fragments:
                idx = int(frag.get("index", 0))
                slot = merged.setdefault(
                    idx, {"id": "", "name": "", "arguments": "", "extra_content": None}
                )
                if frag.get("id"):
                    slot["id"] = frag["id"]
                fn = frag.get("function") or {}
                if fn.get("name"):
                    slot["name"] = fn["name"]
                if fn.get("arguments"):
                    slot["arguments"] += fn["arguments"]
                extra_content = frag.get("extra_content")
                if isinstance(extra_content, dict) and extra_content:
                    slot["extra_content"] = _merge_extra_content(
                        slot.get("extra_content"), extra_content
                    )
        out: list[ToolCallAggregate] = []
        for idx in sorted(merged.keys()):
            slot = merged[idx]
            if not slot["name"]:
                _logger.warning(
                    "ChatOpenAI.collect_tool_calls: dropping fragment with empty name "
                    "(idx=%d, id=%r) — likely a streaming SDK glitch",
                    idx, slot.get("id"),
                )
                continue
            out.append(ToolCallAggregate(
                index=idx,
                id=slot["id"],
                name=slot["name"],
                arguments=slot["arguments"],
                extra_content=slot.get("extra_content"),
            ))
        return out

    # --- model catalog ---

    async def alist_models(self, *, limit: int) -> list[dict[str, str]]:
        """List the endpoint's models via ``GET /models``, at most ``limit`` entries.

        Each entry carries ``id`` and, when the endpoint reports one, ``name``.
        """
        self._ensure_not_closed()
        models: list[dict[str, str]] = []
        extra_headers = self._apply_keyless_extra_headers(None)
        list_kwargs = {"extra_headers": extra_headers} if extra_headers else {}
        async for item in self._aclient.models.list(**list_kwargs):
            extra = getattr(item, "model_extra", None) or {}
            models.append({
                "id": str(getattr(item, "id", "") or ""),
                "name": str(extra.get("name") or ""),
            })
            if len(models) >= limit:
                break
        return models

    # --- resource management ---

    @property
    def is_closed(self) -> bool:
        """Whether the underlying async SDK client has been closed."""
        if getattr(self, "_closed", False):
            return True
        checker = getattr(self._aclient, "is_closed", None)
        if callable(checker):
            return bool(checker())
        return bool(checker) if isinstance(checker, bool) else False

    async def aclose(self) -> None:
        """Close underlying httpx clients (async path)."""
        import asyncio

        self._closed = True
        if getattr(self, "_borrowed_async_http", False):
            release = getattr(self, "_borrowed_http_release", None)
            self._borrowed_http_release = None
            close_task = None
            try:
                self._client.close()
            finally:
                if release is not None:
                    close_task = release(defer_close=True)
            self._client_finalizer.detach()
            if close_task is not None:
                await asyncio.shield(close_task)
        else:
            try:
                await self._aclient.close()
            finally:
                self._client.close()
            self._client_finalizer.detach()

    def close(self) -> None:
        """Close underlying httpx clients (sync path)."""
        self._closed = True
        self._client.close()
        release = getattr(self, "_borrowed_http_release", None)
        self._borrowed_http_release = None
        if getattr(self, "_borrowed_async_http", False):
            if release is not None:
                release()
        else:
            _close_async_openai_client_from_sync_best_effort(self._aclient)
        self._client_finalizer.detach()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.aclose()
