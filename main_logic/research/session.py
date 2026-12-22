"""Local, bounded research work. No model, transport, conversation or tool imports."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractContextManager, asynccontextmanager, nullcontext
from dataclasses import dataclass
from typing import TypeVar

T = TypeVar("T")
_ANGLE_LIMIT = 160


@dataclass(frozen=True, slots=True)
class Brief:
    interest: str
    lang: str
    keywords: tuple[str, ...] = ()
    floor_angle: str = ""


@dataclass(frozen=True, slots=True)
class Source:
    title: str
    url: str
    kind: str = "article"


@dataclass(frozen=True, slots=True)
class Finding:
    summary: str
    online_angle: str
    sources: tuple[Source, ...]
    media_intent: tuple[str, ...]

    def material(self, brief: Brief) -> dict:
        """Only observed references go back to the topic candidate."""
        return {
            "online_used": True,
            "online_query": brief.interest,
            # The ordinary topic prompt reads the angle, not the full report.
            "online_angle": self.online_angle if self.online_angle.strip() else self.summary.strip()[:_ANGLE_LIMIT],
            "media_intent": list(self.media_intent),
            "material_hint": {
                "summary": self.summary,
                "links": [
                    {"type": ref.kind, "title": ref.title, "url": ref.url}
                    for ref in self.sources
                ],
                "meme_keyword": brief.interest if "meme" in self.media_intent else "",
                "music_keyword": brief.interest if "music" in self.media_intent else "",
            },
        }


def fit_material(material: dict, max_bytes: int) -> None:
    """Fit the final topic projection without editing the stored report or cutting URLs."""
    hint = material["material_hint"]
    links = hint["links"]

    def fits() -> bool:
        # Count the same UTF-8 bytes as SessionKernel, including JSON escapes.
        return len(json.dumps(material, ensure_ascii=False, separators=(",", ":")).encode()) <= max_bytes

    if fits():
        return
    # Prefer all citations with shorter labels. Drop trailing sources only in
    # whole pairs, and restore as much of their original titles as possible.
    for count in range(len(links), 0, -1):
        kept = links[:count]
        for width in (160, 80, 40, 20, 10):
            hint["links"] = [dict(link, title=link["title"][:width]) for link in kept]
            if fits():
                return
    raise ValueError("research material cannot fit one citation")


@dataclass(frozen=True, slots=True)
class Budget:
    max_requests: int = 4
    per_call: float = 6.0
    total: float = 24.0

    def __post_init__(self):
        if type(self.max_requests) is not int or not (
            1 <= self.max_requests <= 4 and 0 < self.per_call <= 6 and 0 < self.total <= 24
        ):
            raise ValueError("invalid research budget")


class ResearchBusy(RuntimeError):
    """No shared inference slot. Do not start an alternate model call."""


class ResearchSession:
    """One invocation of a supplied executor. No second task or planning loop."""

    def __init__(
        self, budget: Budget = Budget(), *,
        attempt: Callable[[], AbstractContextManager[bool]] | None = None,
        current: Callable[[], bool] | None = None,
    ) -> None:
        self.budget = budget
        self._attempt = attempt
        self._current = current
        self._busy = False
        self._requests = 0
        self._sources: dict[str, Source] = {}
        self._report: Finding | None = None
        self._deadline: float | None = None

    @property
    def remaining(self) -> int:
        return self.budget.max_requests - self._requests

    def active(self) -> bool:
        return (self._deadline is not None and asyncio.get_running_loop().time() < self._deadline
                and (self._current is None or self._current()))

    @asynccontextmanager
    async def turn(self):
        """Charge before starting a cold operation, including failed attempts."""
        now = asyncio.get_running_loop().time()
        if self.remaining <= 0 or self._deadline is None or not self.active():
            raise TimeoutError("research budget exhausted")
        if self._busy:
            raise ResearchBusy
        with self._attempt() if self._attempt else nullcontext(True) as admitted:
            if not admitted:
                self._busy = True
                raise ResearchBusy
            self._requests += 1
            async with asyncio.timeout_at(min(now + self.budget.per_call, self._deadline)):
                yield

    async def request(self, start: Callable[[], Awaitable[T]]) -> T:
        async with self.turn():
            return await start()

    def observe(self, row: Mapping) -> str:
        """Read-side adapter registers sources. A synthesis may cite only their IDs."""
        title, url = row.get("title"), row.get("url")
        if not (isinstance(title, str) and title.strip() and isinstance(url, str) and url.strip()):
            raise ValueError("research evidence requires title and URL")
        for key, source in self._sources.items():
            if source.url == url:
                return key
        if len(self._sources) >= 32 or len(url) > 1024:
            raise ValueError("source limit exceeded")
        key = str(len(self._sources) + 1)
        self._sources[key] = Source(title.strip()[:160], url, str(row.get("type") or "article")[:24])
        return key

    def report(
        self,
        summary: str,
        online_angle: str,
        source_ids: Sequence[str],
        media_intent: Sequence[str] = (),
    ) -> Finding | None:
        sources = tuple(self._sources[key] for key in dict.fromkeys(source_ids) if key in self._sources)
        if not summary.strip() or not sources:
            return None
        self._report = Finding(
            summary.strip()[:640],
            online_angle.strip()[:_ANGLE_LIMIT],
            sources[:4],
            tuple(dict.fromkeys(k for k in media_intent if k in {"video", "meme", "music", "news"})),
        )
        return self._report

    async def run(self, brief: Brief, execute: Executor) -> Finding | None:
        if self._deadline is not None:
            raise RuntimeError("research sessions are single use")
        loop = asyncio.get_running_loop()
        self._deadline = loop.time() + self.budget.total
        try:
            async with asyncio.timeout_at(self._deadline):
                result = await execute(brief, self)
                # An executor may convert a rejected model request into an
                # ordinary error result. Do not fall back to another call.
                if self._busy:
                    raise ResearchBusy
                if self._requests and result is self._report and loop.time() < self._deadline:
                    return result
                return None
        finally:
            self._deadline = 0.0


Executor = Callable[[Brief, ResearchSession], Awaitable[Finding | None]]
