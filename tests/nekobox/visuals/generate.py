"""Make the library's ``generated`` pictures with an image model. Never part of a run.

Run by hand, once, and only with ``--yes``::

    uv run python -m tests.nekobox visuals plan                # what exists, what is missing, what it would cost
    uv run python -m tests.nekobox visuals generate --yes      # make what is missing

What it does for every ``generated`` scene of the persona that has no picture
in the library yet:

1. asks the image model for one picture from the scene's prompt,
2. keeps the model's file under ``originals/`` and writes the prepared JPEG
   the runs use (small enough for the page to send),
3. asks a vision model what the picture actually shows and stores the answer
   as ``observed`` (the prompt only says what was asked for),
4. adds the manifest entry: prompt, model, size, quality, token usage, cost.

It can be stopped and started again: a scene whose picture is already there
is skipped, and the manifest is written after every picture.

Cost. The image models are billed by token. Before anything is sent the
script adds up an estimate from :data:`OUTPUT_TOKENS` and refuses to start if
that is above ``--budget``; while it runs it adds up the real usage and stops
before the budget is passed. The figures below are the provider's published
ones on 2026-12-04; check them again before trusting an estimate.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx2 as httpx

from tests.nekobox import keys
from tests.nekobox.atomic_io import atomic_write_json
from tests.nekobox.frontend.headless import MAX_ATTACHED_JPEG_BYTES
from tests.nekobox.simuser.persona import Persona
from tests.nekobox.visuals.library import Library, Scene, _read_manifest, write_manifest

DEFAULT_MODEL = "gpt-image-2.6-sunburst"
DEFAULT_QUALITY = "medium"
DEFAULT_BUDGET_USD = 10.0
SIZES = {"square": "1024x1024", "landscape": "1536x1024", "portrait": "1024x1536"}
#: US dollars per million tokens (https://developers.openai.com/api/docs/pricing, 2026-12-04).
IMAGE_OUTPUT_USD_PER_MTOK = 30.0
TEXT_INPUT_USD_PER_MTOK = 5.0
#: Image output tokens of one picture by model family, quality and size, from
#: the calculator in the provider's image-generation guide (2026-12-04).
OUTPUT_TOKENS: dict[str, dict[str, dict[str, int]]] = {
    "gpt-image-2.6": {
        "low": {"1024x1024": 824, "1536x1024": 664, "1024x1536": 664},
        "medium": {"1024x1024": 1449, "1536x1024": 1132, "1024x1536": 1132},
        "high": {"1024x1024": 1756, "1536x1024": 1372, "1024x1536": 1372},
    },
    "gpt-image-2.5": {
        "low": {"1024x1024": 196, "1536x1024": 158, "1024x1536": 158},
        "medium": {"1024x1024": 439, "1536x1024": 343, "1024x1536": 343},
        "high": {"1024x1024": 1756, "1536x1024": 1372, "1024x1536": 1372},
    },
}
#: The vision model that says what a finished picture shows, US dollars per
#: million tokens: input, input written to the cache, input read from it, output.
DESCRIBE_USD_PER_MTOK = {"input": 2.0, "cache_write": 2.5, "cached": 0.10, "output": 10.0}
#: What asking the vision model about one finished picture is expected to cost:
#: the picture as input and a few lines of output. Set aside per picture before
#: anything is requested, so that describing cannot take a pass over its budget.
DESCRIBE_ESTIMATE_USD = 0.01
#: A screenshot is at most this large; the page scales its captures to fit.
SCREEN_BOX = (1280, 720)
CHAT_LONG_EDGE = 1536
REQUEST_TIMEOUT_SECONDS = 300.0


class GenerateError(RuntimeError):
    """Generation cannot start or had to stop."""


class DescribeError(GenerateError):
    """The vision model answered, and its answer is not a description that can be kept."""

    def __init__(self, message: str, *, usage: dict[str, Any]) -> None:
        super().__init__(message)
        self.usage = usage


def _family(model: str) -> str:
    for family in OUTPUT_TOKENS:
        if model.startswith(family):
            return family
    raise GenerateError(f"no published token figures for model {model!r}; known families: {sorted(OUTPUT_TOKENS)}")


def estimate_usd(scene: Scene, *, model: str, quality: str) -> float:
    """What one picture is expected to cost, from the published figures."""
    by_quality = OUTPUT_TOKENS[_family(model)]
    if quality not in by_quality:
        raise GenerateError(f"no published token figures for quality {quality!r}; known: {sorted(by_quality)}")
    output_tokens = by_quality[quality][SIZES[scene.shape]]
    # About one token per four characters of an English prompt.
    prompt_tokens = len(scene.prompt) / 4
    return output_tokens * IMAGE_OUTPUT_USD_PER_MTOK / 1e6 + prompt_tokens * TEXT_INPUT_USD_PER_MTOK / 1e6


def usage_usd(usage: dict[str, Any]) -> float:
    """What a finished request cost, from its ``usage``."""
    details = usage.get("input_tokens_details") if isinstance(usage.get("input_tokens_details"), dict) else {}
    text_in = int(details.get("text_tokens") or usage.get("input_tokens") or 0)
    return (
        int(usage.get("output_tokens") or 0) * IMAGE_OUTPUT_USD_PER_MTOK / 1e6
        + text_in * TEXT_INPUT_USD_PER_MTOK / 1e6
    )


def chat_usage_usd(usage: dict[str, Any]) -> float:
    """What a chat call of the describing model cost, from its ``usage``."""
    details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}
    prompt = int(usage.get("prompt_tokens") or 0)
    cached = int(details.get("cached_tokens") or 0)
    written = int(details.get("cache_write_tokens") or 0)
    plain = max(0, prompt - cached - written)
    price = DESCRIBE_USD_PER_MTOK
    return (
        plain * price["input"] + written * price["cache_write"] + cached * price["cached"]
        + int(usage.get("completion_tokens") or 0) * price["output"]
    ) / 1e6


@dataclass
class Plan:
    todo: list[Scene]
    present: list[str]
    estimate_usd: float
    model: str
    quality: str
    #: Of ``todo``: the picture is on disk from an earlier pass that paid for it
    #: and broke off before it was described; only the describing is left.
    paid_for: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "quality": self.quality,
            "to_generate": [scene.id for scene in self.todo if scene.id not in self.paid_for],
            "to_finish_from_a_picture_already_paid_for": self.paid_for,
            "already_in_library": self.present,
            "estimate_usd": round(self.estimate_usd, 4),
        }


def _kept_original(directory: Path, scene: Scene, *, model: str, quality: str) -> tuple[bytes, dict[str, Any]] | None:
    """A picture of this scene that was paid for and never reached the manifest, with the note written beside it.

    Only one made with the same model, quality, size and prompt counts: a
    scene whose prompt was changed since wants a new picture.
    """
    originals = directory / "originals"
    try:
        note = json.loads((originals / f"{scene.id}.json").read_bytes().decode("utf-8"))
        data = (originals / f"{scene.id}.jpg").read_bytes()
    except (OSError, ValueError):
        return None
    wanted = {"model": model, "quality": quality, "size": SIZES[scene.shape], "prompt": scene.prompt}
    if not data or not isinstance(note, dict) or any(note.get(key) != value for key, value in wanted.items()):
        return None
    return data, note


def plan(library: Library, *, model: str = DEFAULT_MODEL, quality: str = DEFAULT_QUALITY,
         only: list[str] | None = None, force: bool = False, describe_pictures: bool = True) -> Plan:
    """Which pictures a generation pass would make, and what it is expected to cost. No network."""
    manifest = _read_manifest(library.directory)
    todo: list[Scene] = []
    present: list[str] = []
    wanted = set(only or [])
    unknown = sorted(wanted - {scene.id for scene in library.scenes if scene.source == "generated"})
    if unknown:
        raise GenerateError(f"not generated scenes of this persona: {unknown}")
    for scene in library.scenes:
        if scene.source != "generated" or (wanted and scene.id not in wanted):
            continue
        entry = manifest.get(scene.id)
        on_disk = isinstance(entry, dict) and (library.directory / str(entry.get("file") or "")).is_file()
        if on_disk and not force:
            present.append(scene.id)
        else:
            todo.append(scene)
    paid_for = [] if force else [
        scene.id for scene in todo if _kept_original(library.directory, scene, model=model, quality=quality) is not None
    ]
    return Plan(
        todo=todo, present=present, model=model, quality=quality, paid_for=paid_for,
        estimate_usd=sum(
            (0.0 if scene.id in paid_for else estimate_usd(scene, model=model, quality=quality))
            + (DESCRIBE_ESTIMATE_USD if describe_pictures else 0.0)
            for scene in todo
        ),
    )


def prepare_jpeg(original: bytes, *, for_screen: bool) -> tuple[bytes, int, int]:
    """The picture as the runs use it: a JPEG no larger than the page would send."""
    from PIL import Image

    with Image.open(io.BytesIO(original)) as source:
        image = source.convert("RGB")
    if for_screen:
        image.thumbnail(SCREEN_BOX)
    else:
        image.thumbnail((CHAT_LONG_EDGE, CHAT_LONG_EDGE))
    for quality in (88, 82, 76, 70, 62, 52):
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=quality)
        data = buffer.getvalue()
        if len(data) <= MAX_ATTACHED_JPEG_BYTES:
            return data, image.width, image.height
    raise GenerateError("picture does not fit the page's size limit even at low quality")


def _describe_prompt(scene: Scene) -> str:
    return (
        "下面这张图要用来核对别的模型有没有看对图。请只根据图里实际能看到的内容，列出 3 到 6 条客观陈述，"
        "每条一句话：有什么东西、什么颜色、在哪里、数量是多少、有没有能读出来的文字（有就原样写出）。"
        "看不清或不确定的不要写，不要推测图外的事，不要评价。"
        '只输出一个 JSON 对象：{"observed": ["……", "……"]}'
    )


async def describe(client: httpx.AsyncClient, model: Any, jpeg: bytes, scene: Scene) -> tuple[list[str], dict[str, Any]]:
    """What a vision model sees in the picture. Returns the statements and the call's usage."""
    data_url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
    body = {
        "model": model.model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _describe_prompt(scene)},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        "response_format": {"type": "json_object"},
        "max_completion_tokens": 2048,
    }
    response = await client.post(
        model.base_url.rstrip("/") + "/chat/completions", json=body,
        headers={"Authorization": f"Bearer {model.api_key}"},
    )
    if response.status_code != 200:
        raise GenerateError(f"describing {scene.id} failed: HTTP {response.status_code} {keys.scrub(response.text[:300])}")
    payload = response.json()
    usage = payload.get("usage") or {}
    text = payload["choices"][0]["message"].get("content") or ""
    try:
        observed = json.loads(text).get("observed")
    except (ValueError, AttributeError):
        observed = None
    # A list of sentences, and at least one. Anything else is not kept as what
    # the picture shows: a single string would become a list of its characters,
    # and an empty answer would file the picture as described with nothing.
    if not isinstance(observed, list) or not all(isinstance(line, str) for line in observed):
        raise DescribeError(f"describing {scene.id} gave no list of statements", usage=usage)
    lines = [line.strip() for line in observed if line.strip()]
    if not lines:
        raise DescribeError(f"describing {scene.id} gave an empty list of statements", usage=usage)
    return lines, usage


async def generate(
    library: Library,
    *,
    model: str = DEFAULT_MODEL,
    quality: str = DEFAULT_QUALITY,
    budget_usd: float = DEFAULT_BUDGET_USD,
    only: list[str] | None = None,
    force: bool = False,
    describe_pictures: bool = True,
    key_section: str = "openai",
    log: Callable[[str], None] = print,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Make the missing generated pictures. Returns what was made and what it cost."""
    # A budget that is not a number of dollars is refused here: compared with
    # anything, "not a number" is never exceeded, and nothing would stop the spending.
    if not math.isfinite(budget_usd) or budget_usd < 0:
        raise GenerateError(f"the budget must be a number of dollars, zero or more; got {budget_usd!r}")
    todo = plan(library, model=model, quality=quality, only=only, force=force, describe_pictures=describe_pictures)
    if todo.estimate_usd > budget_usd:
        raise GenerateError(
            f"estimated cost ${todo.estimate_usd:.2f} for {len(todo.todo)} pictures is above the budget ${budget_usd:.2f}"
        )
    vision = keys.resolve_model_config(
        provider="openai", model="", key_source={"file_section": key_section}, max_tokens=2048,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    directory = library.directory
    originals = directory / "originals"
    originals.mkdir(parents=True, exist_ok=True)
    manifest = _read_manifest(directory)
    spent = 0.0  # what this pass itself pays; a picture kept from an earlier pass was paid for then
    made: list[str] = []
    reused: list[str] = []
    stopped = ""
    async with httpx.AsyncClient(timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS), transport=transport) as client:
        for scene in todo.todo:
            kept = None if force else _kept_original(directory, scene, model=model, quality=quality)
            describing = DESCRIBE_ESTIMATE_USD if describe_pictures else 0.0
            expected = (0.0 if kept is not None else estimate_usd(scene, model=model, quality=quality)) + describing
            if spent + expected > budget_usd:
                stopped = f"budget: ${spent:.2f} spent, the next picture would pass ${budget_usd:.2f}"
                break
            size = SIZES[scene.shape]
            if kept is not None:
                # An earlier pass paid for this picture and broke off before it was
                # described. It is not asked for, or paid for, a second time.
                original, note = kept
                usage = note.get("usage") if isinstance(note.get("usage"), dict) else {}
                image_cost = float(note.get("cost_usd") or 0.0)
                reused.append(scene.id)
                log(f"[visuals] {scene.id}: the picture is here from an earlier pass, only describing it")
            else:
                log(f"[visuals] generating {scene.id} ({model}, {quality}, {size})")
                response = await client.post(
                    vision.base_url.rstrip("/") + "/images/generations",
                    json={"model": model, "prompt": scene.prompt, "size": size, "quality": quality, "n": 1,
                          "output_format": "jpeg", "output_compression": 92},
                    headers={"Authorization": f"Bearer {vision.api_key}"},
                )
                if response.status_code != 200:
                    stopped = f"{scene.id}: HTTP {response.status_code} {keys.scrub(response.text[:300])}"
                    break
                payload = response.json()
                original = base64.b64decode(payload["data"][0]["b64_json"])
                usage = payload.get("usage") or {}
                image_cost = usage_usd(usage) if usage else estimate_usd(scene, model=model, quality=quality)
                spent += image_cost
                # On disk with what it cost before anything else can fail: whatever
                # happens next, this picture does not have to be bought again.
                (originals / f"{scene.id}.jpg").write_bytes(original)
                atomic_write_json(
                    originals / f"{scene.id}.json",
                    {"model": model, "quality": quality, "size": size, "prompt": scene.prompt, "usage": usage,
                     "cost_usd": round(image_cost, 5)},
                )
            prepared, width, height = prepare_jpeg(original, for_screen=scene.screen is not None and not scene.chat)
            observed: list[str] = []
            describe_usage: dict[str, Any] = {}
            describe_cost = 0.0
            if describe_pictures:
                if spent + DESCRIBE_ESTIMATE_USD > budget_usd:
                    stopped = (
                        f"budget: ${spent:.2f} spent, describing {scene.id} would pass ${budget_usd:.2f}; "
                        "its picture is kept and only needs describing"
                    )
                    break
                try:
                    observed, describe_usage = await describe(client, vision, prepared, scene)
                except (GenerateError, httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                    # An answer that could not be used was still paid for.
                    spent += chat_usage_usd(getattr(exc, "usage", None) or {})
                    stopped = f"{keys.scrub(str(exc))[:300]}; the picture of {scene.id} is kept and only needs describing"
                    break
                describe_cost = chat_usage_usd(describe_usage)
                spent += describe_cost
            target = directory / f"{scene.id}.jpg"
            target.write_bytes(prepared)
            manifest[scene.id] = {
                "file": target.name,
                "source": "generated",
                "model": model,
                "quality": quality,
                "size": size,
                "prompt": scene.prompt,
                "intended": list(scene.intended),
                "observed": observed,
                "observed_by": vision.model if describe_pictures else "",
                "sha256": hashlib.sha256(prepared).hexdigest(),
                "bytes": len(prepared),
                "width": width,
                "height": height,
                "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
                "usage": usage,
                "describe_usage": describe_usage,
                "cost_usd": round(image_cost + describe_cost, 5),
            }
            write_manifest(directory, manifest)
            # The library given may have looked this picture up while it was missing.
            library.forget_lookups()
            made.append(scene.id)
    return {
        "made": made,
        "skipped_present": todo.present,
        "finished_from_a_picture_already_paid_for": [scene_id for scene_id in reused if scene_id in made],
        "not_made": [scene.id for scene in todo.todo if scene.id not in made],
        "stopped": stopped,
        "estimate_usd": round(todo.estimate_usd, 4),
        "spent_usd": round(spent, 4),
        "model": model,
        "quality": quality,
        "library": str(directory),
    }


def library_cost(directory: Path) -> dict[str, Any]:
    """What the generated pictures in a library cost, from its manifest."""
    entries = [entry for entry in _read_manifest(directory).values() if isinstance(entry, dict)]
    generated = [entry for entry in entries if entry.get("source") == "generated"]
    return {
        "generated_pictures": len(generated),
        "cost_usd": round(sum(float(entry.get("cost_usd") or 0.0) for entry in generated), 4),
    }


def library_for(persona: Persona, directory: Path | None = None) -> Library:
    return Library(persona, directory=directory)


__all__ = [
    "DEFAULT_BUDGET_USD",
    "DEFAULT_MODEL",
    "DEFAULT_QUALITY",
    "GenerateError",
    "OUTPUT_TOKENS",
    "Plan",
    "chat_usage_usd",
    "describe",
    "estimate_usd",
    "generate",
    "library_cost",
    "plan",
    "prepare_jpeg",
    "usage_usd",
]
