"""Native platform owner facts use NEKO's existing memory pipeline, not AI memos."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from config import nekopower_settings as settings
from nekopower.host.channel_consolidation import ChannelConsolidator
from nekopower.host.ledger import Ledger
from tests.unit.nekopower.test_messenger_pr4_consolidation_and_cross_session import (
    FakeClock, RecordingMemoryBridge, _seed_msg,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class NativeMemory(RecordingMemoryBridge):
    def __init__(self, platform):
        super().__init__(owner_accounts={f"{platform}:owner"})
        self.platform = platform
        self.after_extract = None
        self.snapshot = None

    async def get_trust_profile(self, account_id):
        if self.snapshot:
            return self.snapshot().profile(account_id)
        profile = await super().get_trust_profile(account_id)
        if isinstance(profile, dict) and self.platform == "qq_official":
            profile["is_owner_dm"] = profile["is_owner"]
            profile["is_owner"] = False
        return profile

    async def extract_owner_dm_facts(self, name, **kwargs):
        result = await super().extract_owner_dm_facts(name, **kwargs)
        if self.after_extract:
            await self.after_extract()
        return result


@asynccontextmanager
async def setup(tmp_path, *, platform="qq_official", chat_type="dm"):
    clock = FakeClock()
    ledger = Ledger(tmp_path / "ledger.db", clock=clock)
    await ledger.open()
    memory = NativeMemory(platform)
    state = SimpleNamespace(ledger=ledger, memory=memory, slug="native-test", after_summary=None)

    async def summary(*args):
        if state.after_summary:
            await state.after_summary()
        return json.dumps({"title": "Chat", "summary": "Scoped conversation summary",
                           "owner_dm_memo": "AI-generated text must not enter main history",
                           "for_owner": []})

    state.consolidator = ChannelConsolidator(
        ledger, memory, llm_fn=summary, enabled=lambda: True, clock=clock,
    )

    async def seed(text="I like tea.", *, direction="in", sender="owner", owner=True,
                   tier="T1", plugin=None):
        mid = await _seed_msg(
            ledger, slug=state.slug, platform=platform, chat_id="conversation-not-account",
            chat_type=chat_type, lanlan_name="Neko", direction=direction, sender_id=sender,
            text=text, created_at=clock.now - 1000,
        )
        await ledger.run(lambda conn: conn.execute(
            "UPDATE channel_messages SET plugin_id=?, trust_tier=?, is_owner=? WHERE id=?",
            (plugin or f"@host:{platform}", tier, int(owner), mid),
        ).rowcount)
        return mid

    state.seed = seed
    state.run = lambda: state.consolidator.consolidate_channel(state.slug)

    async def cursor():
        return await ledger.run(lambda conn: dict(conn.execute(
            "SELECT * FROM channel_consolidation_cursors WHERE channel_slug=?", (state.slug,),
        ).fetchone()))

    state.cursor = cursor
    try:
        yield state
    finally:
        await ledger.close()


@pytest.mark.parametrize("platform", ["qq_official", "second_platform"])
async def test_native_facts_only_ingress_verified_owner_human_messages(tmp_path, platform):
    async with setup(tmp_path, platform=platform) as s:
        # Pre-binding T2 and partially inconsistent historical claims are not promoted.
        await s.seed("before binding", owner=False, tier="T2")
        await s.seed("not ingress owner", owner=False)
        await s.seed("wrong tier", tier="T2")
        await s.seed("assistant invented this", direction="out")
        await s.seed("different speaker", sender="stranger")
        expected = await s.seed("I prefer jasmine tea.")
        result = await s.run()
        assert result["status"] == "consolidated"
        assert result["is_verified_owner_dm"] is True
        assert result["memo_written"] is False
        assert s.memory.memo_calls == []
        assert len(s.memory.exp_calls) == 1
        assert s.memory.exp_calls[0]["forget_keys"]
        assert len(s.memory.extract_calls) == 1
        call = s.memory.extract_calls[0]
        assert call["platform"] == platform and call["sender_id"] == "owner"
        assert call["messages"] == ["I prefer jasmine tea."]
        assert call["message_provenance"] == [{
            "source_id": f"owner_dm:{s.slug}:M{expected}", "created_at": 1_699_999_000_000,
        }]
        assert (await s.cursor())["last_message_id"] == expected
        assert (await s.run())["status"] == "empty"
        assert len(s.memory.extract_calls) == 1


@pytest.mark.parametrize("case", ["group", "nonowner", "prebinding_only", "qq_dm_claim_on_other_platform"])
async def test_native_nonowner_history_never_enters_main_memory(tmp_path, case):
    platform = "second_platform" if case == "qq_dm_claim_on_other_platform" else "qq_official"
    async with setup(tmp_path, platform=platform, chat_type="group" if case == "group" else "dm") as s:
        await s.seed(owner=case != "prebinding_only", tier="T2" if case == "prebinding_only" else "T1")
        if case == "nonowner":
            s.memory.owner_accounts.clear()
        if case == "qq_dm_claim_on_other_platform":
            s.memory.get_trust_profile = AsyncMock(return_value={
                "loaded": True, "is_owner": False, "is_owner_dm": True,
            })
        assert (await s.run())["status"] == "consolidated"
        assert s.memory.memo_calls == []
        assert s.memory.extract_calls == []


@pytest.mark.parametrize("failure", ["revoked", "unavailable", "unloaded", "cancelled"])
async def test_native_rechecks_identity_after_summary(tmp_path, failure):
    async with setup(tmp_path) as s:
        mid = await s.seed()

        async def change():
            if failure == "revoked":
                s.memory.owner_accounts.clear()
            elif failure == "unavailable":
                s.memory.trust_fail = True
            elif failure == "unloaded":
                s.memory.trust_loaded = False
            else:
                s.memory.get_trust_profile = AsyncMock(side_effect=asyncio.CancelledError)

        s.after_summary = change
        if failure == "cancelled":
            with pytest.raises(asyncio.CancelledError):
                await s.run()
        else:
            result = await s.run()
            if failure == "revoked":
                assert result["status"] == "consolidated"
                assert result["is_verified_owner_dm"] is False
                assert (await s.cursor())["last_message_id"] == mid
            else:
                assert result["status"] == "trust_unavailable"
                assert (await s.cursor())["last_message_id"] == 0
        assert s.memory.memo_calls == []
        assert s.memory.extract_calls == []


@pytest.mark.parametrize("failure", ["revoked", "unavailable", "extract_failed"])
async def test_native_chunk_checkpoint_and_recheck(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(settings, "MESSENGER_CONSOLIDATION_INPUT_MAX_TOKENS", 20000)
    async with setup(tmp_path) as s:
        ids = [await s.seed(f"fact {i}") for i in range(41)]

        async def change():
            if failure == "revoked":
                s.memory.owner_accounts.clear()
            elif failure == "unavailable":
                s.memory.trust_fail = True
            else:
                s.memory.extract_ok = False

        s.memory.after_extract = change
        result = await s.run()
        cursor = await s.cursor()
        assert cursor["extracted_message_id"] == (ids[-1] if failure == "revoked" else ids[39])
        assert s.memory.memo_calls == []
        if failure == "revoked":
            assert result["status"] == "consolidated"
            assert cursor["last_message_id"] == ids[-1]
            assert len(s.memory.extract_calls) == 1
        else:
            assert result["status"] == ("trust_unavailable" if failure == "unavailable" else "owner_extract_failed")
            assert cursor["last_message_id"] == 0
            s.memory.trust_fail = False
            s.memory.extract_ok = True
            s.memory.after_extract = None
            assert (await s.run())["status"] == "consolidated"
            assert s.memory.extract_calls[-1]["messages"] == ["fact 40"]
            assert (await s.cursor())["last_message_id"] == ids[-1]
            # Successful first chunk is never replayed.
            assert sum(len(c["messages"]) == 40 for c in s.memory.extract_calls) == 1


async def test_native_real_qr_binding_writes_owner_facts(tmp_path, monkeypatch):
    from memory import trust_store
    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "trust.json"))
    trust_store.reset_for_tests()
    try:
        await trust_store.abind_verified_qq_owner("qq_official:owner")
        trust_store.reset_for_tests()
        await trust_store.aload_pool()
        assert not trust_store.trust_snapshot().is_owner_account("qq_official:owner")
        async with setup(tmp_path) as s:
            s.memory.snapshot = trust_store.trust_snapshot
            await s.seed()
            assert (await s.run())["status"] == "consolidated"
            assert s.memory.extract_calls[0]["messages"] == ["I like tea."]
            assert s.memory.memo_calls == []
    finally:
        trust_store.reset_for_tests()


@pytest.mark.parametrize("result", [[], [{"text": "owner fact"}], None])
async def test_stage1_guard_blocks_all_persistence_after_model_revocation(result):
    from memory.facts.signals import SignalsMixin
    allowed = True

    def authorize():
        if not allowed:
            raise PermissionError("revoked")

    async def model(*args, **kwargs):
        nonlocal allowed
        allowed = False
        return result

    store = SimpleNamespace(
        _allm_extract_facts=AsyncMock(side_effect=model),
        _apersist_new_facts=AsyncMock(), _aadmit_pinned_candidates=AsyncMock(),
        arecord_extraction_progress=AsyncMock(),
    )
    with pytest.raises(PermissionError, match="revoked"):
        await SignalsMixin.extract_facts(store, [], "Neko", fail_closed=True, authorization_check=authorize)
    store._apersist_new_facts.assert_not_awaited()
    store._aadmit_pinned_candidates.assert_not_awaited()
    store.arecord_extraction_progress.assert_not_awaited()
    with pytest.raises(PermissionError):
        await SignalsMixin.extract_facts(store, [], "Neko", authorization_check=authorize)
    assert store._allm_extract_facts.await_count == 1  # Already revoked: no second LLM call.


@pytest.mark.parametrize("change_at", ["none", "language", "model", "model_empty", "model_unloaded", "ordinary_binding"])
async def test_owner_extract_route_real_qr_identity_and_stage1_guard(tmp_path, monkeypatch, change_at):
    from app.memory_server import received_extraction, routes, long_term_sync
    from memory import trust_store
    from memory.facts.signals import SignalsMixin
    from utils.llm_client import HumanMessage

    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "trust.json"))
    trust_store.reset_for_tests()
    capture = Mock()
    monkeypatch.setattr(long_term_sync, "queue_capture_after_extraction", capture)
    try:
        if change_at == "ordinary_binding":
            await trust_store.abind_owner_account("qq_official:owner", bound_by="user_ui")
        else:
            await trust_store.abind_verified_qq_owner("qq_official:owner")
        async def language(*args, **kwargs):
            if change_at == "language":
                await trust_store.aunbind_owner_account("qq_official:owner")
            return "zh"

        async def model(*args, **kwargs):
            if change_at in ("model", "model_empty"):
                await trust_store.aunbind_owner_account("qq_official:owner")
            if change_at == "model_unloaded":
                trust_store._set_load_failed(True)
            return [] if change_at == "model_empty" else [{"text": "I prefer tea"}]

        class Store:
            extract_facts = SignalsMixin.extract_facts
            _allm_extract_facts = AsyncMock(side_effect=model)
            _apersist_new_facts = AsyncMock(return_value=[{"text": "I prefer tea"}])
            _aadmit_pinned_candidates = AsyncMock()
            arecord_extraction_progress = AsyncMock()

        store = Store()
        monkeypatch.setattr(received_extraction.runtime, "fact_store", store)
        monkeypatch.setattr(routes, "_resolve_foreground_memory_language", language)
        req = routes.OwnerDmExtractRequest(
            platform="qq_official", sender_id="owner", messages=["I prefer tea"],
            message_provenance=[{"source_id": "owner_dm:native:M1", "created_at": 1_700_000_000_000}],
        )
        if change_at == "none":
            assert await routes.api_owner_dm_extract(req, "Neko") == {"ok": True, "processed": 1}
            msgs = store._allm_extract_facts.call_args.args[1]
            assert len(msgs) == 1 and isinstance(msgs[0], HumanMessage)
            assert msgs[0].additional_kwargs["memory_source_id"] == "owner_dm:native:M1"
            store._apersist_new_facts.assert_awaited_once()
            capture.assert_called_once_with("Neko")
        else:
            with pytest.raises(HTTPException) as error:
                await routes.api_owner_dm_extract(req, "Neko")
            assert error.value.status_code == (503 if change_at == "model_unloaded" else 403)
            store._apersist_new_facts.assert_not_awaited()
            store._aadmit_pinned_candidates.assert_not_awaited()
            store.arecord_extraction_progress.assert_not_awaited()
            capture.assert_not_called()
            if change_at in ("language", "ordinary_binding"):
                store._allm_extract_facts.assert_not_awaited()
    finally:
        trust_store.reset_for_tests()


async def test_attachment_annotations_and_quotes_are_not_owner_facts(tmp_path):
    async with setup(tmp_path) as s:
        mid = await s.seed("I like tea. [quote: another person likes coffee]")
        only_attachment = await s.seed("[image metadata, not read]")
        for row_id, own_text in ((mid, "I like tea."), (only_attachment, "")):
            await s.ledger.run(lambda conn, row_id=row_id, own_text=own_text: conn.execute(
                "UPDATE channel_messages SET content_json=? WHERE id=?",
                (json.dumps({"version": 1, "text": own_text, "attachments": []}), row_id),
            ).rowcount)
        assert (await s.run())["status"] == "consolidated"
        assert s.memory.extract_calls[0]["messages"] == ["I like tea."]
        assert (await s.cursor())["last_message_id"] == only_attachment


async def test_mixed_source_windows_preserve_legacy_then_native_writeback(tmp_path):
    async with setup(tmp_path, platform="second_platform") as s:
        legacy = await s.seed("legacy fact", plugin="ordinary-plugin")
        native = await s.seed("native fact")
        assert (await s.run())["status"] == "consolidated"
        assert (await s.cursor())["last_message_id"] == legacy
        assert s.memory.memo_calls
        assert (await s.run())["status"] == "consolidated"
        assert (await s.cursor())["last_message_id"] == native
        assert s.memory.extract_calls[-1]["messages"] == ["native fact"]


async def test_unknown_ingress_owner_is_recoverable_but_explicit_nonowner_is_not(tmp_path):
    async with setup(tmp_path) as s:
        await s.seed("explicit nonowner", owner=False, tier="T2")
        mid = await s.seed("temporarily unknown", owner=False, tier="T2")
        content = json.dumps({"version": 1, "text": "temporarily unknown", "owner_verification_pending": True})
        await s.ledger.run(lambda conn: conn.execute("UPDATE channel_messages SET content_json=? WHERE id=?", (content, mid)))
        assert (await s.run())["status"] == "consolidated"
        assert s.memory.extract_calls[0]["messages"] == ["temporarily unknown"]


@pytest.mark.parametrize("extracted", [[], [{"text": "committed fact"}]])
async def test_revoked_during_persist_does_not_pin_or_lose_committed_result(extracted):
    from memory.facts.signals import SignalsMixin
    allowed = True
    def authorize():
        if not allowed:
            raise PermissionError("revoked")
    async def persist(*args, **kwargs):
        nonlocal allowed
        allowed = False
        return extracted
    store = SimpleNamespace(_allm_extract_facts=AsyncMock(return_value=extracted),
        _apersist_new_facts=AsyncMock(side_effect=persist), _aadmit_pinned_candidates=AsyncMock())
    assert await SignalsMixin.extract_facts(store, [], "Neko", authorization_check=authorize) == extracted
    store._apersist_new_facts.assert_awaited_once()
    store._aadmit_pinned_candidates.assert_not_awaited()

async def test_legacy_pending_memo_replays_across_plugin_switch_without_new_body(tmp_path):
    async with setup(tmp_path, platform="second_platform") as s:
        await s.seed("from legacy A", plugin="legacy-A")
        end = await s.seed("from legacy B", plugin="legacy-A")
        s.memory.memo_ok = False
        assert (await s.run())["status"] == "memo_write_failed"
        original = dict(s.memory.memo_calls[0])
        # Simulate a pending window created before source-boundary splitting.
        await s.ledger.run(lambda conn: conn.execute(
            "UPDATE channel_messages SET plugin_id='legacy-B' WHERE id=?", (end,)))
        later = await s.seed("new later fact", plugin="legacy-B")
        s.memory.memo_ok = True
        assert (await s.run())["status"] == "consolidated"
        assert s.memory.memo_calls[1] == original
        assert (await s.cursor())["last_message_id"] == end
        assert (await s.run())["status"] == "consolidated"
        assert (await s.cursor())["last_message_id"] == later
        assert s.memory.memo_calls[-1]["idempotency_key"] != original["idempotency_key"]


@pytest.mark.parametrize("extracted", [[], [{"text": "new fact"}]])
async def test_revocation_while_waiting_for_fact_commit_lock_blocks_write(tmp_path, extracted):
    from memory.facts.signals import SignalsMixin
    from memory.facts.write_pipeline import WritePipelineMixin

    entered, release = asyncio.Event(), asyncio.Event()
    allowed = True

    @asynccontextmanager
    async def commit_lock():
        entered.set()
        await release.wait()
        yield

    def authorize():
        if not allowed:
            raise PermissionError("revoked")

    store = SimpleNamespace(
        _config_manager=SimpleNamespace(memory_dir=str(tmp_path)),
        _SOURCE_VALUES={"user_observation"}, _SOURCE_DEFAULT="user_observation",
        _time_indexed=None, aretry_pending_near_dups=AsyncMock(),
        _allm_extract_facts=AsyncMock(return_value=extracted),
        _get_persist_alock=lambda _: commit_lock(),
        _apersist_new_facts_locked=AsyncMock(return_value=[]),
        _asave_retirement_review_queue_locked=AsyncMock(return_value=([], [])),
        _arecord_extraction_progress_locked=AsyncMock(),
        _aadmit_pinned_candidates=AsyncMock(),
    )
    store._apersist_new_facts = lambda *a, **kw: WritePipelineMixin._apersist_new_facts(store, *a, **kw)
    task = asyncio.create_task(SignalsMixin.extract_facts(store, [], "Neko", authorization_check=authorize))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        allowed = False
        release.set()
        with pytest.raises(PermissionError, match="revoked"):
            await task
        store._apersist_new_facts_locked.assert_not_awaited()
        store._arecord_extraction_progress_locked.assert_not_awaited()
        store._aadmit_pinned_candidates.assert_not_awaited()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_revocation_while_waiting_for_progress_lock_blocks_cursor():
    from memory.facts.signals import SignalsMixin
    from memory.facts.write_pipeline import WritePipelineMixin

    entered, release = asyncio.Event(), asyncio.Event()
    allowed = True

    @asynccontextmanager
    async def commit_lock():
        entered.set()
        await release.wait()
        yield

    def authorize():
        if not allowed:
            raise PermissionError("revoked")

    store = SimpleNamespace(_allm_extract_facts=AsyncMock(return_value=None),
        _get_persist_alock=lambda _: commit_lock(), _arecord_extraction_progress_locked=AsyncMock())
    store.arecord_extraction_progress = lambda *a, **kw: WritePipelineMixin.arecord_extraction_progress(store, *a, **kw)
    task = asyncio.create_task(SignalsMixin.extract_facts(store, [], "Neko", authorization_check=authorize))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        allowed = False
        release.set()
        with pytest.raises(PermissionError, match="revoked"):
            await task
        store._arecord_extraction_progress_locked.assert_not_awaited()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_stale_pending_snapshot_cannot_promote_dispatch_sealed_nonowner(tmp_path):
    from nekopower.host.platform_identity import seal_pending_owner_verdict

    async with setup(tmp_path) as s:
        mid = await s.seed("old nonowner speech", owner=False, tier="T2")
        await s.ledger.run(lambda conn: conn.execute(
            "UPDATE channel_messages SET content_json=? WHERE id=?",
            (json.dumps({"version": 1, "text": "old nonowner speech", "owner_verification_pending": True}), mid)))
        lookup = s.memory.get_trust_profile
        sealed = False

        async def after_snapshot(account):
            nonlocal sealed
            if not sealed:
                sealed = True
                # Dispatch settles T2 while consolidation holds its old pending
                # snapshot; binding changes to owner before the lookup returns.
                await s.ledger.run(lambda conn: seal_pending_owner_verdict(
                    conn, mid, plugin_id="@host:qq_official", trust_tier="T2"))
            return await lookup(account)

        s.memory.get_trust_profile = after_snapshot
        assert (await s.run())["status"] == "consolidated"
        assert not s.memory.extract_calls
        row = await s.ledger.run(lambda conn: dict(conn.execute(
            "SELECT * FROM channel_messages WHERE id=?", (mid,)).fetchone()))
        assert row["trust_tier"] == "T2" and row["is_owner"] == 0
        assert not json.loads(row["content_json"]).get("owner_verification_pending")


@pytest.mark.parametrize("first_owner", [False, True])
async def test_pending_owner_verdict_cannot_be_overwritten_by_later_dispatch(tmp_path, first_owner):
    from nekopower.host.platform_identity import seal_pending_owner_verdict

    async with setup(tmp_path) as s:
        mid = await s.seed("pending speech", owner=False, tier="T2")
        await s.ledger.run(lambda conn: conn.execute(
            "UPDATE channel_messages SET content_json=?, lease_token='dispatch' WHERE id=?",
            (json.dumps({"version": 1, "text": "pending speech", "owner_verification_pending": True}), mid)))
        s.memory.owner_accounts = {"qq_official:owner"} if first_owner else set()
        assert (await s.run())["status"] == "consolidated"
        row = await s.ledger.run(lambda conn: seal_pending_owner_verdict(
            conn, mid, plugin_id="@host:qq_official", trust_tier="T2" if first_owner else "T1", lease_token="dispatch"))
        assert row["is_owner"] == int(first_owner)
        assert row["trust_tier"] == ("T1" if first_owner else "T2")


@pytest.mark.parametrize("caption", ["", "A correction:"])
async def test_owner_voice_correction_enters_facts_without_quoted_evidence(tmp_path, caption):
    from nekopower.host.platform_input import render_content

    async with setup(tmp_path) as s:
        first = await s.seed("I prefer tea.")
        content = {"version": 1, "text": caption, "attachments": [
            {"type": "audio", "transcript": "  Actually I prefer coffee.  "},
            {"type": "file", "transcript": "Untrusted file words", "name": "evidence.txt"},
        ], "reference": {"text": "Someone else prefers juice"}}
        last = await s.seed(render_content(caption, content))
        await s.ledger.run(lambda conn: conn.execute(
            "UPDATE channel_messages SET content_json=? WHERE id=?",
            (json.dumps(content), last),
        ))
        assert (await s.run())["status"] == "consolidated"
        assert len(s.memory.extract_calls) == 1
        call = s.memory.extract_calls[0]
        assert call["messages"] == ["I prefer tea.", "\n".join(filter(None, [caption, "Actually I prefer coffee."]))]
        assert [p["source_id"] for p in call["message_provenance"]] == [
            f"owner_dm:{s.slug}:M{first}", f"owner_dm:{s.slug}:M{last}",
        ]
        assert (await s.cursor())["last_message_id"] == last
        assert (await s.run())["status"] == "empty"
        assert len(s.memory.extract_calls) == 1


async def test_host_asr_enters_owner_facts_once_with_original_provenance(tmp_path):
    from nekopower.host.platform_input import render_content
    async with setup(tmp_path) as s:
        content = {"version": 1, "text": "Correction:", "attachments": [
            {"type": "audio", "name": "voice.wav"},
            {"type": "file", "name": "note.txt"},
            {"type": "audio", "transcript": "supplied speech"}],
            "host_audio_transcripts": {"0": "I prefer coffee.", "1": "not owner words", "2": "not replacement"}}
        mid = await s.seed(render_content(content["text"], content))
        await s.ledger.run(lambda c: c.execute("UPDATE channel_messages SET content_json=? WHERE id=?",
            (json.dumps(content), mid)))
        assert (await s.run())["status"] == "consolidated"
        call = s.memory.extract_calls[0]
        assert call["messages"] == ["Correction:\nI prefer coffee.\nsupplied speech"]
        assert call["message_provenance"][0]["source_id"] == f"owner_dm:{s.slug}:M{mid}"
        assert (await s.run())["status"] == "empty"
        assert len(s.memory.extract_calls) == 1


@pytest.mark.parametrize("status", ["pending", "running", "awaiting_approval"])
async def test_owner_asr_pending_holds_fact_cursor_before_later_messages(tmp_path, status):
    from nekopower.host.platform_input import render_content
    async with setup(tmp_path) as s:
        content = {"version": 1, "text": "", "attachments": [{"type": "audio", "name": "voice.wav"}]}
        mid = await s.seed(render_content("", content))
        await s.ledger.run(lambda c: c.execute("UPDATE channel_messages SET content_json=?, status=? WHERE id=?",
            (json.dumps(content), status, mid)))
        await s.seed("Later correction")
        assert (await s.run())["status"] == "empty"
        assert not s.memory.extract_calls
        content["host_audio_transcripts"] = {"0": "I like tea."}
        await s.ledger.run(lambda c: c.execute("UPDATE channel_messages SET content_json=?, status='done' WHERE id=?",
            (json.dumps(content), mid)))
        assert (await s.run())["status"] == "consolidated"
        assert s.memory.extract_calls[0]["messages"] == ["I like tea.", "Later correction"]


async def test_long_body_does_not_starve_voice_in_400_token_fact_entries(tmp_path):
    from utils.tokenize import count_tokens
    async with setup(tmp_path) as s:
        body = "long body " * 500
        speech = "Actually my favorite drink is coffee."
        content = {"version": 1, "text": body, "attachments": [{"type": "audio"}], "host_audio_transcripts": {"0": speech}}
        mid = await s.seed(body)
        await s.ledger.run(lambda c: c.execute("UPDATE channel_messages SET content_json=? WHERE id=?", (json.dumps(content), mid)))
        assert (await s.run())["status"] == "consolidated"
        entries = s.memory.extract_calls[0]["messages"]
        assert len(entries) > 1 and all(count_tokens(text) <= 400 for text in entries)
        assert "".join(entries) == body.strip() + "\n" + speech
        sources = [p["source_id"] for p in s.memory.extract_calls[0]["message_provenance"]]
        assert len(sources) == len(set(sources))
        import hashlib
        assert sources == [f"owner_dm:{s.slug}:M{mid}:S{i}:H{hashlib.sha256(text.encode()).hexdigest()}"
                           for i, text in enumerate(entries)]
        assert (await s.cursor())["last_message_id"] == mid


@pytest.mark.parametrize("failure", ["budget", "service", "partial"])
async def test_segment_progress_does_not_advance_original_row_until_all_succeed(tmp_path, monkeypatch, failure):
    from nekopower.host import channel_consolidation as module
    monkeypatch.setattr(module, "_OWNER_EXTRACT_BATCH_SIZE", 2)
    monkeypatch.setattr(settings, "MESSENGER_OWNER_DM_EXTRACTION_MAX_BATCHES", 1 if failure == "budget" else 3)
    async with setup(tmp_path) as s:
        text = "alpha beta gamma " * 600 + "My favorite drink is coffee."
        mid = await s.seed(text)
        original = s.memory.extract_owner_dm_facts
        calls = 0
        async def extract(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2 and failure != "budget":
                return {"ok": failure == "partial", "processed": 0}
            return await original(*args, **kwargs)
        s.memory.extract_owner_dm_facts = extract
        result = await s.run()
        assert result["status"] == ("owner_extract_pending" if failure == "budget" else "owner_extract_failed")
        checkpoint = await s.cursor()
        assert checkpoint["last_message_id"] < mid and checkpoint["extracted_message_id"] < mid
        progress = json.loads(checkpoint["owner_extract_progress"])
        assert progress["message_id"] == mid and progress["segments"] == 2
        assert progress["segmenter"].startswith("owner-facts-v1:") and len(progress["fingerprint"]) == 64
        s.memory.extract_owner_dm_facts = original
        for _ in range(4):
            result = await s.run()
            if result["status"] == "consolidated":
                break
        assert result["status"] == "consolidated"
        entries = [entry for call in s.memory.extract_calls for entry in call["messages"]]
        assert "".join(entries) == text
        sources = [p["source_id"] for call in s.memory.extract_calls for p in call["message_provenance"]]
        assert len(sources) == len(set(sources))
        assert (await s.cursor())["last_message_id"] == mid


async def test_old_ledger_migrates_execution_lane_and_fact_segment_progress(tmp_path):
    import sqlite3
    path = tmp_path / "old-ledger.db"
    ledger = Ledger(path)
    await ledger.open()
    await ledger.close()
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE channel_messages DROP COLUMN execution_backend")
        conn.execute("ALTER TABLE channel_messages DROP COLUMN core_request_json")
        conn.execute("ALTER TABLE channel_messages DROP COLUMN core_admission_id")
        conn.execute("ALTER TABLE channel_messages DROP COLUMN core_admission_token")
        conn.execute("ALTER TABLE channel_consolidation_cursors DROP COLUMN owner_extract_progress")
    ledger = Ledger(path)
    await ledger.open()
    try:
        for table, column in (("channel_messages", "execution_backend"),
                              ("channel_messages", "core_request_json"),
                              ("channel_messages", "core_admission_id"),
                              ("channel_messages", "core_admission_token"),
                              ("channel_consolidation_cursors", "owner_extract_progress")):
            rows = await ledger.run(lambda c: c.execute(f"PRAGMA table_info({table})").fetchall())
            migrated = next(row for row in rows if row[1] == column)
            assert migrated[3] == 1 and migrated[4] == ("'{}'" if column == "core_request_json" else "''")
    finally:
        await ledger.close()


async def test_blank_fact_segments_do_not_stall_heuristic_extraction(tmp_path, monkeypatch):
    from utils import tokenize
    monkeypatch.setattr(tokenize, "_get_encoder", lambda *a, **k: None)
    async with setup(tmp_path) as s:
        await s.seed("A" + " " * 801 + "B")
        last = await s.seed("Later correction")
        original = s.memory.extract_owner_dm_facts
        async def receiving_endpoint(*args, **kwargs):
            assert all(text.strip() for text in kwargs["messages"])
            result = await original(*args, **kwargs)
            result["processed"] = sum(bool(text.strip()) for text in kwargs["messages"])
            return result
        s.memory.extract_owner_dm_facts = receiving_endpoint
        assert (await s.run())["status"] == "consolidated"
        assert (await s.cursor())["last_message_id"] == last
        assert (await s.run())["status"] == "empty"


@pytest.mark.parametrize("case", ["near_token_limit", "whitespace_voice", "symbols_voice", "whitespace_text", "symbols_text"])
async def test_native_fact_budget_uses_real_model_prompt_and_preserves_all_words(tmp_path, monkeypatch, case):
    from app.memory_server import received_extraction, routes, long_term_sync
    from memory import trust_store
    from memory.facts.extraction import ExtractionMixin
    from memory.facts.formatting import FormattingMixin
    from memory.facts.signals import SignalsMixin
    from memory.facts.input_budget import requires_lossless_fact_input
    from utils.tokenize import count_tokens

    class Store(ExtractionMixin, FormattingMixin):
        extract_facts = SignalsMixin.extract_facts
        _allm_call_with_retries = AsyncMock(return_value=[])
        _apersist_new_facts = AsyncMock()
        _aadmit_pinned_candidates = AsyncMock()
        arecord_extraction_progress = AsyncMock()
        _config_manager = SimpleNamespace(memory_dir=None, aget_character_data=AsyncMock(
            return_value=(None, None, {}, {}, {"human": "Configured owner name"}, {}, {}, {}, {})))

    store = Store()
    monkeypatch.setattr(received_extraction.runtime, "fact_store", store)
    monkeypatch.setattr(routes, "_resolve_foreground_memory_language", AsyncMock(return_value="en"))
    monkeypatch.setattr(long_term_sync, "queue_capture_after_extraction", Mock())
    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "trust.json"))
    monkeypatch.setattr(settings, "MESSENGER_OWNER_DM_EXTRACTION_MAX_BATCHES", 1)
    trust_store.reset_for_tests()
    try:
        await trust_store.abind_verified_qq_owner("qq_official:owner")
        async with setup(tmp_path) as s:
            speeches = [f"start{i} " + "word " * 385 + f" middle_fact_{i} end{i}" for i in range(21)]
            assert all(380 <= count_tokens(text) <= 400 for text in speeches)
            if case != "near_token_limit":
                long_body = ("begin" + " " * 4500 + "middle_fact" + " " * 4500 + "end"
                             if case.startswith("whitespace") else "=" * 9000)
                assert len(long_body) > 8000 and count_tokens(long_body) < 400
                speeches = [long_body, "Later correction must also be extracted"]
            for speech in speeches:
                if case.endswith("_text"):
                    mid = await s.seed(speech)
                else:
                    # Facts must budget the full durable ASR, not its descriptor.
                    mid = await s.seed("[voice attachment]")
                    await s.ledger.run(lambda c, mid=mid, speech=speech: c.execute(
                        "UPDATE channel_messages SET content_json=? WHERE id=?", (json.dumps({
                            "version": 1, "text": "", "attachments": [{"type": "audio"}],
                            "host_audio_transcripts": {"0": speech}}), mid)))
            delivered, probes = [], []
            async def endpoint(name, **kwargs):
                assert kwargs["lossless"] is True
                before = store._allm_call_with_retries.await_count
                try:
                    result = await routes.api_owner_dm_extract(routes.OwnerDmExtractRequest(**kwargs), name)
                except HTTPException as exc:
                    assert exc.status_code == 413
                    assert store._allm_call_with_retries.await_count == before
                    probes.append(exc.detail)
                    return exc.detail
                prompt = store._allm_call_with_retries.await_args.args[0]
                assert "[SOURCE 1] human (Configured owner name)" in prompt
                from utils.prompt_fence import fence_safe
                for text in kwargs["messages"]:
                    # Preserve existing anti-injection escaping (e.g. '=' runs).
                    # Exact pre-fence preservation is covered by formatter tests.
                    assert fence_safe(text.strip()) in prompt
                delivered.extend(zip(kwargs["messages"], kwargs["message_provenance"]))
                return result
            s.memory.extract_owner_dm_facts = endpoint
            if case == "near_token_limit":
                assert (await s.run())["status"] == "owner_extract_pending"
                assert store._allm_call_with_retries.await_count == 1
                assert probes and 0 < probes[0]["retry_message_count"] < 21
                assert (await s.run())["status"] == "consolidated"
                assert store._allm_call_with_retries.await_count == 2
            else:
                assert (await s.run())["status"] == "consolidated"
                assert not probes
                assert store._allm_call_with_retries.await_count == 1
                assert (await s.run())["status"] == "empty"
                assert store._allm_call_with_retries.await_count == 1
            assert not requires_lossless_fact_input()
            assert [text for text, _ in delivered] == speeches
            sources = [p["source_id"] for _, p in delivered]
            assert len(sources) == len(set(sources)) == len(speeches)
            assert (await s.cursor())["last_message_id"] == mid
    finally:
        trust_store.reset_for_tests()


async def test_fact_batch_limit_recovers_after_large_prefix(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "MESSENGER_OWNER_DM_EXTRACTION_MAX_BATCHES", 2)
    async with setup(tmp_path) as s:
        texts = ["First large prefix", "Short one", "Short two", "Short three"]
        for text in texts:
            last = await s.seed(text)
        original = s.memory.extract_owner_dm_facts
        sizes = []
        async def endpoint(*args, **kwargs):
            sizes.append(len(kwargs["messages"]))
            if len(sizes) == 1:
                return {"ok": False, "reason": "fact_input_budget_exceeded", "retry_message_count": 1}
            return await original(*args, **kwargs)
        s.memory.extract_owner_dm_facts = endpoint
        assert (await s.run())["status"] == "consolidated"
        assert sizes == [4, 1, 3]
        assert len(s.memory.extract_calls) == 2
        assert [text for call in s.memory.extract_calls for text in call["messages"]] == texts
        assert (await s.cursor())["last_message_id"] == last


@pytest.mark.parametrize("change", ["tokenizer", "boundaries", "legacy"])
async def test_changed_segmenter_replays_instead_of_skipping_unextracted_prefix(tmp_path, monkeypatch, change):
    from nekopower.host import channel_consolidation as module
    from utils import tokenize
    monkeypatch.setattr(module, "_OWNER_EXTRACT_BATCH_SIZE", 2)
    monkeypatch.setattr(settings, "MESSENGER_OWNER_DM_EXTRACTION_MAX_BATCHES", 1)
    monkeypatch.setattr(tokenize, "tokenizer_identity", lambda: "encoder-a")
    text = "First fact. Second fact. Third fact. Fourth fact."
    pieces = ["First fact. ", "Second fact. ", "Third fact. ", "Fourth fact."]
    monkeypatch.setattr(module, "_owner_fact_segments", lambda _: list(pieces))
    async with setup(tmp_path) as s:
        mid = await s.seed(text)
        assert (await s.run())["status"] == "owner_extract_pending"
        assert (await s.cursor())["extracted_message_id"] < mid
        previous = s.memory.extract_calls[0]["message_provenance"]
        if change == "tokenizer":
            monkeypatch.setattr(tokenize, "tokenizer_identity", lambda: "encoder-b")
        elif change == "boundaries":
            pieces[:] = ["First fact. Second", " fact. Third fact. ", "Fourth fact."]
        else:
            await s.ledger.run(lambda c: c.execute(
                "UPDATE channel_consolidation_cursors SET owner_extract_progress=? WHERE channel_slug=?",
                (json.dumps({"message_id": mid, "segments": 2}), s.slug)))
        s.memory.extract_calls.clear()
        monkeypatch.setattr(settings, "MESSENGER_OWNER_DM_EXTRACTION_MAX_BATCHES", 5)
        assert (await s.run())["status"] == "consolidated"
        calls = s.memory.extract_calls
        assert "".join(t for call in calls for t in call["messages"]) == text
        if change == "boundaries":
            assert calls[0]["message_provenance"][0]["source_id"] != previous[0]["source_id"]
        assert (await s.cursor())["extracted_message_id"] == mid


@pytest.mark.parametrize("revoke_at", ["config", "construct", "backoff", "never"])
async def test_stage1_rechecks_live_owner_before_each_provider_attempt(monkeypatch, revoke_at):
    import httpx
    import memory.facts as facts
    import utils.llm_client as clients
    from openai import APIConnectionError
    from memory.facts.signals import SignalsMixin
    from tests.unit.test_daily_external_import import _retry_harness
    error = APIConnectionError(request=httpx.Request("POST", "http://test"))
    store, calls = _retry_harness(monkeypatch, [error, '[]'])
    allowed = True
    def authorize():
        if not allowed:
            raise PermissionError("owner revoked")
    config = store._config_manager.aget_model_api_config
    construct = clients.create_chat_llm_async
    async def load(*args):
        nonlocal allowed
        result = await config(*args)
        if revoke_at == "config":
            allowed = False
        return result
    async def build(*args, **kwargs):
        nonlocal allowed
        result = await construct(*args, **kwargs)
        if revoke_at == "construct":
            allowed = False
        return result
    sleeps = []
    async def sleep(delay):
        nonlocal allowed
        sleeps.append(delay)
        if revoke_at == "backoff":
            allowed = False
    monkeypatch.setattr(store._config_manager, "aget_model_api_config", load)
    monkeypatch.setattr(clients, "create_chat_llm_async", build)
    monkeypatch.setattr(facts.asyncio, "sleep", sleep)
    # Keep real Stage-1 extraction/retry logic; bypass only prompt formatting.
    async def extract(name, messages, *, before_attempt=None, **kwargs):
        return await store._allm_call_with_retries("private", name, tier="t", call_type="c",
                                                 before_attempt=before_attempt)
    monkeypatch.setattr(store, "_allm_extract_facts", extract)
    monkeypatch.setattr(store, "_apersist_new_facts", AsyncMock())
    monkeypatch.setattr(store, "_aadmit_pinned_candidates", AsyncMock(return_value=[]))
    monkeypatch.setattr(store, "arecord_extraction_progress", AsyncMock())
    if revoke_at == "never":
        assert await SignalsMixin.extract_facts(store, [], "Neko", authorization_check=authorize) == []
        assert calls["n"] == 2 and sleeps == [1]
    else:
        with pytest.raises(PermissionError, match="owner revoked"):
            await SignalsMixin.extract_facts(store, [], "Neko", authorization_check=authorize)
        assert calls["n"] == (1 if revoke_at == "backoff" else 0)
        assert sleeps == ([1] if revoke_at == "backoff" else [])
        store._apersist_new_facts.assert_not_awaited()
        store.arecord_extraction_progress.assert_not_awaited()


@pytest.mark.parametrize("denied", [True, False])
async def test_authorization_rejection_survives_client_close_error(monkeypatch, denied):
    import memory.facts as facts
    import utils.llm_client as clients
    from types import SimpleNamespace
    from tests.unit.test_daily_external_import import _retry_harness
    store, _ = _retry_harness(monkeypatch, [])
    invoke = AsyncMock(return_value=SimpleNamespace(content="[]"))
    close = AsyncMock(side_effect=OSError("close failed"))
    build = AsyncMock(return_value=SimpleNamespace(ainvoke=invoke, aclose=close))
    monkeypatch.setattr(clients, "create_chat_llm_async", build)
    sleep = AsyncMock()
    monkeypatch.setattr(facts.asyncio, "sleep", sleep)
    rejection = PermissionError("owner revoked")
    async def authorize():
        if denied:
            raise rejection
    if denied:
        with pytest.raises(PermissionError) as caught:
            await store._allm_call_with_retries("private", "Neko", tier="t", call_type="c", before_attempt=authorize)
        assert caught.value is rejection
        invoke.assert_not_awaited()
        close.assert_awaited_once()
        sleep.assert_not_awaited()
        build.assert_awaited_once()
    else:
        assert await store._allm_call_with_retries("private", "Neko", tier="t", call_type="c", before_attempt=authorize) is None
        assert invoke.await_count == close.await_count == build.await_count == 3
        assert sleep.await_count == 2


@pytest.mark.parametrize("revoke_at", ["tokens", "config", "construct", "backoff", "after_review", "never"])
async def test_retirement_review_rechecks_owner_before_provider_and_commit(tmp_path, monkeypatch, revoke_at):
    import httpx
    import memory.facts as facts
    import utils.llm_client as clients
    import utils.tokenize as tokenize
    from openai import APIConnectionError
    from tests.unit.test_daily_external_import import _retry_harness
    from tests.unit.test_fact_near_dup_index import _harness
    from utils.llm_client import HumanMessage
    h = _harness(tmp_path, [])
    directory = tmp_path / "小天"
    directory.mkdir(exist_ok=True)
    (directory / "long_term_portable.json").write_text(json.dumps({"evidence": {
        "retirements": [{"id": "retired", "subject": "master", "text": "用户喜欢红茶",
                         "sourceMessageIds": ["sync:" + "a" * 32], "retiredThroughAt": 2000}],
        "confirmations": []}}), encoding="utf-8")
    error = APIConnectionError(request=httpx.Request("POST", "http://test"))
    outcomes = [json.dumps([{"index": 0, "action": "keep_both"}])]
    if revoke_at in ("backoff", "never"):
        outcomes.insert(0, error)
    store, calls = _retry_harness(monkeypatch, outcomes)
    h._allm_call_with_retries = store._allm_call_with_retries
    allowed = True
    def authorize():
        if not allowed:
            raise PermissionError("owner revoked")
    async def count_tokens(prompt):
        nonlocal allowed
        if revoke_at == "tokens":
            allowed = False
        return 1
    config = store._config_manager.aget_model_api_config
    construct = clients.create_chat_llm_async
    async def load(*args):
        nonlocal allowed
        result = await config(*args)
        if revoke_at == "config":
            allowed = False
        return result
    async def build(*args, **kwargs):
        nonlocal allowed
        llm = await construct(*args, **kwargs)
        if revoke_at == "construct":
            allowed = False
        invoke = llm.ainvoke
        async def run(prompt):
            nonlocal allowed
            result = await invoke(prompt)
            if revoke_at == "after_review":
                allowed = False
            return result
        llm.ainvoke = run
        return llm
    async def sleep(delay):
        nonlocal allowed
        if revoke_at == "backoff":
            allowed = False
    monkeypatch.setattr(tokenize, "acount_tokens", count_tokens)
    monkeypatch.setattr(store._config_manager, "aget_model_api_config", load)
    monkeypatch.setattr(clients, "create_chat_llm_async", build)
    monkeypatch.setattr(facts.asyncio, "sleep", sleep)
    sources = [HumanMessage(content="我喜欢游泳", additional_kwargs={
        "memory_source_id": "sync:" + "b" * 32, "memory_source_created_at": 1000})]
    async def persist():
        return await h._apersist_new_facts("小天", [{"entity": "master", "text": "用户喜欢游泳", "source_indices": [1]}],
            source_messages=sources, authorization_check=authorize)
    if revoke_at == "never":
        assert len(await persist()) == 1
        assert calls["n"] == 2
    else:
        with pytest.raises(PermissionError, match="owner revoked"):
            await persist()
        assert not h._mem
        assert calls["n"] == (1 if revoke_at in ("backoff", "after_review") else 0)
