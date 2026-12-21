"""Trusted media library endpoints used exclusively by the official SDK host."""
import asyncio
import math
import sqlite3
import time
from collections import deque
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

from main_logic.watch_together import maintenance
from main_logic.watch_together.library import application_library
from main_logic.watch_together.telemetry import count

router = APIRouter(prefix="/api/watch-together", tags=["watch-together"])
# One live-line generation per scene route at a time.
_LIVE_BUSY_KEY = "_watch_live_busy"
# Route-state keys: the viewing session each counter last counted, and whether the route has played.
_COUNTED_KEYS = {"play": "_watch_counted_play", "ended": "_watch_counted_ended"}
_ROUTE_PLAYED_KEY = "_watch_route_played"
_CARD_KEY = "_watch_card_key"


@router.on_event("shutdown")
async def stop_maintenance():
    # Started by the main server once storage is ready; see maintenance.schedule.
    await maintenance.stop()


def _library_call(method, *args):
    return getattr(application_library(), method)(*args)


@router.get("/history")
async def history(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
    def read():
        library = application_library()
        return {**library.history_page(limit, offset), "watches": library.watches()}
    return await asyncio.to_thread(read)


@router.get("/watches")
async def watches(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
    return await asyncio.to_thread(_library_call, "watch_page", limit, offset)


@router.get("/jobs/{job}/{version}")
async def timeline(job: str, version: str):
    def load():
        library = application_library()
        # The scene loads a video here before playing it; cleanup keeps its media
        # for a while. Recorded first: a cleanup run either sees it or has finished.
        try:
            library.mark_opened(job, version)
        except sqlite3.Error as exc:
            # Only the cleanup protection is lost; the video still loads.
            print(f"Watch open record failed: {type(exc).__name__}")
        return library.timeline(job, version)
    try:
        return await asyncio.to_thread(load)
    except (KeyError, ValueError, OSError):
        raise HTTPException(404, "Timeline unavailable")


@router.get("/media/{job}/{version}/{filename:path}")
async def media(job: str, version: str, filename: str):
    def locate():
        path = _library_call("resource", job, version, filename)
        # Cleanup deletes evicted videos' media and analysis frames; their manifest entries stay.
        if not path.is_file():
            raise KeyError(filename)
        return path
    try:
        path = await asyncio.to_thread(locate)
    except KeyError:
        raise HTTPException(404)
    # Resource names come from the immutable manifest, never a filesystem join.
    from pathlib import PurePosixPath
    media_types = {'.mp4': 'video/mp4', '.webm': 'video/webm', '.wav': 'audio/wav',
                   '.mp3': 'audio/mpeg', '.ogg': 'audio/ogg', '.m4a': 'audio/mp4',
                   '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png',
                   '.webp': 'image/webp', '.gif': 'image/gif', '.avif': 'image/avif'}
    media_type = media_types.get(PurePosixPath(filename).suffix.lower())
    return FileResponse(path, media_type=media_type or 'application/octet-stream',
                        filename=None if media_type else PurePosixPath(filename).name,
                        headers={'X-Content-Type-Options': 'nosniff',
                                 'Content-Security-Policy': "sandbox; default-src 'none'"})


async def _same_origin_object(request: Request) -> dict:
    origin = request.headers.get("origin")
    if origin and urlparse(origin).netloc != request.url.netloc:
        raise HTTPException(403, "Origin mismatch")
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid JSON")
    if not isinstance(data, dict):
        raise HTTPException(400, "Expected an object")
    return data


def _active_scene_state(data: dict) -> dict:
    from main_routers.game_router.runtime import _sdk_route_instance_error
    from utils.game_route_state import _get_active_game_route_state
    state = _get_active_game_route_state(str(data.get("lanlan_name", "")), "watch-together")
    if (not state or not state.get("game_route_active") or state.get("_exit_flow_started")
            or str(state.get("session_id")) != str(data.get("session_id"))
            or _sdk_route_instance_error(state, data)):
        raise HTTPException(409, "Scene session is no longer active")
    return state


def _scene_reader(data, state):
    """Recheck the original activation without retaining its dialog or request body."""
    activation = state.get("_route_activation_id")
    instance = state.get("_sdk_route_instance_id")
    identity = {"lanlan_name": str(data.get("lanlan_name", "")), "session_id": state.get("session_id"),
                "sdk_route_instance_id": instance}

    def active():
        try:
            current = _active_scene_state(identity)
        except HTTPException:
            return None
        if (current.get("_route_activation_id") == activation
                and current.get("_sdk_route_instance_id") == instance):
            return current
        return None

    return active


def _finite_number(value, low, high):
    if isinstance(value, bool):
        raise ValueError()
    number = float(value)
    if not math.isfinite(number) or not low <= number <= high:
        raise ValueError()
    return number


@router.post("/live")
async def live(request: Request):
    """Speak held plugin responses in a reaction gap, or an automatic-mode intermission."""
    data = await _same_origin_object(request)
    state = _active_scene_state(data)
    action = data.get("action")
    job, version = data.get("job"), data.get("version")
    if (action not in ("interject", "intermission")
            or not all(isinstance(value, str) and 0 < len(value) <= 128 for value in (job, version))):
        raise HTTPException(400, "Invalid live request")
    from main_logic.watch_together import live as live_lines
    position = seconds = 0.0
    if action == "interject":
        try:
            position = _finite_number(data.get("position"), 0, 86400)
            seconds = _finite_number(data.get("gap"), 0, 600)
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(400, "Invalid live request")
    from main_routers.game_router.route_lifecycle import _TAKEOVER_CALLBACK_INBOX_KEY
    inbox = state.get(_TAKEOVER_CALLBACK_INBOX_KEY)
    if action == "interject" and (inbox is None or not inbox.pending):
        return {"lines": []}
    if state.get(_LIVE_BUSY_KEY):
        return {"lines": [], "busy": True}
    from main_routers.shared_state import get_session_manager
    from main_routers.game_router.char_info import _extract_request_render_language_full
    from main_logic.watch_together.preparation import session_language
    manager = get_session_manager().get(str(data.get("lanlan_name", "")))
    if not manager:
        raise HTTPException(409, "Character session unavailable")
    from main_logic.role_runtime import actions

    # A gap reply belongs to this turn. A summary can outlive that turn but
    # never a video change, an active speaker or an explicit quiet request.
    ticket = actions.capture(manager, f"watch.{action}", source="activity",
                             scope="turn" if action == "interject" else "session")
    active = _scene_reader(data, state)
    watch_id = state.get("watch_together_id")
    state[_LIVE_BUSY_KEY] = True
    callbacks = []
    completed = False
    try:
        if not ticket.can_speak() or not ticket.claim():
            return {"lines": []}
        # An input during the read can close this gap. Populate the same list
        # only after a successful read so the guard also sees later withdrawals.
        owner, live_window = live_lines.capture_window(manager, action, callbacks)

        def current():
            return (active() is state and state.get("watch_together_id") == watch_id
                    and ticket.can_speak() and live_window())

        try:
            video = await asyncio.to_thread(lambda: live_lines.video_context(application_library(), job, version))
        except (KeyError, ValueError, OSError):
            raise HTTPException(404, "Timeline unavailable")
        if active() is not state or state.get("watch_together_id") != watch_id:
            return {"lines": []}
        if inbox is not None:
            limit = live_lines.INTERJECT_TAKE if action == "interject" else live_lines.INTERMISSION_TAKE
            callbacks.extend(inbox.take(limit))
        language = session_language(manager, _extract_request_render_language_full(data))
        # Leave a second of margin so the line ends before the next reaction.
        speakable = max(2.0, min(10.0, seconds - 1.0))

        async def produce():
            if not current() or (action == "interject" and not callbacks):
                return None
            lines = await live_lines.compose(manager, mode=action, callbacks=callbacks, video=video,
                                             language=language, position=position, seconds=speakable,
                                             window=(owner, current))
            if lines is None or not current():
                return None
            return await live_lines.speak(manager, lines, language)

        spoken = await asyncio.wait_for(produce(), 90)
        from main_logic.proactive_delivery import callback_is_expired
        # Legacy managers without a role also need the original cue deadline.
        stale = action == "interject" and all(callback_is_expired(callback) for callback in callbacks)
        if spoken is None or stale or not current():
            return {"lines": []}
        # A completed empty answer still consumes cues but counts no spoken line.
        completed = True
        if spoken:
            count("watch_together_live_spoken", action=action)
        return {"lines": spoken}
    except (HTTPException, asyncio.CancelledError):
        raise
    except Exception as exc:
        print(f"Watch live {action} failed: {type(exc).__name__}")
        return {"lines": [], "error": type(exc).__name__}
    finally:
        state[_LIVE_BUSY_KEY] = False
        ticket.finish("done" if completed else "skipped")
        live_lines.settle(callbacks, completed)


@router.get("/live-audio/{token}")
async def live_audio(token: str):
    from fastapi.responses import Response
    from main_logic.watch_together.live import read_audio
    data = read_audio(token)
    if data is None:
        raise HTTPException(404)
    return Response(data, media_type="audio/wav",
                    headers={'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store',
                             'Content-Security-Policy': "sandbox; default-src 'none'"})


def _viewing(name):
    """Find only the named participant's optional, role-local playback state."""
    from main_logic.role_runtime import settings

    if not settings.enabled() or not isinstance(name, str) or not name:
        return None
    from main_logic.role_runtime.runtime import get_runtime
    from main_routers.shared_state import get_session_manager

    try:
        manager = get_session_manager().get(name)
        if getattr(manager, "lanlan_name", None) != name:
            return None
        owner = get_runtime(manager)
        return owner.component("viewing") if owner is not None else None
    except Exception:
        # During role startup the original history write must still run.
        return None


async def _record_watch(state, name, identifier, position, event, *, active=None):
    """Keep the original write, then report only a still-current observation."""
    viewing = _viewing(name)
    observed = time.monotonic() if viewing is not None else None
    await asyncio.to_thread(_library_call, "record_watch", identifier, position, event)
    if active is not None and active() is not state:
        return False
    if viewing is not None and state.get("watch_together_id") == identifier:
        viewing.record(identifier, event["type"], position, observed)
    return True


@router.post("/watch")
async def watch(request: Request):
    data = await _same_origin_object(request)
    state = _active_scene_state(data)
    active = _scene_reader(data, state)
    try:
        if data.get("action") == "start":
            viewing = _viewing(data["lanlan_name"])
            started = viewing.selection_snapshot() if viewing is not None else None
            identifier = await asyncio.to_thread(_library_call, "start_watch", data["job"], data["version"], data["lanlan_name"])

            def still_selected():
                route = active()
                return route is not None and route.get("watch_together_id") == identifier

            # A replacement can reuse the role and session ID. Check before
            # selected() can clear a newer position or close its browser.
            if active() is not state or (viewing is not None and not viewing.selected(
                    identifier, started=started, current=still_selected)):
                # A library entry alone is not permission to mount a stale movie.
                # Old scenes mount every successful response, so fail closed there.
                if data.get("report_superseded") is True:
                    return {"status": "superseded"}
                raise HTTPException(409, "Viewing session mismatch")
            # Read only now: two overlapping starts both waited above, and the
            # one that resumes second replaces what the first one set, not
            # what was there when both began.
            previous = state.get("watch_together_id")
            previous_key = state.get(_CARD_KEY)
            # Both set before anything else can run: an event of the new video
            # must never be counted under the previous video's flag.
            state["watch_together_id"] = identifier
            state[_CARD_KEY] = (data["lanlan_name"], data["job"])
            # Only the scene knows whether automatic watching started this video.
            state["watch_together_automatic"] = data.get("automatic") is True
            if isinstance(previous, str) and previous:
                # Switching to another video ends the previous one as an experience.
                with _card_save(previous_key, previous) as card:
                    card.saved(data)
            return {"id": identifier}
        identifier = data["id"]
        if state.get("watch_together_id") != identifier:
            raise HTTPException(409, "Viewing session mismatch")
        position = float(data["position"])
        if not math.isfinite(position) or not 0 <= position <= 86400:
            raise ValueError()
        event = data["event"]
        if not isinstance(event, dict):
            raise ValueError()
        if event.get("type") not in {"progress", "play", "pause", "seek", "rate", "ended", "audio-started", "audio-ended", "exit"}:
            raise ValueError()
        safe = {"type": event["type"], "cue": str(event.get("cue", ""))[:80]}
        closing = safe["type"] in _EXPERIENCE_EVENTS
        with _card_save(state.get(_CARD_KEY), identifier) if closing else nullcontext() as card:
            current = await _record_watch(state, data.get("lanlan_name"), identifier, position, safe, active=active)
            if current:
                _count_watch_event(state, identifier, safe["type"])
            # A retired scene cannot publish live samples, but the accepted
            # event is saved history. A same-scene switch already queued it.
            if card is not None and state.get("watch_together_id") == identifier:
                card.saved(data)
        return {"ok": True}
    except (KeyError, ValueError, TypeError):
        raise HTTPException(400, "Invalid viewing record")


# Events after which a viewing is written down as a shared experience: the end
# of the video, leaving the scene, and a pause (the last thing the scene
# reports when its window is simply closed).
_EXPERIENCE_EVENTS = frozenset({"ended", "exit", "pause"})


@dataclass(slots=True, repr=False)
class _CardSave:
    identifier: str
    fields: dict | None = None
    ready: bool = False

    def saved(self, data):
        # The library supplies the owner and progress. Only the requested
        # locale is needed by the card writer, never the event or its cue.
        language = data.get("render_language")
        self.fields = {"render_language": language} if isinstance(language, str) else {}


# Only while history writes overlap. The same character can reopen the same
# video under a new SDK activation before the previous exit finishes saving.
_card_saves: dict[tuple[str, str], deque[_CardSave]] = {}


@contextmanager
def _card_save(key, identifier):
    """Submit successful saves in acceptance order without waiting on another request."""
    key = key or ("", identifier)
    saves = _card_saves.setdefault(key, deque())
    entry = _CardSave(identifier)
    saves.append(entry)
    try:
        yield entry
    finally:
        # Failure and cancellation release the slot without writing a card.
        entry.ready = True
        while saves and saves[0].ready:
            item = saves.popleft()
            if item.fields is not None:
                _schedule_watch_experience(item.identifier, item.fields)
        if not saves:
            del _card_saves[key]


# Card writes in flight, one per viewing, and the viewings that reported
# another event while theirs was running (with that event's request fields).
_watch_card_tasks: dict[str, asyncio.Task] = {}
_watch_card_dirty: dict[str, dict] = {}
# The write scheduled last, whatever viewing it belongs to: the next one waits
# for it, so writes reach memory_server in the order they were asked for.
_watch_card_tail: list[asyncio.Task] = []


def _schedule_watch_experience(identifier: str, data: dict) -> None:
    """Write the viewing's card in the background; the request does not wait for memory_server.

    The viewing record is already saved when this is called, and the page
    is waiting for its answer (a new video cannot start until ``start``
    returns). One write per viewing runs at a time. It reads the viewing
    record when it runs, so an event that arrives meanwhile only asks for
    one more pass (sent with the latest event's request fields): the last
    pass always sees the latest record, and an earlier slow request can
    never land after a later one.

    Writes of different viewings run one after another in the order they
    were scheduled. Two viewings of the same video share one card
    (``watch:<job>``); without the order, the write of the viewing that was
    just left could land after the write of the one that replaced it and
    put its older progress back.
    """
    running = _watch_card_tasks.get(identifier)
    if running is not None and not running.done() and running.get_loop() is asyncio.get_running_loop():
        _watch_card_dirty[identifier] = dict(data)
        return
    # No write of this viewing is running on this loop (a task left behind by
    # a loop that has since stopped will never finish and counts as none).
    request_fields = dict(data)
    loop = asyncio.get_running_loop()
    before = _watch_card_tail[-1] if _watch_card_tail else None
    if before is not None and (before.done() or before.get_loop() is not loop):
        before = None

    async def run() -> None:
        try:
            if before is not None:
                # Its outcome is its own; only the order matters here.
                await asyncio.wait({before})
            fields = request_fields
            while True:
                # An event that arrived while this was waiting its turn is covered by this pass.
                fields = _watch_card_dirty.pop(identifier, fields)
                await _record_watch_experience(identifier, fields)
                if identifier not in _watch_card_dirty:
                    return
        finally:
            if _watch_card_tasks.get(identifier) is asyncio.current_task():
                del _watch_card_tasks[identifier]
                _watch_card_dirty.pop(identifier, None)

    task = asyncio.create_task(run())
    _watch_card_tasks[identifier] = task
    _watch_card_tail[:] = [task]


def _clock(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


async def _record_watch_experience(identifier: str, data: dict) -> None:
    """Keep a video that was actually played as a shared-experience card (``watch:<job>``).

    The card says which video, how far it was played and whether it reached
    its end: what the local viewing history holds, nothing from inside the
    video. Opening or selecting a video without playing it writes nothing.
    The viewing history has no delete, and neither has this card. Never
    raises: the viewing record itself is already saved.
    """
    try:
        from config.prompts.prompts_memory import (
            EXPERIENCE_WATCH_COMPLETED,
            EXPERIENCE_WATCH_PROGRESS,
            EXPERIENCE_WATCH_PROGRESS_NO_DURATION,
            EXPERIENCE_WATCH_SUMMARY,
            get_experience_wording,
        )
        from main_logic.watch_together.preparation import session_language
        from main_routers.game_router.char_info import _extract_request_render_language_full
        from main_routers.shared_state import get_session_manager
        from utils.shared_experience_client import upsert_shared_experience

        def read():
            library = application_library()
            brief = library.watch_brief(identifier)
            if brief is None or not brief["played"]:
                return None
            brief["title"] = library.title(brief["job"], brief["version"]) or brief["job"]
            brief["duration"] = library.duration(brief["job"], brief["version"])
            return brief

        brief = await asyncio.to_thread(read)
        if brief is None:
            return
        manager = get_session_manager().get(brief["character"])
        language = session_language(manager, _extract_request_render_language_full(data))
        progress = ""
        if not brief["completed"] and brief["progress"] is not None:
            if brief["duration"]:
                progress = get_experience_wording(EXPERIENCE_WATCH_PROGRESS, language).format(
                    position=_clock(brief["progress"]), duration=_clock(brief["duration"]))
            else:
                progress = get_experience_wording(EXPERIENCE_WATCH_PROGRESS_NO_DURATION, language).format(
                    position=_clock(brief["progress"]))
        await upsert_shared_experience(
            brief["character"],
            key=f"watch:{brief['job']}",
            kind="video",
            source="watch_together",
            title=brief["title"],
            status="completed" if brief["completed"] else "ongoing",
            progress=progress,
            summary=get_experience_wording(EXPERIENCE_WATCH_SUMMARY, language),
            outcome=get_experience_wording(EXPERIENCE_WATCH_COMPLETED, language) if brief["completed"] else "",
            event_start_at=brief["first_played"],
            event_end_at=brief["last_played"],
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Watch shared experience failed: {type(exc).__name__}")


def _count_watch_event(state: dict, identifier: str, kind: str) -> None:
    """Count each viewing session's first actual playback and first completion.

    Opening the scene, preparing or selecting a video is not watching: only the
    media host's ``play`` event (emitted once playback is really allowed) counts.
    Resuming, replaying or seeking within the same viewing session is not counted again.
    """
    key = _COUNTED_KEYS.get(kind)
    if key is None or state.get(key) == identifier:
        return
    # Completions stay a subset of counted plays, so completion rates never exceed 100%.
    if kind == "ended" and state.get(_COUNTED_KEYS["play"]) != identifier:
        return
    state[key] = identifier
    automatic = bool(state.get("watch_together_automatic"))
    if kind == "ended":
        count("watch_together_video_completed", automatic=automatic)
        return
    count("watch_together_video_played", automatic=automatic)
    # The scene never reports gameStarted, so the shared per-game play count starts at
    # the route's first actual playback; automatic mode keeps one route across videos.
    if not state.get(_ROUTE_PLAYED_KEY):
        state[_ROUTE_PLAYED_KEY] = True
        count("mini_game_played", game_type="watch-together")


@router.post("/prepare")
async def prepare_video(request: Request):
    origin = request.headers.get("origin")
    if origin and urlparse(origin).netloc != request.url.netloc:
        raise HTTPException(403, "Origin mismatch")
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid JSON")
    if not isinstance(data, dict):
        raise HTTPException(400, "Expected an object")
    from main_routers.shared_state import get_session_manager, get_config_manager
    from main_logic.watch_together.preparation import prepare
    characters = await asyncio.to_thread(get_config_manager().load_characters)
    name = str(data.get("lanlan_name") or characters.get("当前猫娘", ""))
    manager = get_session_manager().get(name)
    if not manager:
        raise HTTPException(409, "Character session unavailable")
    if "confirmation_job" in data:
        from main_logic.watch_together.preparation import confirm_preparation
        if not isinstance(data["confirmation_job"], str):
            raise HTTPException(400, "Invalid preparation job")
        try:
            return confirm_preparation(data["confirmation_job"], manager,
                                       data.get("accepted"), data.get("confirmed_duration"))
        except ValueError as exc:
            raise HTTPException(409, str(exc))
    url = data.get("url")
    if not isinstance(url, str) or not 5 <= len(url) <= 1000:
        raise HTTPException(400, "Invalid video URL")
    try:
        from main_logic.watch_together.discovery import inspect_video, enforce_policy
        try:
            info = await inspect_video(url)
        except ValueError:
            raise
        except Exception as exc:
            raise HTTPException(502, "Video metadata unavailable") from exc
        automatic = data.get("source") == "discovery"
        confirmed = data.get("confirmed_duration")
        if not enforce_policy(info, automatic=automatic, confirmed_duration=confirmed):
            return {"confirmation_required": True, "video": info}
        from main_routers.game_router.char_info import _extract_request_render_language_full
        return await prepare(info["url"], manager, name, automatic=automatic,
                             confirmed_duration=confirmed, render_language=_extract_request_render_language_full(data))
    except ValueError as exc:
        raise HTTPException(409, str(exc))


@router.get("/preparation/{job}")
async def preparation(job: str):
    from main_logic.watch_together.preparation import jobs
    if job not in jobs:
        raise HTTPException(404)
    return jobs[job]


@router.post("/discover")
async def discover_video(request: Request):
    origin = request.headers.get("origin")
    if origin and urlparse(origin).netloc != request.url.netloc:
        raise HTTPException(403, "Origin mismatch")
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid JSON")
    if not isinstance(data, dict) or not isinstance(data.get("topic", ""), str):
        raise HTTPException(400, "Invalid topic")
    topic = data.get("topic", "").strip()
    exclude = data.get("exclude", [])
    if not isinstance(exclude, list) or len(exclude) > 128 or any(not isinstance(item, str) or len(item) > 32 for item in exclude):
        raise HTTPException(400, "Invalid video exclusions")
    if len(topic) > 200:
        raise HTTPException(400, "Topic too long")
    from main_logic.watch_together.discovery import discover
    try:
        async with asyncio.timeout(180):
            return await discover(topic, exclude)
    except Exception:
        raise HTTPException(502, "Video search unavailable")
