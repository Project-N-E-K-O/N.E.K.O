"""The local search tool must preserve usable matches across rejected sources."""
import json

import pytest

from main_logic.research.session import Brief, ResearchSession
from nekopower.host.local_research import Document, local_research
from nekopower.runtime.loop import AssistantMessage, ToolCall
from tests.unit.nekopower.loop_event_helpers import FakeProvider, assistant_done


@pytest.mark.asyncio
@pytest.mark.parametrize("rejected_url", ["", "x" * 1025, "full"], ids=["empty", "too-long", "at-limit"])
async def test_search_skips_only_the_rejected_source(rejected_url):
    session = ResearchSession()
    first = Document("First", "https://example.invalid/first", "piano")
    last = Document("Last", "https://example.invalid/last", "piano credits")
    if rejected_url == "full":
        # The first match fills slot 32. The last one has already been registered.
        session.observe({"title": last.title, "url": last.url})
        for i in range(30):
            session.observe({"title": "Other", "url": f"https://example.invalid/{i}"})
        first_id, last_id = "32", "1"
    else:
        first_id, last_id = "1", "2"

    def step(content):
        return [assistant_done(AssistantMessage(content=content, model="fake"))]

    provider = FakeProvider([
        step([ToolCall(id="a", name="search", arguments={"query": "piano"})]),
        step([ToolCall(id="b", name="read", arguments={"id": last_id})]),
        step(json.dumps({"summary": "Credits", "source_ids": [first_id, last_id]})),
    ])
    execute = local_research(
        provider=provider, model="fake", system="offline",
        documents=(first, Document("Rejected", rejected_url, "piano"), last),
    )
    result = await session.run(Brief("Piano", "en"), execute)
    assert json.loads(provider.calls[1][2][-1].text) == [
        {"id": first_id, "title": first.title},
        {"id": last_id, "title": last.title},
    ]
    assert provider.calls[2][2][-1].text == last.body
    assert [source.url for source in result.sources] == [first.url, last.url]
