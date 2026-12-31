"""Bridge: message_plane PUB → agent event bus (AGENT_PUSH_ADDR).

Subscribes to the message_plane PUB endpoint, watches for v2 push_message
payloads, and translates them into the legacy ``proactive_message`` /
``music_play_url`` / ``music_allowlist_add`` events that main_server's
``handle_agent_event`` already understands.

The v2 schema (``visibility`` + ``ai_behavior`` + ``parts``) is the single
source of truth — see :mod:`plugin.sdk.shared.core.push_message_schema`.
Legacy ``message_type`` payloads still arrive when an older plugin is
loaded; the SDK adapter (``plugin.core.context.PluginContext.push_message``)
runs the v1→v2 translation client-side so by the time the payload reaches
this bridge it always has v2 fields populated.

Flow: plugin ─(ZMQ ingest)→ message_plane ─(PUB)→ **this bridge** ─(PUSH)→ main_server PULL
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
from typing import Any

from plugin.logging_config import get_logger
from plugin.sdk.shared.core.push_message_schema import AI_BEHAVIOR_VALUES
from plugin.server.application.plugins.push_tool_scope import every_tool

try:
    import zmq
except Exception:  # pragma: no cover
    zmq = None

logger = get_logger("server.messaging.proactive_bridge")


# Map ai_behavior → the legacy delivery_mode the existing main_server
# proactive_message handler understands: respond → "proactive", read →
# "passive", blind → "silent" (LLM channel skipped).
#
# ``visibility`` is NOT consulted here, despite the signature: it decides
# where the plugin's own parts render, which is a separate question the
# host answers on its own. Chat rendering is gated on "chat" membership in
# ``_handle_agent_event``; the HUD agent_notification is gated on "hud"
# membership there too, so a proactive_message no longer implies a HUD
# toast. The parameter is kept so the call site reads as the full
# (visibility, ai_behavior) pair the schema defines.
def _resolve_delivery_mode(visibility: list[str], ai_behavior: str) -> str:
    if ai_behavior == "respond":
        return "proactive"
    if ai_behavior == "read":
        return "passive"
    return "silent"


def _plugin_display_name(plugin_id: str) -> str:
    """The plugin's name as the user knows it, or "" when it cannot be read now. Never blocks."""
    try:
        from plugin.core.read_facade import get_plugin_host_read_facade

        return (get_plugin_host_read_facade().get_plugin_display_name_nowait(plugin_id) or "").strip()
    except Exception as exc:
        logger.debug("plugin display name unavailable: plugin={} error={}", plugin_id, type(exc).__name__)
        return ""


def _positive_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        normalized = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    if not math.isfinite(normalized) or normalized <= 0.0:
        return None
    return normalized


def _aggregate_text_parts(parts: list[dict[str, Any]]) -> str:
    """Concatenate ``type=text`` parts into a single string."""
    pieces: list[str] = []
    for p in parts:
        if not isinstance(p, dict):
            continue
        if p.get("type") == "text":
            t = p.get("text")
            if isinstance(t, str) and t:
                pieces.append(t)
    return "\n".join(pieces).strip()


def _media_parts(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter for image/audio/video parts.

    The result is only used to decide whether this push carries a payload
    worth forwarding (``has_ai_payload``). The canonical ``parts`` list is
    what actually rides on the event; the host derives its own model and
    chat views from it.
    """
    out: list[dict[str, Any]] = []
    for p in parts:
        if not isinstance(p, dict):
            continue
        if p.get("type") in ("image", "audio", "video"):
            entry: dict[str, Any] = {"type": p.get("type")}
            if isinstance(p.get("binary_base64"), str):
                entry["binary_base64"] = p["binary_base64"]
            if isinstance(p.get("url"), str):
                entry["url"] = p["url"]
            if isinstance(p.get("mime"), str):
                entry["mime"] = p["mime"]
            out.append(entry)
    return out


def _ui_action_parts(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [p for p in parts if isinstance(p, dict) and p.get("type") == "ui_action"]


def _resolve_agent_push_addr() -> str:
    raw = os.getenv("NEKO_ZMQ_AGENT_PUSH_PORT", "").strip()
    if raw:
        try:
            port = int(raw)
            if 1 <= port <= 65535:
                return f"tcp://127.0.0.1:{port}"
        except (ValueError, TypeError):
            pass
    return "tcp://127.0.0.1:48962"


class ProactiveBridge:
    """Daemon thread that relays plugin push_message payloads to main_server."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # Set only after SUB/PUSH creation, connect, and SUBSCRIBE all succeed (this does
        # not guarantee that the remote side is connected or has processed the subscription). Startup order depends on this:
        # an autostart plugin may call push_message() in its startup hook, while PUB silently drops messages sent to absent subscribers —
        # a character may never speak a message pushed in that window, even though push_message() returned
        # submitted=True. Moving the bridge before plugins only starts the timer earlier; the window
        # remains (the brief period before SUBSCRIBE propagates to the PUB side).
        self._subscribed = threading.Event()
        self._startup_finished = threading.Event()

    def start(self) -> None:
        if zmq is None:
            logger.warning("pyzmq not available; proactive bridge disabled")
            return
        if self._thread is not None and self._thread.is_alive():
            return
        # Use a new event instead of clearing the shared one: stop() has a bounded join, and after a timeout
        # the old thread may still be shutting down. Clearing the event it waits on would pull it back into the send/receive loop — its subscription
        # still targets the retired PUB endpoint, and it would publish to the same PUSH alongside the new thread. Its
        # own event remains set, so it exits on its own schedule and cannot be revived.
        self._stop = threading.Event()
        # _subscribed is also recreated for each generation instead of clearing a shared event: the retired thread holds
        # its own generation's event; even if it reaches the ready signal after stop, it sets only its own
        # invalidated event and cannot affect the new generation. wait_until_subscribed() reads
        # self._subscribed (the new generation), so a previous run cannot falsely signal readiness. This is the same design as rebinding _stop
        # for every generation; no extra lock is needed to protect generation changes.
        subscribed = threading.Event()
        self._subscribed = subscribed
        # Wake startup waiters on either setup success or failure, without
        # conflating completion with readiness. Retired generations keep their
        # own event, just like stop and subscribed.
        startup_finished = threading.Event()
        self._startup_finished = startup_finished
        t = threading.Thread(
            target=self._run,
            args=(self._stop, subscribed, startup_finished),
            daemon=True,
            name="proactive-bridge",
        )
        self._thread = t
        t.start()
        logger.info("proactive bridge started")

    def wait_until_subscribed(self, timeout: float) -> bool:
        """Wait until socket setup succeeds, fails, or the generation stops.

        Returns False on timeout, setup failure, stop, or a never-started bridge. The
        caller must not be blocked by a bridge that is disabled or already
        dead, only by one that is still coming up.

        ⚠️ This is not a mathematically airtight close. A successful ZMQ SUBSCRIBE does not mean the PUB side has processed
        the subscription yet (the classic slow joiner), so a very small gap remains. To close it completely, the bridge would need to
        read the store once after startup and deduplicate by message_id — which risks duplicate delivery
        (the character says the same sentence twice) and is outside this change's scope.
        """
        t = self._thread
        subscribed = self._subscribed
        startup_finished = self._startup_finished
        stop = self._stop
        if t is None or not t.is_alive():
            return subscribed.is_set() and not stop.is_set()
        startup_finished.wait(timeout)
        return subscribed.is_set() and not stop.is_set()

    def is_alive(self) -> bool:
        """Whether the bridge is running without a known startup failure or stop.

        ``wait_until_subscribed`` answers ``False`` both for a bridge that is
        still coming up and for one that never started or has died, and those
        want opposite handling: the first heals on its own, the second recovers
        only if something restarts it. Callers that must tell them apart ask here.
        """
        t = self._thread
        return (
            t is not None and t.is_alive()
            and not self._stop.is_set()
            and not (self._startup_finished.is_set() and not self._subscribed.is_set())
        )

    def stop(self) -> None:
        self._stop.set()
        # Wake anyone waiting for subscription: once the bridge stops, there will be no subscription, so let them proceed
        # instead of turning shutdown into a timeout-length hang.
        self._startup_finished.set()
        t = self._thread
        self._thread = None
        if t is not None and t.is_alive():
            t.join(timeout=2.0)

    def _run(
        self, stop: threading.Event, subscribed: threading.Event,
        startup_finished: threading.Event,
    ) -> None:
        # All three events belong to THIS generation, handed over at
        # start. Never read the rebound instance events here -- those names are
        # rebound for each new thread, so reading them here would let a retired
        # thread obey its successor's lifetime, or certify readiness for a
        # generation that is not its own.
        from plugin.settings import MESSAGE_PLANE_ZMQ_PUB_ENDPOINT

        pub_endpoint = os.getenv(
            "NEKO_MESSAGE_PLANE_ZMQ_PUB_ENDPOINT",
            str(MESSAGE_PLANE_ZMQ_PUB_ENDPOINT),
        )
        agent_push_addr = _resolve_agent_push_addr()

        # No fixed wait before connecting. Server startup binds the plane PUB
        # synchronously (MessagePlanePubServer.__post_init__) before it starts
        # this bridge, so the endpoint is already listening; and even if a peer
        # binds later, ZeroMQ connect is asynchronous and reconnects, replaying
        # the subscription on each attach. A delay before SUBSCRIBE only
        # postpones subscription -- it never closes the PUB/SUB slow-joiner
        # window. Readiness is gated on _subscribed (set below), which startup
        # waits for before admitting autostart plugins.
        if stop.is_set():
            startup_finished.set()
            return

        sub_sock = None
        push_sock = None
        try:
            ctx = zmq.Context.instance()
            sub_sock = ctx.socket(zmq.SUB)
            sub_sock.linger = 0
            sub_sock.setsockopt(zmq.RCVTIMEO, 1000)
            sub_sock.connect(pub_endpoint)
            sub_sock.setsockopt_string(zmq.SUBSCRIBE, "messages.")

            push_sock = ctx.socket(zmq.PUSH)
            push_sock.linger = 1000
            push_sock.connect(agent_push_addr)
        except Exception as exc:
            # Socket setup failed. Do NOT signal readiness: a bridge that dies
            # here must report not-alive so startup's wait_for_proactive_subscriber
            # falls through to the proactive_bridge_is_alive() check and marks the
            # delivery path incomplete. Signalling ready with a dead forwarder is
            # the silent non-delivery this whole mechanism exists to prevent --
            # push_message() would keep answering submitted=True.
            logger.warning(
                "proactive bridge socket setup failed: err_type={}, err={}",
                type(exc).__name__, str(exc),
            )
            for sock in (sub_sock, push_sock):
                if sock is not None:
                    try:
                        sock.close(linger=0)
                    except Exception:
                        pass
            startup_finished.set()
            return

        if stop.is_set():
            # This generation was retired mid-setup; do not report it as ready.
            for sock in (sub_sock, push_sock):
                if sock is not None:
                    try:
                        sock.close(linger=0)
                    except Exception:
                        pass
            startup_finished.set()
            return

        # Signal readiness only once BOTH sockets exist: the SUB is subscribed
        # and connect has been issued for PUSH (remote attachment is asynchronous).
        # Setting this right after SUBSCRIBE (before push_sock was built) let a failure in between
        # latch the bridge as ready while it could receive but never forward.
        # Sets THIS generation's event, so a retired thread can never certify a
        # successor that has not finished its own setup.
        subscribed.set()
        startup_finished.set()

        logger.info(
            "proactive bridge socket setup complete: sub={} push={}",
            pub_endpoint,
            agent_push_addr,
        )

        try:
            while not stop.is_set():
                try:
                    parts_raw = sub_sock.recv_multipart()
                except zmq.Again:
                    continue
                except Exception as e:
                    if not stop.is_set():
                        logger.debug("proactive bridge recv error: {}", e)
                        time.sleep(0.1)
                    continue

                if len(parts_raw) < 2:
                    continue

                try:
                    event = json.loads(parts_raw[1])
                except Exception:
                    continue

                payload = event.get("payload") if isinstance(event, dict) else None
                if not isinstance(payload, dict):
                    continue

                try:
                    self._dispatch(payload, push_sock)
                except Exception as e:
                    logger.error("Error dispatching push payload: {}", e)
                    continue
        finally:
            try:
                sub_sock.close(linger=0)
            except Exception:
                pass
            try:
                push_sock.close(linger=0)
            except Exception:
                pass

    def _dispatch(self, payload: dict[str, Any], push_sock: Any) -> None:
        """Translate a v2 (or legacy-shimmed) push payload into legacy
        agent-event-bus events and PUSH them to main_server.

        A single push_message can produce multiple events:

        * ``proactive_message`` (text + media for AI session, including
          delivery_mode silent for HUD-only notifications)
        * ``music_play_url`` / ``music_allowlist_add`` (UI side effects
          carried as ui_action parts)

        Empty plumbing — no parts and no actionable signal — is dropped
        with a debug log so plugin authors notice on first run.
        """
        plugin_id = payload.get("plugin_id", "")
        timestamp = payload.get("time", "")
        raw_metadata = payload.get("metadata")
        metadata = dict(raw_metadata) if isinstance(raw_metadata, dict) else {}
        expires_in_s = _positive_finite_float(metadata.get("expires_in_s"))
        if expires_in_s is None:
            metadata.pop("expires_in_s", None)
        else:
            metadata["expires_in_s"] = expires_in_s
        # The author's own statement that this push only asks for speech. Only
        # a real boolean counts; the push's text is never inspected for it.
        speech_only = metadata.get("speech_only") is True
        if not speech_only:
            metadata.pop("speech_only", None)

        # v2 fields are guaranteed by the SDK adapter's translate step,
        # but accept legacy shapes too for safety.
        schema = payload.get("schema")
        visibility = payload.get("visibility") if isinstance(payload.get("visibility"), list) else []
        ai_behavior = payload.get("ai_behavior")
        if ai_behavior not in AI_BEHAVIOR_VALUES:
            ai_behavior = "respond"
        parts = payload.get("parts") if isinstance(payload.get("parts"), list) else []
        # Proactive-delivery hints (priority ordering + coalescing). Carried
        # through to the main_server callback so ProactiveDeliveryManager can
        # order/coalesce. Repo-wide convention: HIGHER number = more
        # important (bilibili gift/SC=9, memo reminder=8). A missing or
        # unparseable priority falls back to 0 = least important, so a cue
        # that never set one cannot preempt a cue that did. Nothing rescales
        # it downstream — main_logic.proactive_delivery.effective_priority
        # just int()s the value and the queue sorts by (-priority, seq).
        try:
            # OverflowError: plugin payload is boundary input; JSON
            # Infinity/-Infinity → non-finite float → int() raises. Must not
            # let a malformed priority drop the whole message at the bridge.
            priority = int(payload.get("priority", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            priority = 0
        coalesce_key = payload.get("coalesce_key")
        if not isinstance(coalesce_key, str):
            coalesce_key = ""

        target_lanlan = payload.get("target_lanlan") or metadata.get("target_lanlan") or None

        events_out: list[dict[str, Any]] = []

        # Cards use their own display-only event, including updates with no text.
        if "chat" in visibility:
            for part in parts:
                if isinstance(part, dict) and part.get("type") == "html_card":
                    events_out.append({
                        "event_type": "plugin_card", "plugin_id": plugin_id,
                        "lanlan_name": target_lanlan, "card": part,
                    })

        # ---- ui_action parts → frontend control events ----
        for ui in _ui_action_parts(parts):
            action = ui.get("action")
            if action == "media_play_url":
                url = ui.get("url") or metadata.get("url")
                if not isinstance(url, str) or not url.strip():
                    logger.debug(
                        "ui_action=media_play_url missing url; plugin={}",
                        plugin_id,
                    )
                    continue
                events_out.append(
                    {
                        "event_type": "music_play_url",
                        "lanlan_name": target_lanlan,
                        "url": url,
                        "name": ui.get("name") or metadata.get("name"),
                        "artist": ui.get("artist") or metadata.get("artist"),
                        "source": plugin_id,
                        "timestamp": timestamp,
                    }
                )
            elif action == "media_allowlist_add":
                domains = ui.get("domains") or metadata.get("domains") or []
                http_urls = ui.get("http_urls") or metadata.get("http_urls") or []
                if not isinstance(domains, list):
                    domains = []
                if not isinstance(http_urls, list):
                    http_urls = []
                if not domains and not http_urls:
                    logger.debug(
                        "ui_action=media_allowlist_add missing domains/http_urls; plugin={}",
                        plugin_id,
                    )
                    continue
                events_out.append(
                    {
                        "event_type": "music_allowlist_add",
                        "lanlan_name": target_lanlan,
                        "domains": list(domains),
                        "http_urls": list(http_urls),
                        "source": plugin_id,
                        "timestamp": timestamp,
                    }
                )
            elif action == "jukebox_control":
                jukebox_action = ui.get("jukebox_action")
                if not isinstance(jukebox_action, str) or not jukebox_action.strip():
                    logger.debug(
                        "ui_action=jukebox_control missing action; plugin={}",
                        plugin_id,
                    )
                    continue
                events_out.append(
                    {
                        "event_type": "jukebox_control",
                        "lanlan_name": target_lanlan,
                        "action": jukebox_action,
                        "query": ui.get("query"),
                        "value": ui.get("value"),
                        "mode": ui.get("mode"),
                        "source": plugin_id,
                        "timestamp": timestamp,
                    }
                )
            else:
                logger.warning(
                    "ui_action with unknown action={!r}; plugin={}",
                    action, plugin_id,
                )

        # ---- text + media parts → proactive_message (or HUD-only) ----
        raw_text = _aggregate_text_parts(parts)
        display_text = callback_text = raw_text
        # The HUD preview and the character have separate text budgets.
        # Chat and cards still receive the original parts.
        if raw_text:
            try:
                from config.agent_settings import AGENT_CALLBACK_TEXT_MAX_TOKENS
                from utils.result_parser import parse_push_message_content

                display_text = parse_push_message_content(raw_text)
                callback_text = (
                    display_text
                    if ai_behavior == "blind"
                    else parse_push_message_content(raw_text, limit=AGENT_CALLBACK_TEXT_MAX_TOKENS)
                )
            except Exception as exc:
                logger.debug(
                    "parse_push_message_content failed (fallback to raw): {}",
                    exc,
                )
        from plugin.core.video_store import video_size

        parts = [
            part for part in parts
            if not isinstance(part, dict) or part.get("type") != "video" or (
                isinstance(part.get("url"), str)
                and part["url"].startswith("/media/video/")
                and video_size(part["url"].removeprefix("/media/video/"), str(plugin_id)) is not None
            )
        ]
        media = _media_parts(parts)
        has_ai_payload = bool(callback_text) or bool(media)

        if has_ai_payload or "hud" in visibility:
            delivery_mode = _resolve_delivery_mode(visibility, ai_behavior)
            proactive_event: dict[str, Any] = {
                "event_type": "proactive_message",
                "lanlan_name": target_lanlan,
                "text": display_text,
                "summary": callback_text,
                "detail": callback_text,
                "channel": f"plugin:{plugin_id}" if plugin_id else "plugin",
                "task_id": metadata.get("task_id", ""),
                "success": True,
                "status": "completed",
                "delivery_mode": delivery_mode,
                "source_kind": "plugin",
                "source_name": str(plugin_id) if plugin_id else "",
                "timestamp": timestamp,
                "metadata": metadata,
                # Preserve canonical order until the final consumer.  The
                # main server derives text/media views for its legacy paths,
                # but chat rendering must not turn image→caption→image into
                # caption→image→image.  Carrying one canonical list also
                # avoids duplicating inline base64 data in this ZMQ frame.
                "parts": parts,
                "visibility": list(visibility),
                "ai_behavior": ai_behavior,
                "priority": priority,
                "coalesce_key": coalesce_key,
            }
            if "hud" in visibility and plugin_id:
                # Who a text in the HUD is from, by the name the user knows.
                label = _plugin_display_name(str(plugin_id))
                if label:
                    proactive_event["source_label"] = label
                # Written with the old delivery="silent" / reply=False: the
                # text goes to the HUD status line only, the task HUD does
                # not pop it up (translate_push_message sets the flag).
                if payload.get("legacy_silent") is True:
                    proactive_event["legacy_silent"] = True
            if expires_in_s is not None:
                proactive_event["expires_in_s"] = expires_in_s
            if speech_only:
                proactive_event["speech_only"] = True
            # The user's setting, not the author's: read per push, so a change
            # holds from the next one on.
            if every_tool(str(plugin_id or "")):
                proactive_event["every_tool"] = True
            # delivery_mode="silent" (ai_behavior=blind) tells the
            # proactive_message handler to skip the LLM injection. Whether a
            # HUD agent_notification still fires is decided separately, by
            # "hud" membership in visibility — blind + visibility=["chat"]
            # renders the parts in chat and stays out of the HUD, and
            # blind + visibility=[] produces no user-facing output at all.
            events_out.append(proactive_event)

        if not events_out:
            logger.debug(
                "push payload produced no events: plugin={} schema={} parts={}",
                plugin_id, schema, len(parts),
            )
            return

        for ev in events_out:
            try:
                push_sock.send_json(ev, zmq.NOBLOCK)
                logger.info(
                    "proactive bridge forwarded: plugin={} event={}",
                    plugin_id, ev.get("event_type"),
                )
            except Exception as e:
                logger.warning("proactive bridge push failed: {}", e)


_bridge = ProactiveBridge()


def start_proactive_bridge() -> None:
    _bridge.start()


def wait_for_proactive_subscriber(timeout: float) -> bool:
    """Wait for the bridge's SUB socket before anything may publish."""
    return _bridge.wait_until_subscribed(timeout)


def proactive_bridge_is_alive() -> bool:
    """Whether the bridge thread is running. See ``ProactiveBridge.is_alive``."""
    return _bridge.is_alive()


def stop_proactive_bridge() -> None:
    _bridge.stop()
