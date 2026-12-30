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

"""User preferences and conversation settings endpoints.

Split out of the former monolithic ``main_routers/config_router.py``.
"""

from ._shared import logger, router

import asyncio
import json
import re
from typing import Protocol

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from ..shared_state import get_session_manager
from utils.preferences import (
    GLOBAL_CONVERSATION_KEY,
    aload_global_conversation_settings_snapshot,
    aload_user_preferences,
    get_preferences_write_generation,
    is_valid_asr_decision,
    move_model_to_top,
    save_global_conversation_settings_versioned,
    update_model_preferences,
    validate_model_preferences,
)
from utils import chat_avatar_connections
from utils.cloudsave_runtime import MaintenanceModeError
from utils.conversation_settings_constants import WORK_COMPANION_KEYS


_CONVERSATION_SETTINGS_ASR_DECISION_HEADER = "x-conversation-settings-asr-decision"
_CONVERSATION_SETTINGS_FULL_SNAPSHOT_HEADER = "x-conversation-settings-full-snapshot"
_CONVERSATION_SETTINGS_ETAG_RE = re.compile(r'^(?:W/)?"conversation-settings-(\d+)"$')
_NOISE_REDUCTION_APPLY_LOCK = asyncio.Lock()


class _PrepareVoiceIdentityAudioContractChange(Protocol):
    async def __call__(self, enabled: bool) -> bool: ...


class _ReconcileVoiceIdentityAudioContractChange(Protocol):
    async def __call__(
        self,
        enabled: bool,
        *,
        runtime_ready: bool,
    ) -> None: ...


async def _prepare_voice_identity_audio_contract_change_default(
    _enabled: bool,
) -> bool:
    return True


async def _reconcile_voice_identity_audio_contract_change_default(
    _enabled: bool,
    *,
    runtime_ready: bool,
) -> None:
    del runtime_ready


_VOICE_IDENTITY_AUDIO_CONTRACT_CALLBACKS: tuple[
    _PrepareVoiceIdentityAudioContractChange,
    _ReconcileVoiceIdentityAudioContractChange,
] = (
    _prepare_voice_identity_audio_contract_change_default,
    _reconcile_voice_identity_audio_contract_change_default,
)


def configure_voice_identity_audio_contract_callbacks(
    *,
    prepare: _PrepareVoiceIdentityAudioContractChange | None = None,
    reconcile: _ReconcileVoiceIdentityAudioContractChange | None = None,
) -> None:
    """Inject App-owned voice-identity hooks without reversing module layers."""

    global _VOICE_IDENTITY_AUDIO_CONTRACT_CALLBACKS
    _VOICE_IDENTITY_AUDIO_CONTRACT_CALLBACKS = (
        prepare
        if prepare is not None
        else _prepare_voice_identity_audio_contract_change_default,
        reconcile
        if reconcile is not None
        else _reconcile_voice_identity_audio_contract_change_default,
    )


def _conversation_settings_etag(revision: int) -> str:
    return f'"conversation-settings-{revision}"'


def _parse_conversation_settings_if_match(value: str | None) -> int | None:
    if value is None:
        return None
    match = _CONVERSATION_SETTINGS_ETAG_RE.fullmatch(value.strip())
    if match is None:
        raise ValueError("If-Match 格式无效")
    return int(match.group(1))


def _conversation_settings_response_payload(snapshot) -> dict:
    decisions = {}
    if snapshot.asr_decision is not None:
        decisions["independentAsrEnabled"] = snapshot.asr_decision
    return {
        "settings": snapshot.settings,
        "revision": snapshot.revision,
        "decisions": decisions,
        "reset": snapshot.reset,
    }


async def _apply_noise_reduction_to_active_sessions(enabled: bool) -> bool:
    """Apply noise reduction toggle to all active voice sessions immediately."""
    from main_logic.omni_realtime_client import OmniRealtimeClient
    all_core_pipelines_ready = True
    try:
        session_manager = get_session_manager()
        for _name, mgr in session_manager.items():
            if not mgr.is_active or mgr.session is None:
                continue
            # The Core-owned microphone pipeline comes FIRST in the frame path
            # and is not an Omni concern: it downsamples PC audio to 16 kHz, so
            # the Omni processor below skips RNNoise on what it receives, and
            # independent-ASR routes never reach the Omni processor at all.
            # Updating only the Omni side left this toggle a no-op for the rest
            # of the session on every route (Codex P2). Guarded per manager so
            # one failure cannot abandon the remaining ones.
            apply_core_pipeline = getattr(
                mgr, "apply_voice_input_noise_reduction", None
            )
            if callable(apply_core_pipeline):
                try:
                    await apply_core_pipeline(enabled)
                except Exception as core_exc:  # noqa: BLE001
                    all_core_pipelines_ready = False
                    logger.warning(
                        f"Failed to apply noise reduction to the core "
                        f"microphone pipeline for {_name}: {core_exc}"
                    )
            else:
                all_core_pipelines_ready = False
            if not isinstance(mgr.session, OmniRealtimeClient):
                continue
            # Isolated per manager for the same reason as the Core pipeline
            # above: this await reaches a live realtime transport, and with
            # only the shared try below, one character's failure abandoned the
            # toggle for every character after it in iteration order -- the
            # user sees the setting saved while some sessions never got it
            # (Codex P2).
            try:
                await mgr.session.set_audio_noise_reduction_enabled(enabled)
            except Exception as omni_exc:  # noqa: BLE001
                logger.warning(
                    f"Failed to apply noise reduction to the Omni processor "
                    f"for {_name}: {omni_exc}"
                )
    except Exception as e:
        all_core_pipelines_ready = False
        logger.warning(f"Failed to apply noise reduction to active sessions: {e}")
    return all_core_pipelines_ready


async def _apply_noise_reduction_if_current_locked(enabled: bool) -> None:
    """Run one persisted noise-reduction transition to a terminal state."""
    async with _NOISE_REDUCTION_APPLY_LOCK:
        (
            prepare_voice_identity_audio_contract_change,
            reconcile_voice_identity_audio_contract_change,
        ) = _VOICE_IDENTITY_AUDIO_CONTRACT_CALLBACKS
        current = await aload_global_conversation_settings_snapshot(strict=True)
        if current.settings.get("noiseReductionEnabled") is not enabled:
            return
        prepare_started = False
        try:
            prepare_started = True
            prepared = await prepare_voice_identity_audio_contract_change(enabled)
            current = await aload_global_conversation_settings_snapshot(strict=True)
            if current.settings.get("noiseReductionEnabled") is not enabled:
                return
            if not prepared:
                await reconcile_voice_identity_audio_contract_change(
                    enabled,
                    runtime_ready=False,
                )
                return
            runtime_ready = await _apply_noise_reduction_to_active_sessions(enabled)
            current = await aload_global_conversation_settings_snapshot(strict=True)
            if current.settings.get("noiseReductionEnabled") is not enabled:
                return
            await reconcile_voice_identity_audio_contract_change(
                enabled,
                # Registry compares each manager with this settled snapshot.  A
                # failed manager stays required+pending while managers that did
                # settle receive independent fresh WAITING runtimes.
                runtime_ready=runtime_ready,
            )
        except Exception:
            if prepare_started:
                try:
                    await reconcile_voice_identity_audio_contract_change(
                        enabled,
                        runtime_ready=False,
                    )
                except Exception:
                    logger.warning(
                        "Voice identity audio-contract failure cleanup failed"
                    )
            raise


def _end_visits_disabled() -> None:
    """End live visits after ``visitEnabled`` was switched off (design §3.7.6).

    Runs after the settings are saved: a failure here is logged, never turned
    into a failed save response.
    """
    try:
        from main_routers.visit_router import runtime as visit_runtime

        ended = visit_runtime.end_visits_disabled()
    except Exception as exc:  # noqa: BLE001 - Settings are persisted; only log failure to end visits.
        logger.error("visitEnabled switched off: ending live visits failed: %r", exc)
        return
    if ended:
        logger.info("visitEnabled switched off: ended %d live visit(s)", ended)


_visit_voice_pushed_revision = -1
"""Settings revision of the last ``visitVoiceEnabled`` pushed to live visits (pushes run outside the write lock)."""


def _apply_visit_voice(enabled: bool, revision: int) -> None:
    """Push a saved ``visitVoiceEnabled`` to live visits (from their next line, design §3.7.6).

    Two concurrent saves resume from their worker threads in any order: a push
    older than the last one applied is dropped, so the live value always
    matches the newest saved revision.
    """
    global _visit_voice_pushed_revision
    if revision <= _visit_voice_pushed_revision:
        return
    _visit_voice_pushed_revision = revision
    try:
        from main_routers.visit_router import runtime as visit_runtime

        visit_runtime.apply_voice_setting(enabled)
    except Exception as exc:  # noqa: BLE001 - Settings are persisted; only log failure to push to visits.
        logger.error("visitVoiceEnabled saved: applying to live visits failed: %r", exc)


async def _apply_noise_reduction_if_current(enabled: bool) -> None:
    """Finish the saved transition even if its HTTP caller is cancelled."""

    task = asyncio.create_task(
        _apply_noise_reduction_if_current_locked(enabled),
        name="noise-reduction-runtime-reconcile",
    )
    cancellation: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            if cancellation is None:
                cancellation = exc
    await task
    if cancellation is not None:
        raise cancellation


@router.get("/preferences")
async def get_preferences():
    """Get user preferences."""
    preferences = await aload_user_preferences()
    return preferences


@router.post("/preferences")
async def save_preferences(request: Request, response: Response = None):
    """Save user preferences.

    Invalid input is a client error and answers 400 (M-001 / P0-2). The status is
    set on the injected response instead of returning a ``JSONResponse`` so the
    body keeps the historical ``{"success": false, "error": ...}`` shape and the
    Python-level return value stays a plain dict -- in-process callers index into
    it and should not have to learn a new type. ``response`` is optional so those
    callers can keep invoking the handler directly.

    Unexpected failures answer 500 with a fixed message: the exception is logged,
    never echoed, because its text can carry internal paths.
    """
    def _set_status(code: int) -> None:
        if response is not None:
            response.status_code = code

    try:
        # A body that is not valid JSON is a client error, not a server fault: the
        # starlette decoder raises ValueError (json.JSONDecodeError / UnicodeDecodeError),
        # which the generic handler below used to turn into a 500. Only this line is
        # guarded -- a ValueError raised by the save path (update_model_preferences
        # and friends) must still reach the handler that reports a failure.
        try:
            data = await request.json()
        except ValueError:
            _set_status(400)
            return {"success": False, "error": "无效的数据"}
        if not data:
            _set_status(400)
            return {"success": False, "error": "无效的数据"}
        
        # Validate preference data.
        if not validate_model_preferences(data):
            _set_status(400)
            return {"success": False, "error": "偏好数据格式无效"}
        
        # Prevent reserved global conversation-setting keys from being used as model paths.
        if data.get('model_path') == GLOBAL_CONVERSATION_KEY:
            _set_status(400)
            return {"success": False, "error": "model_path 不能使用保留键"}
        
        # Get optional parameters.
        parameters = data.get('parameters')
        parameters_mode = data.get('parameters_mode')
        # Get optional monitor information for multi-monitor position restoration.
        display = data.get('display')
        # Get optional rotation information for VRM model orientation.
        rotation = data.get('rotation')
        # Get optional viewport information for position/scale normalization across resolutions.
        viewport = data.get('viewport')
        # Get optional camera position for restoring VRM scroll-wheel zoom.
        camera_position = data.get('camera_position')

        # Re-check viewport data defensively; validate_model_preferences already
        # rejects a malformed one with 400.
        if viewport is not None:
            if not isinstance(viewport, dict):
                viewport = None
            else:
                # Validate required numeric fields.
                width = viewport.get('width')
                height = viewport.get('height')
                if not (isinstance(width, (int, float)) and isinstance(height, (int, float)) and
                        width > 0 and height > 0):
                    viewport = None

        # Update preferences; offload blocking atomic_write_json to the thread pool.
        ok = await asyncio.to_thread(
            update_model_preferences,
            data['model_path'], data['position'], data['scale'], parameters, display, rotation, viewport, camera_position,
            parameters_mode=parameters_mode,
        )
        if ok:
            return {"success": True, "message": "偏好设置已保存"}
        _set_status(500)
        return {"success": False, "error": "保存失败"}
            
    except MaintenanceModeError:
        raise
    except Exception:
        logger.exception("save_preferences: unexpected failure")
        _set_status(500)
        return {"success": False, "error": "保存失败，服务器内部错误"}


@router.post("/preferences/set-preferred")
async def set_preferred_model(request: Request):
    """Set the preferred model."""
    try:
        data = await request.json()
        if not data or 'model_path' not in data:
            return {"success": False, "error": "无效的数据"}
        
        # move_model_to_top performs a cross-process locked read-modify-write.
        # Keep lock waits off the application event loop.
        if await asyncio.to_thread(move_model_to_top, data['model_path']):
            return {"success": True, "message": "首选模型已更新"}
        else:
            return {"success": False, "error": "模型不存在或更新失败"}
            
    except Exception as e:
        return {"success": False, "error": str(e)}


@router.get("/conversation-settings")
async def get_conversation_settings(response: Response):
    """Get global conversation settings (read from the user_preferences.json synced backup).

    Also returns the telemetry A/B test branch, so the frontend can pick default
    behavior by branch at first launch, consistent with the branch reported by the
    token tracker — the same device always lands in the same group, preventing
    control/experiment mismatches between client and server.
    """
    try:
        # Resolve telemetry branch before loading settings: get_telemetry_branch's slow path may perform
        # the retired proactive_interval_20s experiment's one-time rollback from 20 s to 15 s. Loading first
        # returns the old 20 s to existing users, who lack a first-launch pending marker and would immediately apply it,
        # then POST it back through periodic sync, undoing migration (see token_tracker).
        # ._rollback_retired_proactive_interval）。
        try:
            from utils.token_tracker import get_telemetry_branch
            telemetry_branch = await asyncio.to_thread(get_telemetry_branch)
        except Exception:
            # Intentionally return None: frontend clears first-launch pending only when telemetryBranch is a string.
            # Falling back to "main" would permanently treat a transient failure as a finalized control-group
            # assignment without retry. Returning None preserves pending,
            # allowing the next successful fetch to finalize assignment.
            logger.exception("解析 telemetry branch 失败，返回 null 让前端保留 pending marker")
            telemetry_branch = None
        snapshot = await aload_global_conversation_settings_snapshot()
        response.headers["ETag"] = _conversation_settings_etag(snapshot.revision)
        response.headers["Cache-Control"] = "no-store"
        return {
            "success": True,
            **_conversation_settings_response_payload(snapshot),
            "telemetryBranch": telemetry_branch,
        }
    except Exception as e:
        logger.exception(f"获取对话设置失败: {e}")
        return {"success": False, "error": "Internal server error", "settings": {}}


@router.post("/conversation-settings")
async def save_conversation_settings(request: Request):
    """CAS-save global conversation settings with legacy-client compatibility."""
    try:
        data = await request.json()
        if not isinstance(data, dict):
            return JSONResponse(
                status_code=400,
                content={"success": False, "error": "请求体必须为对象"},
            )

        asr_decision = None
        raw_asr_decision = request.headers.get(
            _CONVERSATION_SETTINGS_ASR_DECISION_HEADER
        )
        if raw_asr_decision:
            try:
                parsed_asr_decision = json.loads(raw_asr_decision)
            except (TypeError, ValueError):
                return JSONResponse(
                    status_code=400,
                    content={"success": False, "error": "ASR decision header 格式无效"},
                )
            if not is_valid_asr_decision(parsed_asr_decision):
                return JSONResponse(
                    status_code=400,
                    content={"success": False, "error": "ASR decision header 格式无效"},
                )
            asr_decision = parsed_asr_decision
        try:
            expected_revision = _parse_conversation_settings_if_match(
                request.headers.get("if-match")
            )
        except ValueError as exc:
            return JSONResponse(
                status_code=400,
                content={"success": False, "error": str(exc)},
            )

        # A successful explicit user save advances the in-process write counter
        # once under the preferences lock. Any intervening writer invalidates this hint.
        hobbies = data.get(WORK_COMPANION_KEYS["hobbies"])
        disable_generation = get_preferences_write_generation() + 1 if hobbies is False else None
        result = await asyncio.to_thread(
            save_global_conversation_settings_versioned,
            data,
            expected_revision=expected_revision,
            asr_decision=asr_decision,
            full_snapshot=(
                request.headers.get(_CONVERSATION_SETTINGS_FULL_SNAPSHOT_HEADER) == "1"
            ),
        )
        response_payload = _conversation_settings_response_payload(result.snapshot)
        response_headers = {
            "ETag": _conversation_settings_etag(result.snapshot.revision),
            "Cache-Control": "no-store",
        }
        if result.conflict:
            return JSONResponse(
                status_code=412,
                headers=response_headers,
                content={
                    "success": False,
                    "error": "conversation settings version conflict",
                    **response_payload,
                },
            )
        if not result.success:
            return JSONResponse(
                status_code=500,
                headers=response_headers,
                content={
                    "success": False,
                    "error": "保存失败",
                    **response_payload,
                },
            )

        if isinstance(hobbies, bool):
            from main_logic.role_runtime import life_settings

            await life_settings.apply_saved(result.snapshot, disable_generation=disable_generation)

        # Visit switch: end active visits only when this save changes on to off (section 3.7.6). Off is the default,
        # so saving unrelated settings must not terminate visits. Read old/new values from the same locked write
        # to avoid missed transitions between concurrent saves.
        if (
            result.previous is not None
            and result.previous.settings.get("visitEnabled") is True
            and result.snapshot.settings.get("visitEnabled") is False
        ):
            _end_visits_disabled()
        # Visit voice changes take effect next sentence (section 3.7.6); push them from here to active visits.
        saved_voice = result.snapshot.settings.get("visitVoiceEnabled")
        if (
            result.previous is not None
            and isinstance(saved_voice, bool)
            and saved_voice != result.previous.settings.get("visitVoiceEnabled")
        ):
            _apply_visit_voice(saved_voice, result.snapshot.revision)

        should_apply_noise_reduction = (
            isinstance(data.get("noiseReductionEnabled"), bool)
            and result.snapshot.settings.get("noiseReductionEnabled")
            == data["noiseReductionEnabled"]
        )
        broadcast_cancelled: asyncio.CancelledError | None = None
        try:
            await chat_avatar_connections.notify_conversation_settings_write_result(result)
        except asyncio.CancelledError as exc:
            broadcast_cancelled = exc
        except Exception as exc:  # noqa: BLE001 - Settings are persisted; only log broadcast failure.
            logger.warning("Failed to broadcast conversation settings change: %s", exc)

        if should_apply_noise_reduction:
            try:
                await _apply_noise_reduction_if_current(
                    data["noiseReductionEnabled"],
                )
            except Exception as exc:  # noqa: BLE001 - Preserve pending cancellation if reconcile also errors.
                if broadcast_cancelled is not None:
                    logger.warning(
                        "Failed to reconcile noise reduction after broadcast cancellation: %s",
                        exc,
                    )
                    raise broadcast_cancelled from exc
                raise
        if broadcast_cancelled is not None:
            raise broadcast_cancelled

        return JSONResponse(
            headers=response_headers,
            content={
                "success": True,
                "message": "对话设置已保存",
                **response_payload,
            },
        )
    except MaintenanceModeError:
        raise
    except Exception as e:
        logger.exception(f"保存对话设置失败: {e}")
        return {"success": False, "error": "Internal server error"}
