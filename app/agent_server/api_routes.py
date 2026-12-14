# -*- coding: utf-8 -*-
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

"""Agent control and intent-restore endpoints."""

from .api_shared import (  # noqa: F401
    Any,
    Dict,
    HTTPException,
    List,
    Modules,
    Optional,
    USER_PLUGIN_SERVER_PORT,
    _agent_flags_snapshot,
    _browser_dependency_status,
    _bump_state_revision,
    _close_browser,
    _collect_agent_status_snapshot,
    _create_tracked_task,
    _emit_agent_status_update,
    _ensure_plugin_lifecycle_started,
    _ensure_plugin_lifecycle_stopped,
    _browser_availability,
    _keyboard_mouse_availability,
    _model_images_status,
    _put_switch_off,
    _refresh_tool_capabilities,
    _refresh_tool_capabilities_and_tell,
    _set_capability,
    _capability_ticket_now,
    _capability_latest_answer,
    MODEL_SETUP_REASONS,
    app,
    asyncio,
    builtin_provider,
    httpx,
    hud,
    json,
    logger,
    os,
    restore_hud,
    stop_everything,
    sys,
    time,
    uuid,
)
from .api_runtime import (  # noqa: F401
    _agent_master_enabled,
    _check_agent_api_gate,
    _handle_voice_transcript_request,
    _on_session_event,
    _user_plugins_enabled,
    _voice_transcript_plugin_gate_reason,
    cancel_task,
    forget_turns_for_task_agents,
    complete_deferred_task,
    get_task,
    health,
    nekopower_brief,
    nekopower_dispatch,
    nekopower_query,
    shutdown,
    startup,
)


@app.get("/agent/flags")
async def get_agent_flags():
    """Get the current agent flags state (for frontend sync)"""
    note = Modules.notification
    # Read-once notification
    if Modules.notification:
        Modules.notification = None

    return {
        "success": True,
        "agent_flags": _agent_flags_snapshot(),
        "analyzer_enabled": Modules.analyzer_enabled,
        "agent_api_gate": _check_agent_api_gate(),
        "revision": Modules.state_revision,
        # False until the startup replay of the saved switches has finished, so the
        # page can tell "not replayed yet" apart from "switched off".
        "intent_restore_finished": _intent_restore_finished,
        # The saved switch intents. A switch the backend put off after a failed
        # start keeps its intent; one the user switched off has it False.
        "intent": _agent_intent_snapshot(),
        "notification": note
    }


def _agent_intent_snapshot() -> Dict[str, bool]:
    from app.agent_runtime_intent import load_intent

    try:
        return dict(load_intent() or {})
    except Exception as exc:
        logger.warning("[Agent] reading the saved switch intent failed (exc_type=%s)", type(exc).__name__)
        return {}


@app.get("/agent/state")
async def get_agent_state():
    # A page opened right after a restart finds what was left under way.
    await restore_hud()
    snapshot = _collect_agent_status_snapshot()
    return {"success": True, "snapshot": snapshot}


_USER_PLUGIN_REGISTRY_CHECK_ATTEMPTS = 4
_USER_PLUGIN_REGISTRY_CHECK_INTERVAL_S = 0.75
_USER_PLUGIN_REGISTRY_CHECK_TIMEOUT_S = 8.0
_USER_PLUGIN_REGISTRY_CHECK_MAX_DURATION_S = 12.0
_USER_PLUGIN_EMPTY_CONFIRMATIONS = 3
# What the task that brings the plugins up answers when it is not the one to say (``_bg_plugin_enable``):
# a newer toggle took its generation over, or the plugin server did not answer in time. A task agent that
# asked for the plugins reads these (``nekopower_mount``): the first is followed to the newer task.
PLUGIN_ENABLE_SUPERSEDED = "plugin state changed while starting"
PLUGIN_ENABLE_UNAVAILABLE = "the plugin server did not respond in time"


async def _check_user_plugin_registry_readiness() -> Dict[str, Any]:
    """Classify the embedded plugin registry without conflating failures with emptiness.

    ``GET /plugins`` is deliberately richer than a health endpoint: it may wait
    for runtime-state locks and render metadata/i18n for every registered
    plugin.  A short client timeout therefore means "registry unavailable",
    not "there are no plugins".  Only repeated, structurally valid HTTP 200
    responses containing an empty plugin list are authoritative enough to
    return ``empty``.
    """
    empty_responses = 0
    last_error = "no valid response"
    timeout = httpx.Timeout(
        _USER_PLUGIN_REGISTRY_CHECK_TIMEOUT_S,
        connect=min(2.0, _USER_PLUGIN_REGISTRY_CHECK_TIMEOUT_S),
    )

    try:
        from utils.internal_http_client import internal_service_event_hooks

        async with httpx.AsyncClient(
            timeout=timeout,
            proxy=None,
            trust_env=False,
            event_hooks=internal_service_event_hooks(),
        ) as client:
            async with asyncio.timeout(_USER_PLUGIN_REGISTRY_CHECK_MAX_DURATION_S):
                for attempt in range(_USER_PLUGIN_REGISTRY_CHECK_ATTEMPTS):
                    await asyncio.sleep(_USER_PLUGIN_REGISTRY_CHECK_INTERVAL_S)
                    try:
                        response = await client.get(
                            f"http://127.0.0.1:{USER_PLUGIN_SERVER_PORT}/plugins"
                        )
                    except Exception as exc:
                        last_error = f"{type(exc).__name__}: {exc}"
                        logger.warning(
                            "[Agent] UserPlugin registry check %d/%d failed: %s",
                            attempt + 1,
                            _USER_PLUGIN_REGISTRY_CHECK_ATTEMPTS,
                            last_error,
                        )
                        continue

                    if response.status_code != 200:
                        last_error = f"HTTP {response.status_code}"
                        logger.warning(
                            "[Agent] UserPlugin registry check %d/%d returned %s",
                            attempt + 1,
                            _USER_PLUGIN_REGISTRY_CHECK_ATTEMPTS,
                            last_error,
                        )
                        continue

                    try:
                        payload = response.json()
                    except Exception as exc:
                        last_error = f"invalid JSON ({type(exc).__name__})"
                        logger.warning(
                            "[Agent] UserPlugin registry check %d/%d returned %s",
                            attempt + 1,
                            _USER_PLUGIN_REGISTRY_CHECK_ATTEMPTS,
                            last_error,
                        )
                        continue

                    plugins = payload.get("plugins") if isinstance(payload, dict) else None
                    if not isinstance(plugins, list):
                        last_error = "invalid plugins payload"
                        logger.warning(
                            "[Agent] UserPlugin registry check %d/%d returned %s",
                            attempt + 1,
                            _USER_PLUGIN_REGISTRY_CHECK_ATTEMPTS,
                            last_error,
                        )
                        continue

                    if plugins:
                        return {
                            "status": "ready",
                            "plugin_count": len(plugins),
                            "empty_responses": empty_responses,
                            "last_error": "",
                        }

                    empty_responses += 1
                    last_error = "empty plugin list"
                    if empty_responses >= _USER_PLUGIN_EMPTY_CONFIRMATIONS:
                        return {
                            "status": "empty",
                            "plugin_count": 0,
                            "empty_responses": empty_responses,
                            "last_error": last_error,
                        }
    except TimeoutError:
        last_error = (
            "overall timeout "
            f"({_USER_PLUGIN_REGISTRY_CHECK_MAX_DURATION_S:g}s)"
        )
        logger.warning("[Agent] UserPlugin registry check reached %s", last_error)
    except Exception as exc:
        last_error = f"{type(exc).__name__}: {exc}"
        logger.warning("[Agent] UserPlugin registry client failed: %s", last_error)

    return {
        "status": "unavailable",
        "plugin_count": 0,
        "empty_responses": empty_responses,
        "last_error": last_error,
    }


async def _apply_browser_flag(
    *,
    requested: Any,
    flag_key: str,
    capability_key: str,
    seq_attr: str,
    lifecycle_seq: int,
    conditional_enable: bool,
    old_enabled: bool,
    close_reason: Optional[str],
    track: str,
    leave_window: bool,
    approval_stands: Any,
    note_written: Any,
) -> int:
    """Apply a browser-track sub-switch toggle cleanly across both everyday and headless tracks."""
    if isinstance(requested, bool):
        if requested:
            started = _capability_ticket_now()
            # The model set up as well as a browser found: the configuration
            # may have changed while an earlier part of this request waited.
            dependency_ready, dependency_error = await asyncio.to_thread(_browser_availability)
            if getattr(Modules, seq_attr) != lifecycle_seq:
                # The switch was set anew while this one looked for a
                # browser: that later setting stands.
                logger.info("[Agent] %s enable request overtaken by a later one; left as it is", capability_key)
            elif not approval_stands():
                # Looked at with nothing awaited between it and the write below.
                logger.info("[Agent] %s enable skipped: the approval no longer stands", capability_key)
            elif conditional_enable and Modules.agent_flags.get(flag_key, False):
                # Turned on meanwhile by someone else (the user at the panel): left as it is.
                logger.info("[Agent] %s already on while a conditional request waited; left as it is", capability_key)
            else:
                ready, reason = dependency_ready, dependency_error
                if not _set_capability(capability_key, ready, reason, started=started):
                    # A check that started later (the configuration saved
                    # meanwhile, say) has written its answer: that one decides.
                    current = _capability_latest_answer(capability_key)
                    ready, reason = bool(current.get("ready")), current.get("reason") or "unknown"
                if ready:
                    if conditional_enable:
                        # Takes its place in the order now, as the write is made (a close that
                        # was meant for an earlier setting then finds it is not its own).
                        lifecycle_seq = getattr(Modules, seq_attr) + 1
                        setattr(Modules, seq_attr, lifecycle_seq)
                        note_written()
                    Modules.agent_flags[flag_key] = True
                else:
                    _put_switch_off(flag_key)
                    Modules.notification = json.dumps({"code": "AGENT_BU_UNAVAILABLE", "details": {"reason_code": reason}})
        else:
            if getattr(Modules, seq_attr) == lifecycle_seq:
                _put_switch_off(flag_key)
            else:
                logger.info("[Agent] %s disable overtaken by a later setting; left as it is", capability_key)

    # Explicit disable and automatic gate demotion: an everyday browser the tools
    # started that shows a window is left to the user (kept from this application's
    # own ports); one without a window or a headless browser is closed all the same.
    superseded = requested is False and getattr(Modules, seq_attr) != lifecycle_seq
    if not superseded and (requested is False or (old_enabled and not Modules.agent_flags.get(flag_key, False))):
        _create_tracked_task(
            _close_browser(
                capability_reason=close_reason,
                expected_lifecycle_seq=lifecycle_seq,
                leave_window=leave_window,
                track=track,
            )
        )
    return lifecycle_seq


def _demote_unready_browser_flag(
    flag_key: str,
    capability_key: str,
    seq_attr: str,
    bumped: bool,
    old_enabled: bool,
    lifecycle_seq: int,
    reason: str,
) -> tuple[int, str, None]:
    """Turn off an LLM-coupled browser sub-switch when the agent API gate is not ready."""
    if not bumped and old_enabled:
        lifecycle_seq = getattr(Modules, seq_attr) + 1
        setattr(Modules, seq_attr, lifecycle_seq)
    _put_switch_off(flag_key)
    _set_capability(capability_key, False, reason)
    return lifecycle_seq, reason, None


@app.post("/agent/flags")
async def set_agent_flags(payload: Dict[str, Any]):
    lanlan_name = (payload or {}).get("lanlan_name")
    cf = (payload or {}).get("computer_use_enabled")
    bf = (payload or {}).get("browser_use_enabled")
    hf = (payload or {}).get("headless_browser_enabled")
    uf = (payload or {}).get("user_plugin_enabled")
    # ``_persist_intent`` (default True) gates whether this call writes the
    # user's intent to ``agent_runtime_intent.json``. The restore path replays
    # past intents through this same function with ``_persist_intent=False``
    # so the replay doesn't re-write what it's reading.
    persist_intent = bool((payload or {}).get("_persist_intent", True))
    # ``_still_valid`` (an in-process callable, never part of a request body): the user's
    # answer to a task agent's request may stop standing while the checks below are
    # awaited. A switch is not written once it no longer stands; nothing is switched off
    # for it either (the switch was off when the request came).
    still_valid = (payload or {}).get("_still_valid")
    # ``_on_written`` (in-process, with ``_still_valid``): called as such a request writes a switch
    # itself, not when it finds it on or leaves it to a later setting. Whoever asked can then tell,
    # should the answer stop standing after the write, a switch it turned on from one it did not.
    on_written = (payload or {}).get("_on_written")

    def _approval_stands() -> bool:
        return not callable(still_valid) or bool(still_valid())

    def _note_written() -> None:
        if callable(on_written):
            on_written()

    if callable(still_valid) and not _approval_stands():
        # Already stale at the door: nothing is touched, no later toggle is overtaken by it.
        return {"success": True, "agent_flags": _agent_flags_snapshot()}
    # Agent API gate: if any agent sub-feature is being enabled, gate must pass.
    gate = _check_agent_api_gate()
    changed = False
    old_flags = dict(Modules.agent_flags)
    old_analyzer_enabled = bool(Modules.analyzer_enabled)
    browser_use_close_reason: Optional[str] = None
    headless_browser_close_reason: Optional[str] = None
    # A request that turns something on for a task agent (``_still_valid`` given) does not
    # take a place in the order of the switch's settings until it writes the switch: one
    # that fell meanwhile must not overtake a toggle the user made while it waited. A later
    # setting still overtakes it, as ever.
    conditional = callable(still_valid)
    conditional_bf = conditional and bf is True
    conditional_hf = conditional and hf is True
    conditional_cf = conditional and cf is True
    conditional_uf = conditional and uf is True
    browser_use_lifecycle_seq = Modules.browser_use_lifecycle_seq
    bumped_bf = isinstance(bf, bool) and not conditional_bf
    if bumped_bf:
        Modules.browser_use_lifecycle_seq += 1
        browser_use_lifecycle_seq = Modules.browser_use_lifecycle_seq
    headless_browser_lifecycle_seq = Modules.headless_browser_lifecycle_seq
    bumped_hf = isinstance(hf, bool) and not conditional_hf
    if bumped_hf:
        Modules.headless_browser_lifecycle_seq += 1
        headless_browser_lifecycle_seq = Modules.headless_browser_lifecycle_seq
    user_plugin_lifecycle_seq = Modules.user_plugin_lifecycle_seq
    bumped_cf = isinstance(cf, bool) and not conditional_cf
    if bumped_cf:
        Modules.computer_use_switch_seq += 1
    computer_use_switch_seq = Modules.computer_use_switch_seq
    if isinstance(uf, bool) and not conditional_uf:
        Modules.user_plugin_lifecycle_seq += 1
        user_plugin_lifecycle_seq = Modules.user_plugin_lifecycle_seq
    # Agent LLM gate fail (endpoint/key not configured) blocks **only** the
    # LLM-dependent sub flags. ``user_plugin_enabled`` runs entirely on
    # the plugin lifecycle (no agent LLM involved) so the gate must not
    # short-circuit its toggle path — historically this branch reset every
    # flag and early-returned, which silently swallowed legitimate user_plugin
    # enable/disable requests whenever the user hadn't configured an agent
    # endpoint. Here we instead cancel just the LLM-coupled requests by
    # nullifying them, then fall through to the per-flag handling so uf still
    # processes normally.
    if gate.get("ready") is not True and any(x is True for x in (cf, bf, hf)):
        first_reason = (gate.get("reasons") or ["AGENT_ENDPOINT_NOT_CONFIGURED"])[0]
        if cf is not False:
            if not bumped_cf:
                Modules.computer_use_switch_seq += 1
                computer_use_switch_seq = Modules.computer_use_switch_seq
            _put_switch_off("computer_use_enabled")
            _set_capability("computer_use", False, first_reason)
            cf = None
        if bf is not False:
            browser_use_lifecycle_seq, browser_use_close_reason, bf = _demote_unready_browser_flag(
                "browser_use_enabled",
                "browser_use",
                "browser_use_lifecycle_seq",
                bumped_bf,
                old_flags.get("browser_use_enabled", False),
                browser_use_lifecycle_seq,
                first_reason,
            )
        if hf is not False:
            headless_browser_lifecycle_seq, headless_browser_close_reason, hf = _demote_unready_browser_flag(
                "headless_browser_enabled",
                "headless_browser",
                "headless_browser_lifecycle_seq",
                bumped_hf,
                old_flags.get("headless_browser_enabled", False),
                headless_browser_lifecycle_seq,
                first_reason,
            )

    prev_up = Modules.agent_flags.get("user_plugin_enabled", False)

    # 1. Handle Computer Use Flag with Capability Check. Whether the tools
    # can be used is what is filled in and what is on this computer; the
    # agent model is not asked anything (a model that does not answer shows
    # when a task agent first uses it, and is reported with its reason).
    if isinstance(cf, bool):
        if cf: # Attempting to enable
            started = _capability_ticket_now()
            try:
                avail = await asyncio.to_thread(_keyboard_mouse_availability)
                failed: Optional[Exception] = None
            except Exception as e:
                avail, failed = None, e
            if Modules.computer_use_switch_seq != computer_use_switch_seq:
                # The switch was set anew while this one waited for the
                # check: that later setting stands.
                logger.info("[Agent] Computer Use enable request overtaken by a later one; left as it is")
            elif not _approval_stands():
                # Looked at with nothing awaited between it and the write below.
                logger.info("[Agent] Computer Use enable skipped: the approval no longer stands")
            elif conditional_cf and Modules.agent_flags.get("computer_use_enabled", False):
                # Turned on meanwhile by someone else (the user at the panel): left as it is.
                logger.info("[Agent] Computer Use already on while a conditional request waited; left as it is")
            elif failed is not None:
                _put_switch_off("computer_use_enabled")
                Modules.notification = json.dumps({"code": "AGENT_CU_ENABLE_FAILED", "details": {"error": str(failed)}})
                logger.error(f"[Agent] Cannot enable Computer Use: Check failed {failed}")
            else:
                reasons = avail.get('reasons', []) if isinstance(avail, dict) else []
                ready = bool(avail.get("ready")) if isinstance(avail, dict) else False
                reason = reasons[0] if reasons else "unknown"
                if not _set_capability("computer_use", ready, reasons[0] if reasons else "", started=started):
                    # A check that started later (the configuration saved
                    # meanwhile, say) has written its answer: that one decides.
                    current = _capability_latest_answer("computer_use")
                    ready, reason = bool(current.get("ready")), current.get("reason") or "unknown"
                if ready:
                    if conditional_cf:
                        # Takes its place in the order now, as the write is made.
                        Modules.computer_use_switch_seq += 1
                        computer_use_switch_seq = Modules.computer_use_switch_seq
                        _note_written()
                    Modules.agent_flags["computer_use_enabled"] = True
                else:
                    _put_switch_off("computer_use_enabled")
                    Modules.notification = json.dumps({"code": "AGENT_CU_UNAVAILABLE", "details": {"reason_code": reason}})
                    logger.warning(f"[Agent] Cannot enable Computer Use: {reason}")
        else: # Disabling
            _put_switch_off("computer_use_enabled")

    # 2.5. Handle Everyday Browser Use and Silent Headless Browser Flags
    browser_use_lifecycle_seq = await _apply_browser_flag(
        requested=bf,
        flag_key="browser_use_enabled",
        capability_key="browser_use",
        seq_attr="browser_use_lifecycle_seq",
        lifecycle_seq=browser_use_lifecycle_seq,
        conditional_enable=conditional_bf,
        old_enabled=old_flags.get("browser_use_enabled", False),
        close_reason=browser_use_close_reason,
        track="browser",
        leave_window=True,
        approval_stands=_approval_stands,
        note_written=_note_written,
    )
    headless_browser_lifecycle_seq = await _apply_browser_flag(
        requested=hf,
        flag_key="headless_browser_enabled",
        capability_key="headless_browser",
        seq_attr="headless_browser_lifecycle_seq",
        lifecycle_seq=headless_browser_lifecycle_seq,
        conditional_enable=conditional_hf,
        old_enabled=old_flags.get("headless_browser_enabled", False),
        close_reason=headless_browser_close_reason,
        track="headless_browser",
        leave_window=False,
        approval_stands=_approval_stands,
        note_written=_note_written,
    )

    if isinstance(uf, bool):
        if Modules.user_plugin_lifecycle_seq != user_plugin_lifecycle_seq:
            logger.info("[Agent] UserPlugin toggle request overtaken by a later one; left as it is")
        elif uf and not _approval_stands():
            logger.info("[Agent] UserPlugin enable skipped: the approval no longer stands")
        elif uf:  # Attempting to enable UserPlugin — non-blocking (like CUA)
            if conditional_uf:
                Modules.user_plugin_lifecycle_seq += 1
                user_plugin_lifecycle_seq = Modules.user_plugin_lifecycle_seq
                if not Modules.agent_flags.get("user_plugin_enabled", False):
                    # Only a switch this request puts from off to on: a start tried again with the
                    # switch on already (someone else's, say, after a registry that did not answer)
                    # is not this request's write.
                    _note_written()
            Modules.agent_flags["user_plugin_enabled"] = True
            Modules.notification = json.dumps({"code": "AGENT_UP_ENABLED_CHECKING"})

            async def _bg_plugin_enable() -> tuple[bool, str]:
                _ln = lanlan_name

                def _owns_generation() -> bool:
                    return user_plugin_lifecycle_seq == Modules.user_plugin_lifecycle_seq

                def _may_start_generation() -> bool:
                    return (
                        _owns_generation()
                        and Modules.analyzer_enabled
                        and Modules.agent_flags.get("user_plugin_enabled", False)
                    )

                try:
                    if not Modules.analyzer_enabled:
                        Modules.notification = ""
                        _set_capability("user_plugin", True, "")
                        logger.info(
                            "[Agent] UserPlugin enable deferred until the master switch is ON"
                        )
                        return False, "NekoPower is switched off"

                    started = await _ensure_plugin_lifecycle_started(
                        should_start=_may_start_generation
                    )
                    if not _owns_generation():
                        return False, PLUGIN_ENABLE_SUPERSEDED
                    if not Modules.analyzer_enabled:
                        return False, "NekoPower is switched off"
                    if not started:
                        _put_switch_off("user_plugin_enabled")
                        Modules.notification = json.dumps({"code": "AGENT_PLUGIN_SERVER_ERROR"})
                        logger.warning("[Agent] Cannot enable UserPlugin: lifecycle startup failed")
                        return False, "the plugin server failed to start"

                    registry = await _check_user_plugin_registry_readiness()
                    if not _owns_generation():
                        return False, PLUGIN_ENABLE_SUPERSEDED

                    registry_status = registry.get("status")
                    if registry_status == "empty":
                        _put_switch_off("user_plugin_enabled")
                        Modules.notification = json.dumps({"code": "AGENT_NO_PLUGINS_FOUND"})
                        logger.warning(
                            "[Agent] Cannot enable UserPlugin: registry confirmed empty "
                            "(%d valid empty responses)",
                            registry.get("empty_responses", 0),
                        )
                        await _ensure_plugin_lifecycle_stopped(should_stop=_owns_generation)
                        return False, "no plugins are installed or enabled"
                    elif registry_status == "ready":
                        _set_capability("user_plugin", True, "")
                        logger.info(
                            "[Agent] UserPlugin lifecycle ready (%d plugins)",
                            registry.get("plugin_count", 0),
                        )
                        return True, ""
                    else:
                        # A slow or temporarily unreachable registry is not an
                        # authoritative empty registry.  Preserve the user's ON
                        # intent so the provider can recover on a later request.
                        _set_capability("user_plugin", True, "")
                        Modules.notification = json.dumps({"code": "AGENT_PLUGIN_SERVER_ERROR"})
                        logger.warning(
                            "[Agent] UserPlugin registry unavailable within %.1fs; "
                            "keeping user_plugin_enabled ON for recovery "
                            "(empty_responses=%d, last_error=%s)",
                            _USER_PLUGIN_REGISTRY_CHECK_MAX_DURATION_S,
                            registry.get("empty_responses", 0),
                            registry.get("last_error", "unknown"),
                        )
                        return False, PLUGIN_ENABLE_UNAVAILABLE
                except Exception as exc:
                    if _owns_generation():
                        _put_switch_off("user_plugin_enabled")
                        Modules.notification = json.dumps({"code": "AGENT_PLUGIN_SERVER_ERROR"})
                        logger.error("[Agent] Background plugin enable failed: %s", exc)
                    return False, "starting the plugin server failed"
                finally:
                    if _owns_generation():
                        _bump_state_revision()
                        await _emit_agent_status_update(lanlan_name=_ln)

            _bg = asyncio.create_task(_bg_plugin_enable())
            Modules.user_plugin_enable_task = _bg
            # Handed to whoever asked for it before anything is awaited again: the global may be
            # another task by the time this call returns (a task agent that asked for the plugins
            # waits for the one its own call made).
            on_plugin_task = (payload or {}).get("_on_plugin_task")
            if callable(on_plugin_task):
                on_plugin_task(_bg)
            Modules._persistent_tasks.add(_bg)
            _bg.add_done_callback(Modules._persistent_tasks.discard)
        else:  # Disabling UserPlugin — non-blocking
            Modules.user_plugin_enable_task = None
            _put_switch_off("user_plugin_enabled")
            _set_capability("user_plugin", True, "")

            async def _bg_plugin_disable():
                def _owns_disabled_generation() -> bool:
                    return (
                        user_plugin_lifecycle_seq == Modules.user_plugin_lifecycle_seq
                        and not Modules.agent_flags.get("user_plugin_enabled", False)
                    )

                if not _owns_disabled_generation():
                    return
                try:
                    await _ensure_plugin_lifecycle_stopped(should_stop=_owns_disabled_generation)
                except Exception as exc:
                    logger.warning("[Agent] Background plugin disable error: %s", exc)

            _bg = asyncio.create_task(_bg_plugin_disable())
            Modules._persistent_tasks.add(_bg)
            _bg.add_done_callback(Modules._persistent_tasks.discard)

    try:
        new_up = Modules.agent_flags.get("user_plugin_enabled", False)
        if prev_up != new_up:
            logger.info("[Agent] user_plugin_enabled toggled %s via /agent/flags", "ON" if new_up else "OFF")
    except Exception:
        pass

    # Persist user intent for each explicitly-requested flag.
    # Rule: a flag is persisted only when the user's request actually took
    # effect in-memory. If the user requested ON but capability auto-rejected
    # (model not set up, no input, no browser), the in-memory flag stays
    # False — we do NOT persist a True intent for that case, because the
    # toggle visibly didn't take. Disable requests (False) are always
    # persisted faithfully (no capability check involved).
    if persist_intent:
        try:
            from app.agent_runtime_intent import set_intent

            for key, requested, seq_attr, expected_seq in (
                ("computer_use_enabled", cf, "computer_use_switch_seq", computer_use_switch_seq),
                ("browser_use_enabled", bf, "browser_use_lifecycle_seq", browser_use_lifecycle_seq),
                ("headless_browser_enabled", hf, "headless_browser_lifecycle_seq", headless_browser_lifecycle_seq),
                ("user_plugin_enabled", uf, "user_plugin_lifecycle_seq", user_plugin_lifecycle_seq),
            ):
                if not isinstance(requested, bool):
                    continue
                if getattr(Modules, seq_attr) != expected_seq:
                    continue
                if requested is False:
                    set_intent(key, False)
                elif bool(Modules.agent_flags.get(key, False)):
                    set_intent(key, True)
                # else: requested=True but capability rejected → leave intent untouched
        except Exception as exc:
            logger.warning("[Agent] Failed to persist agent flag intent: %s", exc)

    changed = Modules.agent_flags != old_flags or bool(Modules.analyzer_enabled) != old_analyzer_enabled
    if changed:
        _bump_state_revision()
    await _emit_agent_status_update(lanlan_name=lanlan_name)
    return {"success": True, "agent_flags": _agent_flags_snapshot()}


def _enable_analyzer_with_platform_restore(profile: Any) -> bool:
    """Share the OFF-to-ON platform restore edge across modern and legacy APIs."""
    was_on = bool(Modules.analyzer_enabled)
    Modules.analyzer_enabled = True
    Modules.analyzer_profile = profile
    if not was_on:
        # Adapter restore owns auto-connect policy; no panel reads or model warmup.
        from .nekopower_mount import restore_platform_connections

        _create_tracked_task(restore_platform_connections())
    return was_on


@app.post("/agent/command")
async def agent_command(payload: Dict[str, Any]):
    t0 = time.perf_counter()
    request_id = (payload or {}).get("request_id") or str(uuid.uuid4())
    command = (payload or {}).get("command")
    lanlan_name = (payload or {}).get("lanlan_name")
    if command == "set_agent_enabled":
        enabled = bool((payload or {}).get("enabled"))
        # ``_persist_intent`` (default True) gates whether this call writes
        # the user's intent to ``agent_runtime_intent.json``. The restore
        # path replays past intents through this same code path with
        # ``_persist_intent=False`` so the replay doesn't re-write what it's
        # reading.
        persist_intent = bool((payload or {}).get("_persist_intent", True))
        gate = _check_agent_api_gate()
        if enabled:
            was_on = _enable_analyzer_with_platform_restore((payload or {}).get("profile", {}) or {})
            if gate.get("ready") is True:
                if not was_on:
                    # Until the check below answers, "not ready" with no
                    # reason: what was kept from before the master switch
                    # went off may no longer hold. Not when it was on
                    # already: a task at work keeps its tools. Provisional:
                    # a switch-on already waiting for its own check is not
                    # held back by it.
                    _set_capability("computer_use", False, "", provisional=True)
                    _set_capability("browser_use", False, "", provisional=True)
                    _set_capability("headless_browser", False, "", provisional=True)
                # From the configuration and this computer alone: the agent
                # model is not asked anything. In the background: nothing
                # here waits on it, so no later request (the plugins
                # switched off, the master switched off) is overtaken by
                # this one's writes; and started now, so that a step below
                # that fails does not leave the tools unanswered.
                _create_tracked_task(_refresh_tool_capabilities_and_tell(lanlan_name))
            else:
                first_reason = (gate.get("reasons") or ["AGENT_ENDPOINT_NOT_CONFIGURED"])[0]
                _set_capability("computer_use", False, first_reason)
                _set_capability("browser_use", False, first_reason)
                _set_capability("headless_browser", False, first_reason)
            # Plugins come on with the switch: the user has one switch for
            # all of it, and each plugin has its own. Master OFF stops the
            # plugin lifecycle; this schedules a new, generation-owned
            # startup for the re-enabled master.
            # A restore at start replays the switch (``_persist_intent``
            # False) and is not the user switching it on: plugins the user
            # switched off by their own switch since then stay off. When
            # the user switches it on, that is kept for the plugins as
            # well: an older "off" of theirs does not undo it at the
            # next start.
            from app.agent_runtime_intent import get_intent

            if persist_intent or get_intent("user_plugin_enabled") is not False:
                await set_agent_flags({
                    "user_plugin_enabled": True,
                    "lanlan_name": lanlan_name,
                    "_persist_intent": persist_intent,
                })
        else:
            Modules.analyzer_enabled = False
            # Before teardown can await: idle outbox workers need a signal to
            # observe the gate. end_all stops commissions, not the host itself.
            from .nekopower_mount import notify_platform_enabled_changed

            notify_platform_enabled_changed()
            Modules.analyzer_profile = {}
            # Nothing of the main dialogue is kept for task agents while it is off.
            forget_turns_for_task_agents()
            # Invalidate an in-flight user-plugin enable/readiness task before
            # stopping its lifecycle.  The sub-flag intent itself remains ON.
            Modules.user_plugin_lifecycle_seq += 1
            # NOTE: sub flags are NOT reset here. The master switch is a runtime
            # gate, not a clear-all command — sub flags carry the user's intent
            # for each component and must survive a master OFF/ON cycle (so the
            # user doesn't have to re-tick every sub-toggle after disabling the
            # master). The host, the built-in capabilities and the turn check
            # all test the master switch first, so leaving sub flags ON cannot
            # let any component "secretly keep running". The actual stop is
            # enforced by ``end_all`` + ``_ensure_plugin_lifecycle_stopped``;
            # ``intent`` (persistent) is also intentionally left untouched
            # here for the same reason.
            _set_capability("user_plugin", True, "")
            await admin_control({"action": "end_all"})
            await _ensure_plugin_lifecycle_stopped(
                should_stop=lambda: not Modules.analyzer_enabled
            )
        if persist_intent:
            try:
                from app.agent_runtime_intent import set_intent
                set_intent("analyzer_enabled", enabled)
            except Exception as exc:
                logger.warning("[Agent] Failed to persist analyzer_enabled intent: %s", exc)
        _bump_state_revision()
        await _emit_agent_status_update(lanlan_name=lanlan_name)
        total_ms = round((time.perf_counter() - t0) * 1000, 2)
        logger.info("[AgentTiming] request_id=%s command=%s total_ms=%s", request_id, command, total_ms)
        return {
            "success": True,
            "request_id": request_id,
            "is_free_version": bool(gate.get("is_free_version")),
            "agent_api_gate": gate,
            "timing": {"agent_total_ms": total_ms},
        }
    if command == "set_flag":
        key = (payload or {}).get("key")
        value = bool((payload or {}).get("value"))
        if key not in {"computer_use_enabled", "browser_use_enabled", "headless_browser_enabled", "user_plugin_enabled"}:
            raise HTTPException(400, "invalid flag key")
        t_set = time.perf_counter()
        await set_agent_flags({"lanlan_name": lanlan_name, key: value})
        set_ms = round((time.perf_counter() - t_set) * 1000, 2)
        total_ms = round((time.perf_counter() - t0) * 1000, 2)
        logger.info("[AgentTiming] request_id=%s command=%s key=%s set_flags_ms=%s total_ms=%s", request_id, command, key, set_ms, total_ms)
        return {"success": True, "request_id": request_id, "timing": {"set_flags_ms": set_ms, "agent_total_ms": total_ms}}
    if command == "set_task_hud_visible":
        # Whether the main page shows the task HUD (``app.agent_task_hud``): one setting for every
        # character, so every main page is told.
        value = (payload or {}).get("value")
        if not isinstance(value, bool):
            raise HTTPException(400, "invalid task hud value")
        # ``if_unset``: a main page handing in what its own storage said; kept only while nothing
        # is set here yet, so it never overwrites a choice made in the meantime.
        if_unset = (payload or {}).get("if_unset") is True
        from app.agent_task_hud import get_visible as _task_hud_visible
        from app.agent_task_hud import set_visible as _set_task_hud_visible

        # The file is written off the event loop (it is shared with the main and memory servers).
        try:
            changed = await asyncio.to_thread(_set_task_hud_visible, value, only_if_unset=if_unset)
        except Exception as exc:  # noqa: BLE001 - told as not taken; the setting is left as it was
            logger.warning("[Agent] saving the task HUD setting failed (exc_type=%s)", type(exc).__name__)
            raise HTTPException(500, "task hud setting not saved") from None
        if changed:
            _bump_state_revision()
            await _emit_agent_status_update()
        # What is kept now (memory only: the call above has read it).
        kept = await asyncio.to_thread(_task_hud_visible)
        return {"success": True, "request_id": request_id, "changed": changed, "task_hud_visible": kept}
    if command == "refresh_state":
        snapshot = _collect_agent_status_snapshot()
        await _emit_agent_status_update(lanlan_name=lanlan_name)
        total_ms = round((time.perf_counter() - t0) * 1000, 2)
        logger.info("[AgentTiming] request_id=%s command=%s total_ms=%s", request_id, command, total_ms)
        return {"success": True, "request_id": request_id, "snapshot": snapshot, "timing": {"agent_total_ms": total_ms}}
    raise HTTPException(400, "unknown command")


# ─── Agent runtime intent restore ───────────────────────────────────────
#
# At server start, ``Modules.analyzer_enabled`` and ``Modules.agent_flags``
# are all False; the user must re-tick every toggle they had on before
# restart. Restore replays the persisted intent (see ``agent_runtime_intent``
# module) the first time a real client session enters via
# ``greeting_check``, so the user's switches "just come back" the way the
# plugin manager's per-plugin disable already does.
#
# The replay walks the same ``set_agent_enabled`` / ``set_agent_flags`` code
# paths a manual UI toggle would, so capability checks, gate logic, and
# notifications all behave identically — and ``_persist_intent=False`` makes
# the replay non-recursive (it doesn't overwrite the intent file it's
# reading).
#
# Nothing is sent to the agent model on the way: a switch that cannot come
# on now (model not set up, no input, no browser) stays off for this run
# with its reason, and the intent is kept for the next start.

_intent_restore_done = False
_intent_restore_finished = False
# Background replay tasks (keyboard-and-mouse / browser, user plugin) started by the current
# restore; ``_intent_restore_finished`` turns True only after they end. Work
# those tasks hand off on their own is not tracked: the plugin start that
# ``set_agent_flags`` schedules only switches the plugin off when the start
# fails while its generation is still current, which reports a real failure
# rather than replaying an older intent over a newer value.
_intent_restore_background_tasks: List[asyncio.Task] = []
_intent_restore_lock: Optional[asyncio.Lock] = None

async def _maybe_restore_agent_intent() -> None:
    """Idempotent restore entry. Safe to call from every greeting_check."""
    global _intent_restore_done, _intent_restore_finished, _intent_restore_lock
    if _intent_restore_done:
        return
    if os.environ.get("NEKO_DISABLE_AGENT_AUTO_RESTORE") == "1":
        # Escape hatch: if some restore step ever causes server lockup,
        # the user can launch with this env var to skip restore entirely
        # and re-toggle manually.
        _intent_restore_done = True
        _intent_restore_finished = True
        logger.info("[Agent] NEKO_DISABLE_AGENT_AUTO_RESTORE=1, skipping intent restore")
        return
    if _intent_restore_lock is None:
        _intent_restore_lock = asyncio.Lock()
    async with _intent_restore_lock:
        if _intent_restore_done:
            return
        _intent_restore_done = True
        try:
            await _do_restore_agent_intent()
        except Exception as exc:
            logger.error("[Agent] Intent restore failed: %s", exc, exc_info=True)
        background = [t for t in _intent_restore_background_tasks if not t.done()]
        _intent_restore_background_tasks.clear()
        if background:
            watcher = asyncio.create_task(_mark_intent_restore_finished_after(background))
            Modules._persistent_tasks.add(watcher)
            watcher.add_done_callback(Modules._persistent_tasks.discard)
        else:
            _intent_restore_finished = True


async def _mark_intent_restore_finished_after(tasks: List[asyncio.Task]) -> None:
    """Flip ``_intent_restore_finished`` once the background replay writes are done."""
    global _intent_restore_finished
    try:
        await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        _intent_restore_finished = True


_TOOL_FLAG_SEQ_ATTRS = (
    ("computer_use_enabled", "computer_use_switch_seq"),
    ("browser_use_enabled", "browser_use_lifecycle_seq"),
    ("headless_browser_enabled", "headless_browser_lifecycle_seq"),
)


def _snapshot_tool_flag_seqs() -> dict[str, tuple[str, int]]:
    return {
        flag_key: (seq_attr, getattr(Modules, seq_attr))
        for flag_key, seq_attr in _TOOL_FLAG_SEQ_ATTRS
    }


def _filter_unchanged_tool_intent(
    src_intent: dict,
    baseline_seqs: dict[str, tuple[str, int]],
) -> dict:
    """Drop persisted tool flags whose lifecycle sequence changed since snapshot."""
    filtered = dict(src_intent)
    for flag_key, seq_attr in _TOOL_FLAG_SEQ_ATTRS:
        _, expected_seq = baseline_seqs[flag_key]
        if getattr(Modules, seq_attr) != expected_seq:
            filtered.pop(flag_key, None)
    return filtered


def _has_tool_restore_targets(src_intent: dict) -> bool:
    return bool(
        src_intent.get("computer_use_enabled")
        or src_intent.get("browser_use_enabled")
        or src_intent.get("headless_browser_enabled")
    )


async def _do_restore_agent_intent() -> None:
    from app.agent_runtime_intent import load_intent

    intent = load_intent()
    if not intent:
        logger.info("[Agent] No persisted agent intent to restore")
        return
    logger.info("[Agent] Restoring agent intent: %s", intent)
    initial_tool_seqs = _snapshot_tool_flag_seqs()

    # Master gate is the runtime prerequisite for *any* sub component:
    # sub-flag intents only matter when the master switch is ON. Since
    # set_agent_enabled(False) no longer wipes sub-flag intent, it's a
    # legitimate persisted state to have e.g. ``analyzer_enabled=False``
    # alongside ``user_plugin_enabled=True`` (the user toggled the master
    # off but kept their sub-flag preferences). In that case we must NOT
    # spin up plugin lifecycle / the tool switches — the
    # user explicitly disabled the master. Sub-flag intents stay in the
    # file untouched, so the next time the user turns the master back on
    # those flags will activate via the normal toggle path.
    master_enabled = bool(intent.get("analyzer_enabled"))
    if not master_enabled:
        logger.info(
            "[Agent] Restore: analyzer_enabled intent is %s, skipping sub-flag restore",
            intent.get("analyzer_enabled"),
        )
        return

    # Master ON — call agent_command directly (plain async fn despite the
    # FastAPI decorator) with _persist_intent=False so the replay doesn't
    # re-write what we just read.
    try:
        await agent_command({
            "command": "set_agent_enabled",
            "enabled": True,
            "_persist_intent": False,
        })
    except Exception as exc:
        logger.warning("[Agent] Failed to restore analyzer_enabled: %s", exc)
        # Master gate failed to activate → don't even try sub flags
        return

    # 2. Two fully-independent parallel tracks: the keyboard-and-mouse and
    # browser switches, and the plugins (on their own lifecycle).
    parallel: List[asyncio.Task] = []

    active_tool_intent = _filter_unchanged_tool_intent(intent, initial_tool_seqs)
    if _has_tool_restore_targets(active_tool_intent):
        async def _guarded_restore_tool_flags() -> None:
            latest_intent = _filter_unchanged_tool_intent(intent, initial_tool_seqs)
            if not _has_tool_restore_targets(latest_intent):
                return
            await _restore_tool_flags(latest_intent)

        t = asyncio.create_task(_guarded_restore_tool_flags())
        Modules._persistent_tasks.add(t)
        t.add_done_callback(Modules._persistent_tasks.discard)
        parallel.append(t)

    from app.agent_runtime_intent import get_intent

    if intent.get("user_plugin_enabled") and get_intent("user_plugin_enabled") is not False:
        expected_up_seq = Modules.user_plugin_lifecycle_seq

        async def _guarded_restore_user_plugin() -> None:
            if Modules.user_plugin_lifecycle_seq != expected_up_seq or get_intent("user_plugin_enabled") is False:
                return
            await _restore_user_plugin()

        t = asyncio.create_task(_guarded_restore_user_plugin())
        Modules._persistent_tasks.add(t)
        t.add_done_callback(Modules._persistent_tasks.discard)
        parallel.append(t)

    _intent_restore_background_tasks.extend(parallel)

    # We deliberately don't gather() the parallel tasks — they update
    # capability + flags on their own, and the user sees the results via the
    # normal status snapshot push. Awaiting here would hold up the
    # greeting_check handler while the plugins start.


async def _restore_tool_flags(intent: dict) -> None:
    """Put the keyboard-and-mouse and browser switches the user left on back on, through the regular toggle path.

    Nothing is sent to the agent model first: whether the tools can be used
    is what is filled in and what is on this computer (``set_agent_flags``).
    A switch that cannot come on now stays off for this run and says why;
    what the user chose is kept (``_persist_intent`` False), so it comes back
    on at a later start once it can.
    """
    seqs = _snapshot_tool_flag_seqs()
    payload: Dict[str, Any] = {"_persist_intent": False}
    # Wayland display capture requires a fresh user gesture. A persisted
    # keyboard-control flag cannot restore the prior process's MediaStream.
    needs_screen_reauthorization = (
        sys.platform.startswith("linux")
        and (os.environ.get("XDG_SESSION_TYPE") == "wayland" or bool(os.environ.get("WAYLAND_DISPLAY")))
    )
    if intent.get("computer_use_enabled") and needs_screen_reauthorization:
        started = _capability_ticket_now()
        availability = await asyncio.to_thread(_keyboard_mouse_availability)
        reasons = availability.get("reasons", []) if isinstance(availability, dict) else []
        ready = bool(availability.get("ready")) if isinstance(availability, dict) else False
        _set_capability("computer_use", ready, reasons[0] if reasons else "", started=started)
        if ready:
            Modules.notification = json.dumps({"code": "AGENT_SCREEN_SHARE_REQUIRED"})
        _bump_state_revision()
        await _emit_agent_status_update()
    elif intent.get("computer_use_enabled"):
        seq_attr, expected_seq = seqs["computer_use_enabled"]
        if getattr(Modules, seq_attr) == expected_seq:
            payload["computer_use_enabled"] = True
    for flag_key in ("browser_use_enabled", "headless_browser_enabled"):
        if intent.get(flag_key):
            seq_attr, expected_seq = seqs[flag_key]
            if getattr(Modules, seq_attr) == expected_seq:
                payload[flag_key] = True
    if len(payload) > 1:
        try:
            await set_agent_flags(payload)
            logger.info("[Agent] Restore: keyboard-and-mouse / browser switches requested")
        except Exception as exc:
            logger.warning("[Agent] Failed to restore the keyboard-and-mouse / browser switches: %s", exc)


async def _restore_user_plugin() -> None:
    """Hand off to the standard /agent/flags path. Plugins run on their own
    lifecycle, so we trigger them straight away in parallel. Any startup
    failure goes through the existing _bg_plugin_enable async path."""
    try:
        await set_agent_flags({
            "user_plugin_enabled": True,
            "_persist_intent": False,
        })
        logger.info("[Agent] Restore: user_plugin_enabled requested")
    except Exception as exc:
        logger.warning("[Agent] Failed to restore user_plugin_enabled: %s", exc)


def _reset_intent_restore_for_testing() -> None:
    """Test helper: clear the once-flag so a test can re-run restore."""
    global _intent_restore_done, _intent_restore_finished, _intent_restore_lock
    _intent_restore_done = False
    _intent_restore_finished = False
    _intent_restore_background_tasks.clear()
    _intent_restore_lock = None


@app.get("/computer_use/availability")
async def computer_use_availability():
    gate = _check_agent_api_gate()
    if gate.get("ready") is not True:
        return {"ready": False, "reasons": gate.get("reasons", ["Agent API 未配置"])}

    started = _capability_ticket_now()
    status = await asyncio.to_thread(_keyboard_mouse_availability)
    reasons = status.get("reasons", []) if isinstance(status, dict) else []
    ready = bool(status.get("ready")) if isinstance(status, dict) else False
    if not _set_capability("computer_use", ready, reasons[0] if reasons else "", started=started):
        # A check that started later has written its answer: that one is
        # told, and nothing is switched off for this older one.
        current = _capability_latest_answer("computer_use")
        status["ready"] = bool(current.get("ready"))
        status["reasons"] = [current["reason"]] if current.get("reason") else []
    # Auto-update flag if capability lost. Not for the agent model not being
    # set up (the configuration changed meanwhile): that does not put a
    # switch off, it only says the tools cannot be used.
    elif (
        not status.get("ready")
        and Modules.agent_flags.get("computer_use_enabled")
        and not (reasons and all(reason in MODEL_SETUP_REASONS for reason in reasons))
    ):
        logger.info("[Agent] Computer Use capability lost, disabling flag")
        _put_switch_off("computer_use_enabled")
        Modules.notification = json.dumps({"code": "AGENT_CU_CAPABILITY_LOST", "details": {"reason_code": status.get('reasons', [])[0] if status.get('reasons') else 'unknown'}})

    # The tool works from screenshots: whether the model is sent any, and why not.
    status["model_images"] = await _model_images_status()
    return status


@app.post("/notify_config_changed")
async def notify_config_changed():
    """Called by the main server after API-key / model config is saved.

    Works out anew whether the keyboard-and-mouse and browser tools can be
    used: the agent model may have been filled in, or taken away. Only while
    the master switch is on, which is when that shows. The model is not
    asked anything: a key that is wrong shows when a task agent first uses
    it, and is reported with its reason.
    """
    # The main server just wrote the configuration; this process may hold the old
    # text in its read cache for up to two seconds, and the refresh below reads it now.
    from utils.config_manager import read_cache

    read_cache.invalidate()
    if not Modules.analyzer_enabled:
        return {"success": True, "message": "agent idle; nothing to refresh"}
    # In the background: the main server waits a few seconds for the answer,
    # and the first check of the keyboard and mouse imports pyautogui.
    _create_tracked_task(_refresh_tool_capabilities_and_tell())
    return {"success": True, "message": "tool readiness refresh started"}


async def _browser_track_availability(capability_key: str) -> Dict[str, Any]:
    gate = _check_agent_api_gate()
    if gate.get("ready") is not True:
        return {"ready": False, "reasons": gate.get("reasons", ["Agent API 未配置"])}
    started = _capability_ticket_now()
    ready, reason = await asyncio.to_thread(_browser_availability)
    # No browser comes with the application; one the user has is used.
    if not _set_capability(capability_key, ready, reason, started=started):
        # A check that started later has written its answer: that one is told.
        current = _capability_latest_answer(capability_key)
        ready, reason = bool(current.get("ready")), current.get("reason") or ""
    return {"enabled": True, "ready": ready, "reasons": [reason] if reason else [], "provider": "nekopower"}


@app.get("/browser_use/availability")
async def browser_use_availability():
    return await _browser_track_availability("browser_use")


@app.get("/headless_browser/availability")
async def headless_browser_availability():
    return await _browser_track_availability("headless_browser")


@app.get("/tasks")
async def list_tasks():
    """Return the tasks under way and those that ended a short while ago.

    Read from this process's view of the host's ledger, so it is quick; the
    HUD calls it every few seconds while a task runs. The ledger is opened
    only once, when an earlier process left a record and nothing has used
    the host yet.
    """
    await restore_hud()
    items = [dict(task, source="runtime") for task in hud.all()]
    return {"tasks": items, "debug": {"total_returned": len(items)}}


async def _close_browser_at_end_all(*, track: str = "all") -> None:
    """Close what the browser tools started when every task is stopped and it is not to stay open.

    That is: a headless browser (which always closes cleanly when all tasks stop), an everyday
    browser without a window, or one started with settings the user has changed since.
    Within a time of its own: its steps add up to more than the page waits for the request.
    """
    from config.nekopower_settings import BROWSER_CLOSE_AT_END_ALL_SECONDS

    # From before the closing begins until the kill, if it comes to one, is
    # on record: a browser call of a new task that waits its turn behind the
    # closing gets it the moment the closing is given up, which is before
    # this request has asked for the kill. Let through, it would start a
    # browser for the kill to take.
    stopping = (
        builtin_provider.stopping_browser()
        if track == "all"
        else builtin_provider.stopping_browser(track)
    )
    with stopping:
        closed_in_time = True
        try:
            await asyncio.wait_for(
                _close_browser(update_capability=False)
                if track == "all"
                else _close_browser(update_capability=False, track=track),
                timeout=BROWSER_CLOSE_AT_END_ALL_SECONDS,
            )
        except asyncio.TimeoutError:
            closed_in_time = False
            logger.warning("[Agent] end_all: the browser did not close in time; killing it")
        if closed_in_time and (
            builtin_provider.browser_unclosed()
            if track == "all"
            else builtin_provider.browser_unclosed(track=track)
        ):
            # Asked in time, and closing it failed: it would be kept to be
            # closed some other time, and run on meanwhile although the user
            # stopped everything.
            closed_in_time = False
            logger.warning("[Agent] end_all: the browser could not be closed; killing it")
        if not closed_in_time:
            # Not waited for: killing waits for the processes to be gone,
            # which takes seconds more, and the answer to this request does
            # not depend on it. A browser call that comes meanwhile waits
            # until the kill is over (the provider sees to it): the kill
            # takes what it finds when its turn comes, and must not find a
            # browser that a later task has started.
            if track == "all":
                builtin_provider.kill_browser_unwaited()
            else:
                builtin_provider.kill_browser_unwaited(track=track)


@app.post("/admin/control")
async def admin_control(payload: Dict[str, Any]):
    action = (payload or {}).get("action")
    if action == "end_all":
        # This stop owns only work already present at its entry. A later ON
        # edge may register a restore while stop_everything awaits teardown.
        background_at_stop = set(Modules._background_tasks)
        # Every commission under way is stopped. The status is written first
        # and the HUD is told from that, so a card never stays "running"
        # while something slow is still being torn down.
        stopped = await stop_everything("Cancelled by user")
        if stopped:
            logger.info("[Agent] end_all: stopped %d task(s)", stopped)

        # Background work that belongs to no commission (a turn check, a
        # voice-transcript hand-over).
        tasks_to_await = []
        for t in background_at_stop:
            if not t.done():
                t.cancel()
                tasks_to_await.append(t)
        if tasks_to_await:
            # Bounded wait: a coroutine stuck in an uncancellable spot must
            # not wedge end_all itself (the frontend proxy gives up after 5s
            # and the user sees the ✕ do nothing).
            done, pending = await asyncio.wait(tasks_to_await, timeout=10.0)
            if pending:
                logger.warning(
                    "[Agent] end_all: %d task(s) still not finished 10s after cancel; continuing teardown",
                    len(pending),
                )
            for res in done:
                try:
                    exc = res.exception()
                except asyncio.CancelledError:
                    continue
                if exc is not None:
                    logger.warning(f"[Agent] Error awaiting cancelled background task: {exc}")
        Modules._background_tasks.difference_update(background_at_stop)

        # Stopping a commission cancels its calls of the built-in tools and
        # gives the desktop and the browser back. Keys a stopped call left
        # held are let go of, and begun with: a key that stays down is in
        # the user's way at once. The browser is not kept waiting for that
        # (a worker that still has the mouse holds it up for seconds), nor
        # the keys for the browser: the two go on side by side.
        async def _release_keys() -> None:
            try:
                from nekopower.host.capabilities import BUILTIN_GROUP_KEYBOARD_MOUSE

                await builtin_provider.released(BUILTIN_GROUP_KEYBOARD_MOUSE, "")
            except Exception as e:
                logger.warning(f"[Agent] Error releasing held keys during end_all: {e}")

        releasing_keys = asyncio.ensure_future(_release_keys())
        # Stopping the tasks is not saying that the browser is not wanted,
        # nor is switching the master switch off (which comes through
        # here). A window of it that the user can see stays open, as it
        # does after a task that ended, for them to go on reading what is
        # in it; it stays connected to, and so kept from this application's
        # own ports. (Nothing is awaited between asking and acting on the
        # answer.)
        if builtin_provider.browser_window_stays():
            logger.info("[Agent] end_all: the browser window is left open")
            if getattr(builtin_provider, "_headless_browser", None) is not None:
                from nekopower.host.capabilities import BUILTIN_GROUP_HEADLESS_BROWSER

                await _close_browser_at_end_all(track=BUILTIN_GROUP_HEADLESS_BROWSER)
        else:
            await _close_browser_at_end_all()
        await releasing_keys
        return {"success": True, "message": "all tasks terminated and cleared"}
    elif action == "enable_analyzer":
        _enable_analyzer_with_platform_restore((payload or {}).get("profile", {}))
        return {"success": True, "analyzer_enabled": True, "profile": Modules.analyzer_profile}
    elif action == "disable_analyzer":
        Modules.analyzer_enabled = False
        from .nekopower_mount import notify_platform_enabled_changed

        notify_platform_enabled_changed()
        Modules.analyzer_profile = {}
        forget_turns_for_task_agents()
        # cascade end_all
        await admin_control({"action": "end_all"})
        return {"success": True, "analyzer_enabled": False}
    else:
        raise HTTPException(400, "unknown action")
