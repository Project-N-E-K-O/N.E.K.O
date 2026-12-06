"""The picture library of a simulated user: which pictures exist and when each is used.

Two kinds of picture, both described in ``visuals/data/scenes_<persona>.json``:

- ``template`` -- drawn by code from facts of the life calendar
  (:mod:`tests.nekobox.visuals.templates`). Cheap and exact, so they are
  rendered whenever a run needs one that is not on disk yet.
- ``generated`` -- made once by an image model from a prompt
  (:mod:`tests.nekobox.visuals.generate`). Never made during a run; a scene
  whose picture is not in the library is simply not used.

A scene says what it is for:

- ``chat``: she may send it in the conversation, together with the message
  that tells one of the scene's ``facts`` for the first time.
- ``screen``: it is what her screen shows, on a given day between two clock
  times, or (``day`` 0) as the usual picture for a kind of session. That is
  what a proactive-chat screenshot captures, and its ``window_title`` and
  ``process_name`` are what the stack is told is in front.

Every picture has a manifest entry with what it actually shows
(``depicts``): for a template the statements the template itself produced,
for a generated picture what was asked for (``intended``) and, when the
generation step looked at the result, what a vision model saw in it
(``observed``).

Pictures live outside the repository (``<data dir>/visuals/<persona>/``); a
few samples of each kind are shipped next to this module and used when the
library has no file for a scene.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests.nekobox import paths
from tests.nekobox.atomic_io import atomic_write_json
from tests.nekobox.config import SLOT_KINDS
from tests.nekobox.simuser.persona import Persona, known_from_minute
from tests.nekobox.visuals import templates

SCENES_DIR: Path = Path(__file__).resolve().parent / "data"
SAMPLES_DIR: Path = Path(__file__).resolve().parent / "samples"
MANIFEST_NAME = "manifest.json"
SOURCES = ("template", "generated")
#: The kinds of moment the routine has (a day-0 screen is the usual picture of some of them).
SESSION_KINDS = SLOT_KINDS
#: Her day runs until 04:00; clock times before that belong to the night of the day before.
_ROLLOVER_MINUTES = 4 * 60


class VisualsError(ValueError):
    """The scene list or a library on disk is malformed."""


@dataclass(frozen=True)
class ScreenUse:
    """When a scene is on her screen, and what the window in front is called."""

    window_title: str
    process_name: str
    #: Clock times ``HH:MM`` of the scene's day; empty for a day-0 scene.
    start: str = ""
    end: str = ""
    #: For a day-0 scene: the kinds of session it is the usual picture for.
    kinds: tuple[str, ...] = ()
    #: A game is in front: the stack is told the graphics card is busy.
    gaming: bool = False


@dataclass(frozen=True)
class Scene:
    id: str
    source: str  # "template" | "generated"
    day: int  # 0: not tied to a day
    caption: str  # one line in her own words, shown to the simulated user
    facts: tuple[str, ...] = ()
    chat: bool = False
    screen: ScreenUse | None = None
    template: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    prompt: str = ""
    intended: tuple[str, ...] = ()
    #: Size class asked of the image model: "square", "landscape" or "portrait".
    shape: str = "landscape"


def _minute_of_her_day(clock: str) -> int:
    minute = known_from_minute(clock)
    return minute + 24 * 60 if minute < _ROLLOVER_MINUTES else minute


def parse_scenes(raw: dict[str, Any], persona: Persona) -> list[Scene]:
    """Check a scene list against the persona it belongs to."""
    if raw.get("persona") != persona.id:
        raise VisualsError(f"scene list is for persona {raw.get('persona')!r}, not {persona.id!r}")
    scenes: list[Scene] = []
    seen: set[str] = set()
    for item in raw.get("scenes") or []:
        scene_id = str(item.get("id") or "")
        if not scene_id or scene_id in seen:
            raise VisualsError(f"missing or repeated scene id {scene_id!r}")
        if not all(ch.isascii() and (ch.isalnum() or ch in "-_") for ch in scene_id):
            raise VisualsError(f"scene id {scene_id!r} must be ASCII letters, digits, '-' and '_': it becomes a file name")
        seen.add(scene_id)
        source = str(item.get("source") or "")
        if source not in SOURCES:
            raise VisualsError(f"scene {scene_id!r}: source must be one of {SOURCES}")
        day = int(item.get("day") or 0)
        if not 0 <= day <= persona.length_in_days:
            raise VisualsError(f"scene {scene_id!r}: day {day} is outside the calendar")
        facts = tuple(str(fact) for fact in item.get("facts") or [])
        for fact_id in facts:
            fact = persona.facts_by_id.get(fact_id)
            if fact is None:
                raise VisualsError(f"scene {scene_id!r}: unknown fact {fact_id!r}")
            if fact.day and day and fact.day != day:
                raise VisualsError(f"scene {scene_id!r} is of day {day} but its fact {fact_id!r} is of day {fact.day}")
        chat = bool(item.get("chat"))
        if chat and not facts:
            raise VisualsError(f"scene {scene_id!r}: a picture she sends must belong to at least one fact")
        screen = None
        screen_raw = item.get("screen")
        if screen_raw is not None:
            kinds = tuple(str(kind) for kind in screen_raw.get("kinds") or [])
            start, end = str(screen_raw.get("from") or ""), str(screen_raw.get("to") or "")
            if day:
                try:
                    if _minute_of_her_day(start) >= _minute_of_her_day(end):
                        raise VisualsError(f"scene {scene_id!r}: screen window {start!r}-{end!r} is empty")
                except ValueError as exc:
                    raise VisualsError(f"scene {scene_id!r}: {exc}") from exc
            elif not kinds or any(kind not in SESSION_KINDS for kind in kinds):
                raise VisualsError(f"scene {scene_id!r}: a day-0 screen needs 'kinds' out of {SESSION_KINDS}")
            if not screen_raw.get("window_title") or not screen_raw.get("process_name"):
                raise VisualsError(f"scene {scene_id!r}: a screen needs window_title and process_name")
            screen = ScreenUse(
                window_title=str(screen_raw["window_title"]),
                process_name=str(screen_raw["process_name"]),
                start=start,
                end=end,
                kinds=kinds,
                gaming=bool(screen_raw.get("gaming")),
            )
        if not chat and screen is None:
            raise VisualsError(f"scene {scene_id!r} is used neither in chat nor on the screen")
        scene = Scene(
            id=scene_id,
            source=source,
            day=day,
            caption=str(item.get("caption") or ""),
            facts=facts,
            chat=chat,
            screen=screen,
            template=str(item.get("template") or ""),
            params=dict(item.get("params") or {}),
            prompt=str(item.get("prompt") or ""),
            intended=tuple(str(line) for line in item.get("intended") or []),
            shape=str(item.get("shape") or "landscape"),
        )
        if not scene.caption:
            raise VisualsError(f"scene {scene_id!r} has no caption")
        if source == "template":
            try:
                templates.render(scene.template, scene.params)
            except templates.TemplateError as exc:
                raise VisualsError(f"scene {scene_id!r}: {exc}") from exc
        elif not scene.prompt or not scene.intended:
            raise VisualsError(f"scene {scene_id!r}: a generated picture needs a prompt and what it is meant to show")
        if scene.shape not in ("square", "landscape", "portrait"):
            raise VisualsError(f"scene {scene_id!r}: unknown shape {scene.shape!r}")
        scenes.append(scene)
    return scenes


def load_scenes(persona: Persona, *, scenes_dir: Path | None = None) -> list[Scene]:
    path = (scenes_dir or SCENES_DIR) / f"scenes_{persona.id}.json"
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_bytes().decode("utf-8"))
    except ValueError as exc:
        raise VisualsError(f"{path} is not valid JSON: {exc}") from exc
    return parse_scenes(raw, persona)


def default_library_dir(persona_id: str) -> Path:
    return paths.data_dir() / "visuals" / persona_id


@dataclass(frozen=True)
class Picture:
    """A scene whose file is on disk."""

    scene: Scene
    path: Path
    depicts: tuple[str, ...]
    #: Where ``depicts`` comes from: "template", "observed" or "intended".
    depicts_source: str
    sha256: str
    size_bytes: int

    def read(self) -> bytes:
        return self.path.read_bytes()

    def to_record(self) -> dict[str, Any]:
        """What goes into the run record about this picture."""
        return {
            "image_id": self.scene.id,
            "image_source": self.scene.source,
            "image_depicts": list(self.depicts),
            "image_depicts_source": self.depicts_source,
            "image_sha256": self.sha256,
            "image_bytes": self.size_bytes,
        }


def _read_manifest(directory: Path) -> dict[str, Any]:
    path = directory / MANIFEST_NAME
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except ValueError as exc:
        raise VisualsError(f"{path} is not valid JSON: {exc}") from exc
    entries = data.get("pictures") if isinstance(data, dict) else None
    return entries if isinstance(entries, dict) else {}


def write_manifest(directory: Path, entries: dict[str, Any]) -> None:
    atomic_write_json(directory / MANIFEST_NAME, {"pictures": dict(sorted(entries.items()))})


class Library:
    """The pictures of one persona: the library directory first, the shipped samples second."""

    def __init__(self, persona: Persona, *, directory: Path | None = None, samples_dir: Path | None = None,
                 scenes: list[Scene] | None = None) -> None:
        self.persona = persona
        self.directory = directory or default_library_dir(persona.id)
        self.samples_dir = samples_dir or SAMPLES_DIR
        self.scenes = scenes if scenes is not None else load_scenes(persona)
        self.by_id = {scene.id: scene for scene in self.scenes}
        self._pictures: dict[str, Picture | None] = {}

    # ------------------------------------------------------------------ building

    def render_templates(self) -> list[str]:
        """Draw every template scene whose file is missing or out of date. Returns the ids drawn."""
        manifest = _read_manifest(self.directory)
        drawn: list[str] = []
        for scene in self.scenes:
            if scene.source != "template":
                continue
            data, depicts = templates.render_jpeg(scene.template, scene.params)
            digest = hashlib.sha256(data).hexdigest()
            target = self.directory / f"{scene.id}.jpg"
            entry = manifest.get(scene.id)
            if target.exists() and isinstance(entry, dict) and entry.get("sha256") == digest:
                continue
            self.directory.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            manifest[scene.id] = {
                "file": target.name,
                "source": "template",
                "template": scene.template,
                "params": scene.params,
                "depicts": depicts,
                "depicts_source": "template",
                "sha256": digest,
                "bytes": len(data),
                "width": templates.WIDTH,
                "height": templates.HEIGHT,
            }
            drawn.append(scene.id)
        if drawn:
            write_manifest(self.directory, manifest)
            self._pictures.clear()
        return drawn

    # ------------------------------------------------------------------- lookup

    def forget_lookups(self) -> None:
        """Look every picture up anew from now on. For whoever has just written files into the library."""
        self._pictures.clear()

    def picture(self, scene_id: str) -> Picture | None:
        """The picture of a scene, or None when no file for it exists anywhere."""
        if scene_id in self._pictures:
            return self._pictures[scene_id]
        scene = self.by_id.get(scene_id)
        found: Picture | None = None
        if scene is not None:
            for directory in (self.directory, self.samples_dir):
                entry = _read_manifest(directory).get(scene_id)
                if not isinstance(entry, dict):
                    continue
                path = directory / str(entry.get("file") or f"{scene_id}.jpg")
                if not path.is_file():
                    continue
                observed = [str(line) for line in entry.get("observed") or []]
                depicts = [str(line) for line in entry.get("depicts") or []]
                if scene.source == "generated":
                    depicts, source = (observed, "observed") if observed else (list(scene.intended), "intended")
                else:
                    source = "template"
                found = Picture(
                    scene=scene,
                    path=path,
                    depicts=tuple(depicts),
                    depicts_source=source,
                    sha256=str(entry.get("sha256") or ""),
                    size_bytes=int(entry.get("bytes") or path.stat().st_size),
                )
                break
        self._pictures[scene_id] = found
        return found

    def chat_scenes_for(self, fact_ids: set[str] | list[str] | tuple[str, ...]) -> list[Scene]:
        """Scenes she can send that belong to one of ``fact_ids``, in the order of the scene list."""
        wanted = set(fact_ids)
        return [scene for scene in self.scenes if scene.chat and wanted.intersection(scene.facts)]

    def screen_scene(self, *, sim_day: int, moment: dt.datetime, session_kind: str) -> Scene | None:
        """What her screen shows at ``moment`` of simulated day ``sim_day``.

        A scene of that day whose clock window holds the moment wins; else the
        usual picture for this kind of session. Scenes without a file do not count.
        """
        minute = _minute_of_her_day(f"{moment.hour:02d}:{moment.minute:02d}")
        usual: Scene | None = None
        for scene in self.scenes:
            screen = scene.screen
            if screen is None or self.picture(scene.id) is None:
                continue
            if scene.day == sim_day and scene.day:
                if _minute_of_her_day(screen.start) <= minute < _minute_of_her_day(screen.end):
                    return scene
            elif not scene.day and usual is None and session_kind in screen.kinds:
                usual = scene
        return usual

    def summary(self) -> dict[str, Any]:
        present = [scene for scene in self.scenes if self.picture(scene.id) is not None]
        return {
            "directory": str(self.directory),
            "scenes": len(self.scenes),
            "pictures_on_disk": len(present),
            "missing": sorted(scene.id for scene in self.scenes if self.picture(scene.id) is None),
            "by_source": {source: sum(1 for scene in present if scene.source == source) for source in SOURCES},
            "chat": sum(1 for scene in present if scene.chat),
            "screen": sum(1 for scene in present if scene.screen is not None),
        }


__all__ = [
    "Library",
    "MANIFEST_NAME",
    "Picture",
    "SAMPLES_DIR",
    "SCENES_DIR",
    "Scene",
    "ScreenUse",
    "VisualsError",
    "default_library_dir",
    "load_scenes",
    "parse_scenes",
    "write_manifest",
]
