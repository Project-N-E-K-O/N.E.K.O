"""Framework-free domain service for Theater Market launches and story package imports.

Sunk out of ``main_routers/theater_market_router.py``. Manages launch TTL and
character-binding validation, remote pairing code acquisition, HashRouter URL
assembly, and transactional story package imports without importing ``fastapi``,
``starlette``, ``main_routers``, ``main_logic``, or ``app``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from services.theater.market_selection import market_story
from services.theater.numeric_v2_storage_transaction import run_storage_mutation
from services.theater.numeric_v2_store import numeric_v2_story_session_guard

DEFAULT_LAUNCH_TTL_SECONDS = 30 * 60
DEFAULT_MAX_LAUNCHES = 128
LOCAL_MARKET_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})
PUBLIC_LAUNCH_FIELDS = (
    "request_id",
    "phase",
    "reason",
    "story_id",
    "character_id",
)


@dataclass(frozen=True)
class TheaterStorageHooks:
    """Late-bound storage and registry callbacks injected by the router host."""

    get_character_id: Callable[[], str]
    get_config: Callable[[], Any]
    load_registry: Callable[[Any], Awaitable[Any]]
    numeric_root: Callable[[Any], Any]
    assert_story_recovered: Callable[[Any, str], None]
    assert_writable: Callable[[Any, str], Awaitable[None]]
    write_transaction: Callable[[Any, Any], Any]


class TheaterMarketError(Exception):
    """Domain error carrying a stable theater-market reason code and HTTP status."""

    def __init__(self, reason: str, status_code: int) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status_code = status_code


def is_local_market_hostname(hostname: str | None) -> bool:
    """Return True only for direct loopback hostnames permitted to launch Market pairing."""
    return hostname in LOCAL_MARKET_HOSTNAMES


def prune_launches(
    launches: dict[str, dict[str, Any]],
    *,
    now: float | None = None,
) -> None:
    """Remove expired theater-market launch entries in place."""
    current = time.monotonic() if now is None else now
    for key in list(launches):
        if launches[key]["expires"] < current:
            del launches[key]


def get_active_launch(
    launches: dict[str, dict[str, Any]],
    request_id: str,
    *,
    get_current_character_id: Callable[[], str],
    now: float | None = None,
) -> dict[str, Any]:
    """Return an active launch entry bound to the current character or raise ValueError."""
    prune_launches(launches, now=now)
    value = launches.get(request_id)
    if value is None:
        raise ValueError("theater_market_request_expired")
    if value["character_id"] != get_current_character_id():
        raise ValueError("catgirl_changed_requires_new_session")
    return value


def public_launch_view(value: Mapping[str, Any]) -> dict[str, Any]:
    """Project a launch state record to its public API fields."""
    return {key: value.get(key) for key in PUBLIC_LAUNCH_FIELDS}


def build_market_launch_url(
    market_web_url: str,
    *,
    selection: Mapping[str, Any] | None,
    origin: str,
    code: str,
    request_id: str,
) -> str:
    """Assemble the Market HashRouter URL carrying the pairing parameters."""
    path = (
        f"/shares/{selection['id']}?kind=theater&neko_auto=1"
        if selection
        else "/theater"
    )
    fragment = urlencode(
        {
            "neko_origin": origin,
            "neko_code": code,
            "neko_request": request_id,
        }
    )
    # Market currently uses HashRouter; pairing lives in that route's query.
    separator = "&" if "?" in path else "?"
    return market_web_url.rstrip("/") + "/#" + path + separator + fragment


async def resolve_launch_selection(
    payload: Mapping[str, Any],
    *,
    market_story_fn: Callable[..., Awaitable[dict[str, Any]]] = market_story,
) -> dict[str, Any] | None:
    """Resolve an explicit share or random story selection from the public Market API."""
    if payload.get("share_id") is not None:
        selection = await market_story_fn(int(payload["share_id"]))
        if (
            selection["revision"] != payload.get("revision")
            or selection["file_sha256"] != payload.get("file_sha256")
        ):
            raise ValueError("theater_market_file_changed")
        return selection
    if payload.get("random") is True:
        return await market_story_fn()
    return None


async def request_market_pair_code() -> str:
    """Request a one-time pairing code from the running Plugin Server over loopback."""
    # Pairing is issued by the running Plugin Server, never its re-imported module.
    from config import network
    from utils.internal_http_client import internal_service_event_hooks
    import httpx2 as httpx

    plugin_base = network.resolve_user_plugin_base()
    async with httpx.AsyncClient(
        timeout=8.0,
        proxy=None,
        trust_env=False,
        event_hooks=internal_service_event_hooks(),
    ) as client:
        pair = await client.post(
            f"{plugin_base}/market/pair-code",
            headers={"Origin": plugin_base},
        )
        pair.raise_for_status()
        return pair.json()["one_time_code"]


async def create_market_launch(
    *,
    launches: dict[str, dict[str, Any]],
    hostname: str | None,
    origin: str,
    payload: Mapping[str, Any],
    get_character_id: Callable[[], str],
    market_story_fn: Callable[..., Awaitable[dict[str, Any]]] = market_story,
    pair_code_fn: Callable[[], Awaitable[str]] = request_market_pair_code,
    max_launches: int = DEFAULT_MAX_LAUNCHES,
    ttl_seconds: float = DEFAULT_LAUNCH_TTL_SECONDS,
    now_fn: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Validate loopback/capacity limits, pair with Plugin Server, and register a launch."""
    if not is_local_market_hostname(hostname):
        raise TheaterMarketError("theater_market_local_required", 400)
    current_time = now_fn if now_fn is not None else time.monotonic
    prune_launches(launches, now=current_time())
    if len(launches) >= max_launches:
        raise TheaterMarketError("theater_market_busy", 429)
    character_id = get_character_id()
    try:
        selection = await resolve_launch_selection(
            payload, market_story_fn=market_story_fn
        )
        from utils import market_config

        code = await pair_code_fn()
        request_id = secrets.token_urlsafe(24)
        url = build_market_launch_url(
            market_config.get_market_web_url(),
            selection=selection,
            origin=origin,
            code=code,
            request_id=request_id,
        )
        value: dict[str, Any] = {
            "request_id": request_id,
            "character_id": character_id,
            "phase": "browsing",
            "selection": selection,
            "lock": asyncio.Lock(),
            "expires": current_time() + ttl_seconds,
        }
        launches[request_id] = value
        return {"ok": True, **public_launch_view(value), "url": url}
    except Exception as error:
        if isinstance(error, (asyncio.CancelledError, KeyboardInterrupt)):
            raise
        reason = str(error) if isinstance(error, ValueError) else "theater_market_unavailable"
        raise TheaterMarketError(reason, 502) from error


async def import_market_story_package(
    *,
    launches: dict[str, dict[str, Any]],
    launch: dict[str, Any],
    request_id: str,
    raw: bytes | bytearray,
    share_id: int,
    revision: int,
    file_sha256: str,
    hooks: TheaterStorageHooks,
    market_story_fn: Callable[..., Awaitable[dict[str, Any]]] = market_story,
    character_lock: Any = None,
    storage_mutation_runner: Callable[..., Awaitable[Any]] = run_storage_mutation,
    story_session_guard: Callable[..., Any] = numeric_v2_story_session_guard,
    validate_launch: Callable[[], dict[str, Any]] | None = None,
    now_fn: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Verify hash and remote descriptor, compile off-loop, and import a story package."""
    current_time = now_fn if now_fn is not None else time.monotonic
    revalidate = (
        validate_launch
        if validate_launch is not None
        else lambda: get_active_launch(
            launches,
            request_id,
            get_current_character_id=hooks.get_character_id,
            now=current_time(),
        )
    )
    if hashlib.sha256(raw).hexdigest() != file_sha256:
        raise TheaterMarketError("theater_market_hash_mismatch", 422)
    selected = await market_story_fn(share_id)
    if (
        selected["revision"] != revision
        or selected["file_sha256"] != file_sha256
        or selected["byte_size"] != len(raw)
    ):
        raise TheaterMarketError("theater_market_file_changed", 409)
    async with launch["lock"]:
        revalidate()
        if launch["selection"] and launch["selection"] != selected:
            raise TheaterMarketError("theater_market_selection_changed", 409)
        if launch["phase"] != "browsing":
            return {"ok": True, **public_launch_view(launch)}
        config = hooks.get_config()
        registry = await hooks.load_registry(config)
        try:
            package = json.loads(raw)
        except (ValueError, RecursionError):
            raise TheaterMarketError("numeric_story_package_invalid_json", 422) from None
        compiled = await asyncio.to_thread(registry.compile_for_import, package)
        if character_lock is None:
            from utils import character_memory

            resolved_lock = character_memory.character_config_mutation_lock
        else:
            resolved_lock = character_lock
        async with resolved_lock, story_session_guard(
            hooks.numeric_root(config), compiled.story_id
        ):
            revalidate()
            hooks.assert_story_recovered(registry, compiled.story_id)
            if await asyncio.to_thread(registry.package_file_exists, compiled.story_id):
                existing_raw = await asyncio.to_thread(
                    registry.package_path(compiled.story_id).read_text,
                    encoding="utf-8",
                )
                existing_compiled = await asyncio.to_thread(
                    lambda: registry.compile_for_import(json.loads(existing_raw))
                )
                if existing_compiled.package_hash != compiled.package_hash:
                    raise TheaterMarketError("numeric_story_exists", 409)
            else:
                await hooks.assert_writable(config, "packages")
                await storage_mutation_runner(
                    hooks.write_transaction(config, registry.root.parent.parent),
                    registry.import_package,
                    compiled.story,
                )
        launch.update(
            selection=selected, story_id=compiled.story_id, phase="imported"
        )
        return {"ok": True, **public_launch_view(launch)}
