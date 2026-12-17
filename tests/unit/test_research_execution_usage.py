"""Silent research uses the familiar loop's actual model receipts."""
import json

import pytest

from main_logic.research.session import Brief, ResearchSession
from nekopower.host.local_research import Document, local_research
from nekopower.runtime.loop import AssistantMessage, ToolCall
from nekopower.runtime.model import usage_from_metadata
from tests.unit.nekopower.loop_event_helpers import FakeProvider, assistant_done, assistant_error


DOCS = (
    Document("Autumn", "https://example.invalid/tracks", "A piano duet"),
    Document("Autumn credits", "https://example.invalid/credits", "Alice and Bob"),
)
BRIEF = Brief("Autumn", "en")


def _executor(provider, on_turn):
    return local_research(
        provider=provider, model="local", system="Research", documents=DOCS, on_turn=on_turn,
    )


@pytest.mark.asyncio
async def test_research_sources_and_receipts_are_separate(monkeypatch):
    # The loop measures elapsed provider time with one pair of reads per event.
    ticks = iter(range(0, 100_000_000, 3_000_000))
    monkeypatch.setattr("nekopower.runtime.loop.loop.monotonic_ns", lambda: next(ticks))

    def step(content, **metadata):
        return [assistant_done(AssistantMessage(
            content=content, model="local", usage=usage_from_metadata(metadata),
        ))]

    provider = FakeProvider([
        step([ToolCall(id="s", name="search", arguments={"query": "Autumn"})],
             prompt_tokens=100, completion_tokens=8, prompt_tokens_details={"cached_tokens": 70}),
        step([ToolCall(id="r1", name="read", arguments={"id": "1"})],
             input_tokens=20, output_tokens=5, cache_read_input_tokens=50, cache_creation_input_tokens=7),
        step([ToolCall(id="r2", name="read", arguments={"id": "2"})], output_tokens=10),
        step(json.dumps({"summary": "A piano duet by Alice and Bob", "source_ids": ["1", "2", "99"]}),
             prompt_tokens=0, completion_tokens=0),
    ])
    turns = []
    session = ResearchSession()
    result = await session.run(BRIEF, _executor(provider, turns.append))

    assert result.summary == "A piano duet by Alice and Bob"
    assert [source.url for source in result.sources] == [doc.url for doc in DOCS]
    assert "input_tokens" not in json.dumps(result.material(BRIEF))
    assert len(provider.calls) == len(turns) == 4
    assert session.remaining == 0
    assert [(t.status, t.model, t.elapsed_ms) for t in turns] == [
        ("toolUse", "local", 3), ("toolUse", "local", 3), ("toolUse", "local", 3), ("stop", "local", 3),
    ]
    assert [(t.input_tokens, t.output_tokens, t.cached_tokens, t.cache_write_tokens) for t in turns] == [
        (100, 8, 70, None), (77, 5, 50, 7), (None, None, None, None), (0, 0, None, None),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [
    {}, {"prompt_tokens": 12}, {"output_tokens": 2}, {"total_tokens": 42},
    {"prompt_tokens": False, "completion_tokens": 1},
])
async def test_unreported_usage_does_not_turn_into_a_zero_receipt(metadata):
    error = assistant_error("test")
    error.error.usage = usage_from_metadata(metadata)
    turns = []
    assert await ResearchSession().run(BRIEF, _executor(FakeProvider([[error]]), turns.append)) is None
    assert len(turns) == 1
    assert turns[0].status == "error"
    assert turns[0].input_tokens is None and turns[0].output_tokens is None


@pytest.mark.asyncio
async def test_a_broken_observer_does_not_replay_or_discard_research():
    provider = FakeProvider([
        [assistant_done(AssistantMessage(content=[ToolCall(id="s", name="search", arguments={"query": "Autumn"})]))],
        [assistant_done(AssistantMessage(content='{"summary": "A duet", "source_ids": ["1"]}'))],
    ])

    def fail(turn):
        raise RuntimeError("metrics unavailable")

    result = await ResearchSession().run(BRIEF, _executor(provider, fail))
    assert result.summary == "A duet"
    assert len(provider.calls) == 2
