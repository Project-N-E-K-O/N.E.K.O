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

"""Delivery, post-commit recording, and lifecycle stages for proactive chat."""

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config import MEMORY_SERVER_PORT
from config.prompts.prompts_proactive import build_proactive_action_note
from utils.logger_config import get_module_logger

from .contracts import (
    PROACTIVE_REASON_CHAT_DELIVERED,
    PROACTIVE_REASON_DELIVERY_FAILED,
    PROACTIVE_REASON_DELIVERY_PREEMPTED,
    ProactiveChatResult,
    _ensure_proactive_reason_code,
    _proactive_chat_body,
    _proactive_pass_body,
)
from .decisions import build_proactive_response
from .directive_gate import (
    _MUSIC_SOURCE_MARKER,
    _proactive_delivery_directive_block,
    _proactive_delivery_directive_hit_count,
)
from .mini_game_invite import _mini_game_invite_count_post_response_chat
from .music_recommendation import _append_music_recommendations
from .state import (
    _increment_proactive_chat_total,
    _proactive_feed_rejected_for_takeover,
    _proactive_material_key,
    _release_proactive_turn,
    _record_proactive_chat,
    _record_proactive_material,
    _record_reminiscence_usage,
    _record_source_used,
)

logger = get_module_logger(__name__, "Main")


@dataclass(slots=True)
class ProactiveLifecycle:
    """Explicit owner of normal and exceptional proactive-turn finalization."""

    mgr: Any
    state_event: Any
    lanlan_name: str
    log: logging.Logger | None = None
    done_emitted: bool = False
    screenshot_request_id: str | None = None
    next_schedule_fixed_mode: bool = False
    focus_phase2_reached: bool = False
    focus_episode_token: Any = None
    focus_turn_token: Any = None

    @property
    def _logger(self) -> logging.Logger:
        return self.log or logger

    def set_fixed_schedule(self, enabled: bool) -> None:
        self.next_schedule_fixed_mode = enabled

    def mark_phase2(self, snapshot: dict[str, Any]) -> None:
        self.focus_phase2_reached = True
        self.focus_episode_token = snapshot.get("focus_episode_id")
        self.focus_turn_token = snapshot.get("focus_turn_count")

    def owns_round(self) -> bool:
        """Whether this execution still owns the manager and state-machine round."""
        return (
            self.screenshot_request_id is not None
            and getattr(self.mgr, "_proactive_screenshot_request_id", None) == self.screenshot_request_id
            and getattr(self.mgr.state, "proactive_round_id", self.screenshot_request_id)
            == self.screenshot_request_id
        )

    def clear_screenshot_request(self) -> None:
        """Retire only this round's reply ID, before another round can start."""
        if (
            self.screenshot_request_id is not None
            and getattr(self.mgr, "_proactive_screenshot_request_id", None)
            == self.screenshot_request_id
        ):
            self.mgr._proactive_screenshot_request_id = None

    async def safe_done(self) -> None:
        """Fire DONE at most once without applying normal-exit side effects."""
        if self.done_emitted:
            return
        self.done_emitted = True
        if not self.owns_round():
            return
        self.clear_screenshot_request()
        try:
            await self.mgr.state.fire(self.state_event, round_id=self.screenshot_request_id)
        except Exception as exc:
            self._logger.warning(
                "[%s] PROACTIVE_DONE fire 异常: %s",
                self.lanlan_name,
                exc,
            )

    async def finalize(self, result: ProactiveChatResult) -> ProactiveChatResult:
        """Apply the legacy normal-exit DONE, Focus, and schedule semantics."""
        await self.safe_done()
        body = _ensure_proactive_reason_code(dict(result.body))
        replied = body.get("action") == "chat"
        if not replied:
            self._logger.info(
                "[%s] 主动搭话本轮未发起：%s",
                self.lanlan_name,
                body.get("message") or body.get("error") or "(无原因说明)",
            )
        if self.focus_phase2_reached:
            try:
                await self.mgr._focus_idle_cooldown(
                    replied=replied,
                    episode_token=self.focus_episode_token,
                    turn_token=self.focus_turn_token,
                )
            except Exception as exc:
                self._logger.debug(
                    "[%s] focus idle cooldown failed: %s",
                    self.lanlan_name,
                    exc,
                )
        body.setdefault(
            "next_schedule_fixed_mode",
            self.next_schedule_fixed_mode,
        )
        return ProactiveChatResult(body=body, status_code=result.status_code)


@dataclass(frozen=True, slots=True)
class CommittedDelivery:
    """Delivery facts that may be recorded only after a successful commit."""

    turn_id: str
    primary_channel: str
    source_links: list[dict[str, Any]]
    delivered_tag: str
    delivered_music_link: dict[str, Any] | None
    is_music_used: bool
    action_note: str
    vision_screenshot_b64: str | None


@dataclass(frozen=True, slots=True)
class DeliveryCommit:
    """Either a terminal pass result or successfully committed delivery facts."""

    result: ProactiveChatResult | None
    delivery: CommittedDelivery | None
    # Cards whose own visible text hit a ban when the gate dropped the
    # delivery. The caller records them in source history like delivered
    # cards, so a banned hot card decays instead of being picked again.
    blocked_links: tuple[dict[str, Any], ...] = ()


def _get_internal_http_client():
    """Keep the memory-server client import lazy, as in the legacy handler."""
    from utils.internal_http_client import get_internal_http_client

    return get_internal_http_client()


def _is_link_selected(
    selected_link: dict[str, Any] | None,
    source_links: list[dict[str, Any]],
) -> bool:
    """Match a selected candidate against links that were actually delivered."""
    if not selected_link:
        return False
    target_url = (selected_link.get("url") or "").strip()
    if target_url:
        return any(
            (link.get("url") or "").strip() == target_url
            for link in source_links
            if link
        )
    target_signature = (
        (selected_link.get("title") or "").strip(),
        (selected_link.get("artist") or "").strip(),
        (selected_link.get("source") or "").strip(),
    )
    return any(
        (
            (link.get("title") or "").strip(),
            (link.get("artist") or "").strip(),
            (link.get("source") or "").strip(),
        )
        == target_signature
        for link in source_links
        if link
    )


async def _commit_proactive_delivery(
    *,
    mgr: Any,
    proactive_sid: Any,
    lanlan_name: str,
    response_text: str,
    source_tag: str,
    active_channels: list[str],
    selected_web_link: dict[str, Any] | None,
    selected_music_link: dict[str, Any] | None,
    selected_meme_link: dict[str, Any] | None,
    music_content: dict[str, Any] | None,
    is_music_used: bool,
    is_playing_music: bool,
    music_cooldown: bool,
    vision_content: dict[str, Any] | None,
    phase2_use_vision: bool,
    screenshot_b64: str | None,
    proactive_lang: str,
    master_name: str,
    log: logging.Logger | None = None,
    round_id: str | None = None,
    vision_consent_epoch: int | None = None,
) -> DeliveryCommit:
    """Build, feed, and atomically finish one proactive delivery.

    ``vision_consent_epoch`` is the revocation epoch the round started under;
    the screenshot is staged for the next user turn only while it still holds.
    """
    active_logger = log or logger
    # The TTS/commit critical sections recheck round ownership themselves.
    delivery_round = {"expected_round_id": round_id} if round_id is not None else {}
    has_music_topic = "music" in active_channels
    primary_channel, source_links = build_proactive_response(
        source_tag,
        {
            "lanlan_name": lanlan_name,
            "is_music_used": is_music_used,
            "selected_web_link": selected_web_link,
            "selected_music_link": selected_music_link,
            "selected_meme_link": selected_meme_link,
            "vision_content": vision_content,
        },
    )

    should_try_music_fallback = (
        not is_playing_music
        and not music_cooldown
        and (
            primary_channel == "music"
            or (
                has_music_topic
                and not any(
                    channel in ("vision", "web", "meme") for channel in active_channels
                )
            )
        )
    )
    if should_try_music_fallback:
        if source_links is None:
            source_links = []
        if _append_music_recommendations(source_links, music_content) > 0:
            is_music_used = True

    if is_music_used:
        music_already_appended = any(
            link.get("source") == "音乐推荐" for link in source_links
        )
        if not music_already_appended:
            _append_music_recommendations(source_links, music_content)

    delivered_music_link = selected_music_link or next(
        (
            link
            for link in (source_links or [])
            if isinstance(link, dict) and link.get("source") == "音乐推荐"
        ),
        None,
    )
    if (is_music_used or primary_channel == "music") and delivered_music_link:
        delivered_tag = "MUSIC"
    elif primary_channel == "meme" and selected_meme_link is not None:
        delivered_tag = "MEME"
    else:
        delivered_tag = "CHAT"
        is_music_used = False

    # Ban-topic gate on the full visible payload: the line plus every card
    # that will be shown with it. Must run before the TTS feed below.
    directive_block = await _proactive_delivery_directive_block(
        mgr=mgr,
        proactive_sid=proactive_sid,
        lanlan_name=lanlan_name,
        text=response_text,
        source_links=source_links,
        channel="phase2",
    )
    if directive_block is not None:
        return DeliveryCommit(
            result=ProactiveChatResult(body=directive_block),
            delivery=None,
            blocked_links=tuple(
                link
                for link in source_links
                if _proactive_delivery_directive_hit_count(lanlan_name, "", [link])
            ),
        )

    action_note = build_proactive_action_note(
        primary_channel=primary_channel,
        source_links=source_links,
        language=proactive_lang,
        master_name=master_name,
    )
    staged_screenshot = screenshot_b64 if phase2_use_vision else None
    expected_user_engagement_time = getattr(
        mgr,
        "last_user_engagement_time",
        None,
    )
    try:
        tts_accepted = await mgr.feed_tts_chunk(
            response_text,
            expected_speech_id=proactive_sid,
            expected_user_engagement_time=expected_user_engagement_time,
            **delivery_round,
        )
        if tts_accepted is False and _proactive_feed_rejected_for_takeover(
            mgr,
            proactive_sid,
            expected_user_engagement_time,
        ):
            active_logger.info(
                "[%s] buffered proactive TTS dropped after user interaction or takeover",
                lanlan_name,
            )
            await _release_proactive_turn(mgr, proactive_sid)
            return DeliveryCommit(
                result=ProactiveChatResult(
                    body=_proactive_pass_body(
                        PROACTIVE_REASON_DELIVERY_PREEMPTED,
                        message="proactive TTS skipped: user became active",
                        lanlan_name=lanlan_name,
                        turn_id=mgr.current_speech_id,
                    )
                ),
                delivery=None,
            )
        if tts_accepted is False:
            active_logger.warning(
                "[%s] proactive TTS enqueue failed; committing text without audio",
                lanlan_name,
            )
        committed = await mgr.finish_proactive_delivery(
            response_text,
            expected_speech_id=proactive_sid,
            expected_user_engagement_time=expected_user_engagement_time,
            action_note=action_note,
            source_tag=delivered_tag,
            vision_screenshot_b64=staged_screenshot,
            vision_consent_epoch=vision_consent_epoch,
            **delivery_round,
        )
    except Exception as exc:
        active_logger.warning(
            "[%s] buffered proactive delivery failed: %s",
            lanlan_name,
            exc,
        )
        if not await _release_proactive_turn(mgr, proactive_sid):
            active_logger.info(
                "[%s] buffered delivery failed; turn not released (released=False), skip TTS cleanup",
                lanlan_name,
            )
        return DeliveryCommit(
            result=ProactiveChatResult(
                body=_proactive_pass_body(
                    PROACTIVE_REASON_DELIVERY_FAILED,
                    message="Phase 2 buffered delivery failed",
                )
            ),
            delivery=None,
        )

    if not committed:
        active_logger.info(
            "[%s] 主动搭话被用户接管，短路下游写入（topic/memory/response）",
            lanlan_name,
        )
        # The TTS chunk was accepted before the final engagement check.
        # Retract it when UI-only engagement invalidates the commit.
        await _release_proactive_turn(mgr, proactive_sid)
        return DeliveryCommit(
            result=ProactiveChatResult(
                body=_proactive_pass_body(
                    PROACTIVE_REASON_DELIVERY_PREEMPTED,
                    message="proactive delivery skipped: user took over turn",
                    lanlan_name=lanlan_name,
                    turn_id=mgr.current_speech_id,
                )
            ),
            delivery=None,
        )

    return DeliveryCommit(
        result=None,
        delivery=CommittedDelivery(
            # finish_proactive_delivery validated this identity and published
            # under it. Later accounting awaits may admit a new user turn.
            turn_id=proactive_sid,
            primary_channel=primary_channel,
            source_links=source_links,
            delivered_tag=delivered_tag,
            delivered_music_link=delivered_music_link,
            is_music_used=is_music_used,
            action_note=action_note,
            vision_screenshot_b64=staged_screenshot,
        ),
    )


class CommitmentOffer:
    """The promise and optional conflict clarification a Phase 2 prompt carries,
    recorded as offered once the model answered.

    Recorded whatever the answer rather than on delivery only, so a round
    that ends in a pass still counts as an offer and the promise/clarification
    is not picked again next round. ``mark_model_replied`` (the Phase 2
    ``on_model_reply`` hook) only sets a flag: it runs inside the stream, where
    nothing may be awaited. The record itself goes out after generation
    (``record_if_offered``); a round retired before the model was made, or a
    stream that failed before any reply, records nothing, and whatever did
    not land is left to the delivery record (``unrecorded_ids`` and
    ``unrecorded_clarification_ids``).
    """

    def __init__(
        self,
        lanlan_name: str,
        commitment_ids: list[Any],
        *,
        clarification_ids: list[Any] | None = None,
        memory_server_port: int = MEMORY_SERVER_PORT,
    ) -> None:
        self._lanlan_name = lanlan_name
        self._ids = list(commitment_ids)
        self._clarification_ids = list(clarification_ids or [])
        self._memory_server_port = memory_server_port
        self._model_replied = False
        self._landed = not self._ids
        self._clarifications_landed = not self._clarification_ids

    def mark_model_replied(self) -> None:
        self._model_replied = True

    async def record_if_offered(self) -> None:
        if not self._model_replied:
            return
        pending_commitments = [] if self._landed else list(self._ids)
        pending_clarifications = (
            [] if self._clarifications_landed else list(self._clarification_ids)
        )
        if not pending_commitments and not pending_clarifications:
            return
        commitments_ok, clarifications_ok = await _record_proactive_offers(
            self._lanlan_name,
            pending_commitments,
            pending_clarifications,
            clarification_count_ask=False,
            memory_server_port=self._memory_server_port,
        )
        if pending_commitments and commitments_ok:
            self._landed = True
        if pending_clarifications and clarifications_ok:
            self._clarifications_landed = True

    @property
    def unrecorded_ids(self) -> list[Any]:
        return [] if self._landed else list(self._ids)

    @property
    def unrecorded_clarification_ids(self) -> list[Any]:
        return [] if self._clarifications_landed else list(self._clarification_ids)


async def _record_proactive_offers(
    lanlan_name: str,
    commitment_ids: list[Any],
    clarification_ids: list[Any] | None = None,
    *,
    clarification_count_ask: bool = True,
    memory_server_port: int = MEMORY_SERVER_PORT,
) -> tuple[bool, bool]:
    """POST offered promises and conflict clarifications to /record_surfaced.

    ``CommitmentOffer.record_if_offered`` passes ``clarification_count_ask=False``
    so a ``[PASS]`` reply starts the 24h cooldown without burning one of the
    max clarification asks; ``_record_committed_delivery`` later records the
    delivered turn with ``clarification_count_ask=True``.
    """
    payload: dict[str, Any] = {
        "reflection_ids": [],
        "commitment_ids": list(commitment_ids),
    }
    clean_clarifications = list(clarification_ids or [])
    if clean_clarifications:
        payload["clarification_ids"] = clean_clarifications
        if not clarification_count_ask:
            payload["clarification_count_ask"] = False
    try:
        response = await _get_internal_http_client().post(
            f"http://127.0.0.1:{memory_server_port}/record_surfaced/{lanlan_name}",
            json=payload,
            timeout=2.0,
        )
        body = response.json() if response.status_code == 200 else {}
    except Exception as exc:
        logger.debug("[%s] 主动提示提供记录失败，投递时再记: %s", lanlan_name, exc)
        return False, False
    if not isinstance(body, dict):
        return False, False
    return (
        body.get("commitments_recorded") is True,
        body.get("clarifications_recorded") is True,
    )


async def _record_music_link_used(
    music_link: dict[str, Any],
    *,
    memory_dir: str | Path | None = None,
) -> None:
    """Record one track by song identity, the key music selection checks."""
    state_storage_kwargs = (
        {"memory_dir": memory_dir} if memory_dir is not None else {}
    )
    music_title = (
        f"{music_link.get('title', '')} - {music_link.get('artist', '')}"
    ).strip(" -")
    await _record_source_used(
        # Persist song identity, not an expiring/provider-specific playback URL.
        # Selection still checks old URL records for rolling compatibility.
        url="" if music_title else music_link.get("url", "") or "",
        kind="music",
        title=music_title,
        **state_storage_kwargs,
    )


async def _record_selected_sources_used(
    *,
    lanlan_name: str,
    source_links: Iterable[dict[str, Any]],
    is_music_used: bool,
    selected_web_link: dict[str, Any] | None,
    selected_web_topic_key: str | None,
    web_parsed: dict[str, Any] | None,
    selected_music_link: dict[str, Any] | None,
    selected_music_topic_key: str | None,
    selected_meme_link: dict[str, Any] | None,
    selected_meme_topic_key: str | None,
    memory_dir: str | Path | None = None,
) -> None:
    """Record this round's selected sources that appear in ``source_links``.

    Called with the delivered cards after a commit, and with the cards the
    ban-topic gate blocked (see ``_record_blocked_sources_used``).
    """
    source_links = list(source_links)
    state_storage_kwargs = (
        {"memory_dir": memory_dir} if memory_dir is not None else {}
    )
    if selected_web_topic_key and (
        selected_web_link is None or _is_link_selected(selected_web_link, source_links)
    ):
        web_link = selected_web_link or {}
        web_title = web_link.get("title", "") or (
            web_parsed.get("title", "") if web_parsed else ""
        )
        await _record_source_used(
            url=web_link.get("dedupe_key") or web_link.get("url", "") or "",
            kind="web",
            title=web_title,
            **state_storage_kwargs,
        )
        print(
            f"[{lanlan_name}] 已记录 Web source 衰减历史: {selected_web_topic_key[:16]}"
        )

    if selected_music_topic_key and (
        is_music_used or _is_link_selected(selected_music_link, source_links)
    ):
        await _record_music_link_used(
            selected_music_link or {}, **state_storage_kwargs,
        )
        print(
            f"[{lanlan_name}] 已记录音乐 source 衰减历史: "
            f"{selected_music_topic_key[:16]}"
        )

    if selected_meme_topic_key and _is_link_selected(
        selected_meme_link,
        source_links,
    ):
        await _record_source_used(
            url=(selected_meme_link or {}).get("url", "") or "",
            kind="image",
            title=(selected_meme_link or {}).get("title", "") or "",
            **state_storage_kwargs,
        )
        print(
            f"[{lanlan_name}] 已记录表情包 source 衰减历史: "
            f"{selected_meme_topic_key[:16]}"
        )


async def _record_blocked_sources_used(
    *,
    lanlan_name: str,
    blocked_links: Iterable[dict[str, Any]],
    selected_web_link: dict[str, Any] | None,
    selected_web_topic_key: str | None,
    web_parsed: dict[str, Any] | None,
    selected_meme_link: dict[str, Any] | None,
    selected_meme_topic_key: str | None,
    memory_dir: str | Path | None = None,
) -> None:
    """Decay the cards a ban-topic hit blocked, as if they were delivered.

    Only cards whose own text hit are passed in; a card blocked because the
    line hit stays available. A title-only web topic has no card, so it is
    recorded only when delivered. Music is recorded per blocked track card:
    the extra tracks appended next to the selected one are cards of their
    own, and a banned one would otherwise be picked and blocked again.
    """
    blocked_links = list(blocked_links)
    if not blocked_links:
        return
    blocked_music = [
        link for link in blocked_links if link.get("source") == _MUSIC_SOURCE_MARKER
    ]
    for music_link in blocked_music:
        await _record_music_link_used(music_link, memory_dir=memory_dir)
    if blocked_music:
        print(f"[{lanlan_name}] 已记录被拦音乐卡 source 衰减历史: {len(blocked_music)} 张")
    await _record_selected_sources_used(
        lanlan_name=lanlan_name,
        source_links=blocked_links,
        is_music_used=False,
        selected_web_link=selected_web_link,
        selected_web_topic_key=(
            selected_web_topic_key if selected_web_link is not None else None
        ),
        web_parsed=web_parsed,
        # Recorded per card above.
        selected_music_link=None,
        selected_music_topic_key=None,
        selected_meme_link=selected_meme_link,
        selected_meme_topic_key=selected_meme_topic_key,
        memory_dir=memory_dir,
    )


async def _record_committed_delivery(
    *,
    mgr: Any,
    delivery: CommittedDelivery,
    lanlan_name: str,
    response_text: str,
    source_tag: str,
    active_channels: list[str],
    has_unfinished_thread: bool,
    surfaced_reflection_ids: list[Any],
    surfaced_commitment_ids: list[Any] | None = None,
    surfaced_clarification_ids: list[Any] | None = None,
    selected_web_link: dict[str, Any] | None,
    selected_web_topic_key: str | None,
    web_parsed: dict[str, Any] | None,
    selected_music_link: dict[str, Any] | None,
    selected_music_topic_key: str | None,
    selected_meme_link: dict[str, Any] | None,
    selected_meme_topic_key: str | None,
    meme_content: dict[str, Any] | None,
    memory_server_port: int = MEMORY_SERVER_PORT,
    memory_dir: str | Path | None = None,
    log: logging.Logger | None = None,
) -> ProactiveChatResult:
    """Record post-commit history and return the successful chat contract."""
    active_logger = log or logger
    primary_channel = delivery.primary_channel
    source_links = delivery.source_links
    effective_source_mode = primary_channel.lower()
    if (
        effective_source_mode not in {"music", "both"}
        and delivery.is_music_used
        and delivery.delivered_music_link
    ):
        effective_source_mode = "music"
    state_storage_kwargs = (
        {"memory_dir": memory_dir} if memory_dir is not None else {}
    )

    _record_proactive_chat(lanlan_name, response_text, primary_channel)
    _record_proactive_material(
        lanlan_name,
        delivery.delivered_tag,
        _proactive_material_key(
            delivery.delivered_tag,
            delivery.delivered_music_link,
            meme_content,
        ),
    )
    _mini_game_invite_count_post_response_chat(lanlan_name)
    await _increment_proactive_chat_total(lanlan_name, **state_storage_kwargs)
    if surfaced_reflection_ids:
        _record_reminiscence_usage(lanlan_name)

    if has_unfinished_thread and (source_tag == "CHAT" or primary_channel == "chat"):
        try:
            mgr._activity_tracker.mark_unfinished_thread_used()
            print(f"[{lanlan_name}] 跟进未收尾话题：mark_used")
        except Exception as exc:
            active_logger.warning(
                "[%s] mark_unfinished_thread_used failed: %s",
                lanlan_name,
                exc,
            )

    try:
        memory_base = f"http://127.0.0.1:{memory_server_port}"
        memory_client = _get_internal_http_client()
        commitment_ids = list(surfaced_commitment_ids or [])
        clarification_ids = list(surfaced_clarification_ids or [])
        if surfaced_reflection_ids or commitment_ids or clarification_ids:
            surfaced_payload: dict[str, Any] = {
                "reflection_ids": list(surfaced_reflection_ids),
                "commitment_ids": commitment_ids,
            }
            if clarification_ids:
                surfaced_payload["clarification_ids"] = clarification_ids
            await memory_client.post(
                f"{memory_base}/record_surfaced/{lanlan_name}",
                json=surfaced_payload,
                timeout=5.0,
            )
            print(
                f"[{lanlan_name}] 记录 surfaced 反思: {len(surfaced_reflection_ids)} 条，"
                f"承诺: {len(commitment_ids)} 条"
                + (f"，澄清: {len(clarification_ids)} 条" if clarification_ids else "")
            )
    except Exception as exc:
        active_logger.debug(
            "[%s] 长期记忆后处理失败（不影响主流程）: %s",
            lanlan_name,
            exc,
        )

    await _record_selected_sources_used(
        lanlan_name=lanlan_name,
        source_links=source_links,
        is_music_used=delivery.is_music_used,
        selected_web_link=selected_web_link,
        selected_web_topic_key=selected_web_topic_key,
        web_parsed=web_parsed,
        selected_music_link=selected_music_link,
        selected_music_topic_key=selected_music_topic_key,
        selected_meme_link=selected_meme_link,
        selected_meme_topic_key=selected_meme_topic_key,
        **state_storage_kwargs,
    )

    return ProactiveChatResult(
        body=_proactive_chat_body(
            PROACTIVE_REASON_CHAT_DELIVERED,
            message="主动搭话已发送",
            lanlan_name=lanlan_name,
            source_mode=effective_source_mode,
            source_tag=source_tag or "unknown",
            active_channels=active_channels,
            source_links=source_links,
            turn_id=delivery.turn_id,
            # UI-only content for this committed visual turn. Do not return the
            # screenshot or infer a screen card from enabled modes alone.
            **({"screen_observation": {"text": response_text}}
               if delivery.vision_screenshot_b64 and response_text.strip()
               and not source_links and primary_channel in {"chat", "vision", "unknown"}
               else {}),
        )
    )
