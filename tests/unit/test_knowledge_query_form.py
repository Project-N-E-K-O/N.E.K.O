"""Which form each knowledge text is embedded in.

Cards keep the raw form published packs ship with. What cards are searched
with - the user's message, a tool query, and the small-talk probes the
passive bars are measured with - takes the query form. The probes must share
the message's form, or the bars would be measured in another space.
"""

from __future__ import annotations

import asyncio

import pytest

from config.turn_context_settings import TURN_CONTEXT_CALIBRATION_PROBES as PROBES
from tests.knowledge_fixtures import FakeEmbedder, _import, _pack, _started, fast_indexer  # noqa: F401

pytestmark = pytest.mark.unit


class FormEmbedder(FakeEmbedder):
    """Records the entry each text came through; the generic ones refuse."""

    def __init__(self):
        super().__init__()
        self.cards: list[str] = []
        self.queries: list[str] = []

    async def embed(self, text):
        raise AssertionError(f"generic entry used for {text!r}")

    async def embed_batch(self, texts):
        raise AssertionError(f"generic entry used for {texts[:1]!r}")

    async def embed_documents(self, texts):
        self.cards.extend(texts)
        return [self.vector(text) for text in texts]

    async def embed_query(self, text):
        self.queries.append(text)
        return self.vector(text)

    async def embed_queries(self, texts):
        self.queries.extend(texts)
        return [self.vector(text) for text in texts]


async def test_messages_probes_and_tool_queries_take_the_query_form(tmp_path, fast_indexer):  # noqa: F811
    embedder = FormEmbedder()
    service = await _started(tmp_path, embedder)
    try:
        await _import(service, _pack())
        await service.set_pack_auto_context("demo-memes", True)
        for _ in range(300):
            listed = await service.list_packs()
            if service._vectors is not None and all(p["vector_state"] == "complete" for p in listed):
                break
            await asyncio.sleep(0.02)
        else:
            raise AssertionError("vectors never finished")
        text = "今天好热啊，空调都不管用"
        for _ in range(100):
            result = await service.turn_context(text=text)
            tasks = list(service._calibration._tasks)
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            elif {key[2] for key in service._calibration._backgrounds} == {"demo-memes"}:
                break
            await asyncio.sleep(0.01)
        else:
            raise AssertionError("calibration never finished")
        assert result["retrieval_mode"] == "hybrid"
        await service.query(query="rubber duck")

        assert set(PROBES) <= set(embedder.queries)
        assert {text, "rubber duck"} <= set(embedder.queries)
        assert embedder.cards
        assert not set(embedder.cards) & set(embedder.queries)
    finally:
        await service.stop()


class HalfForm(FakeEmbedder):
    """Offers one query entry only; records what the card entries embedded."""

    def __init__(self, entry):
        super().__init__()
        self.generic: list[str] = []
        self.query: list[str] = []
        setattr(self, entry, self._query_entry(entry))

    def _query_entry(self, entry):
        async def one(text):
            self.query.append(text)
            return self.vector(text)

        async def many(texts):
            self.query.extend(texts)
            return [self.vector(text) for text in texts]

        return one if entry == "embed_query" else many

    async def embed(self, text):
        self.generic.append(text)
        return self.vector(text)

    async def embed_batch(self, texts):
        self.generic.extend(texts)
        return [self.vector(text) for text in texts]


@pytest.mark.parametrize("entry", ["embed_query", "embed_queries"])
async def test_one_query_entry_alone_leaves_message_and_probes_in_the_card_form(tmp_path, fast_indexer, entry):  # noqa: F811
    embedder = HalfForm(entry)
    service = await _started(tmp_path, embedder)
    try:
        await _import(service, _pack())
        await service.set_pack_auto_context("demo-memes", True)
        for _ in range(300):
            listed = await service.list_packs()
            if service._vectors is not None and all(p["vector_state"] == "complete" for p in listed):
                break
            await asyncio.sleep(0.02)
        else:
            raise AssertionError("vectors never finished")
        text = "今天好热啊，空调都不管用"
        for _ in range(100):
            await service.turn_context(text=text)
            if service._calibration.probes(embedder.model_id()) is not None:
                break
            await asyncio.sleep(0.01)
        else:
            raise AssertionError("calibration probes never finished")
        assert embedder.query == []
        assert text in embedder.generic and set(PROBES) <= set(embedder.generic)
    finally:
        await service.stop()


async def test_start_query_embedding_without_embedder_returns_none(tmp_path):
    service = await _started(tmp_path, embedder=None)
    try:
        assert service._start_query_embedding("rubber duck", limit=4) is None
        assert service._start_query_embedding("rubber duck", limit=4, probe_model_id="m") is None
    finally:
        await service.stop()
