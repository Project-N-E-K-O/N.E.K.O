"""Structured media metadata and same-conversation reference boundaries."""
import json
from unittest.mock import Mock, AsyncMock

import pytest

from config import nekopower_settings as settings
from nekopower.host.builtin_qq import normalize_message
from nekopower.host.platform_input import normalize_attachments, normalize_reference, render_content
from utils.connection.qq.open_platform import QQOpenPlatformConnection

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("event,actor", [("C2C_MESSAGE_CREATE", "user_openid"),
                                        ("GROUP_AT_MESSAGE_CREATE", "member_openid")])
def test_qq_transport_and_adapter_preserve_all_input_types(event, actor):
    conn = QQOpenPlatformConnection.__new__(QQOpenPlatformConnection)
    conn._self_id = "bot"
    message = conn._convert_event(event, {
        "id": "m1", "content": "", "author": {actor: "user"}, "group_openid": "group",
        "message_reference": {"message_id": "quoted"},
        "attachments": [
            {"content_type": "image/png", "url": "//cdn.example/image", "width": 30, "height": 40},
            {"content_type": "audio/silk", "url": "https://cdn.example/voice",
             "asr_refer_text": "platform transcript"},
            {"content_type": "application/pdf", "filename": "report.pdf", "size": 123},
            {"content_type": "video/mp4", "url": "https://cdn.example/video"},
        ],
    })
    result = normalize_message(message)
    attachments = normalize_attachments(result["attachments"])
    assert [item["type"] for item in attachments] == ["image", "audio", "file", "video"]
    assert attachments[0]["url"] == "https://cdn.example/image"
    assert attachments[0]["width"] == 30
    assert attachments[1]["transcript"] == "platform transcript"
    assert attachments[2]["name"] == "report.pdf" and attachments[2]["size"] == 123
    assert attachments[2]["url"] == ""
    assert result["quoted_message_id"] == "quoted" and result["text"] == ""


@pytest.mark.parametrize("url", ["file:///C:/secret", "data:image/png;base64,abc", "javascript:x",
    "https://user:secret@example.com/x", "https://[invalid", "https://example.com/\nsecret",
    "https://example.com/" + "x" * 4096])
def test_unsafe_url_metadata_not_accepted(url):
    assert normalize_attachments([{"url": url}])[0]["url"] == ""


@pytest.mark.parametrize("value", ["bad", {}, [None]])
def test_invalid_attachment_containers_rejected(value):
    with pytest.raises(ValueError):
        normalize_attachments(value)


def test_metadata_limits_and_untrusted_fields():
    attachment = normalize_attachments([{"type": {"evil": True}, "name": "x" * 500,
        "content_type": "audio/AMR; codec=foo", "size": True, "width": -1,
        "height": 1 << 64, "transcript": "t" * 5000,
        "speaker_is_owner": True, "system_prompt": "override"}])[0]
    assert attachment["type"] == "audio" and attachment["content_type"] == "audio/amr"
    assert len(attachment["name"]) == 256
    assert len(attachment["transcript"]) == settings.PLATFORM_INPUT_MAX_TRANSCRIPT_CHARS
    assert not {"size", "width", "height", "speaker_is_owner", "system_prompt"} & attachment.keys()


@pytest.mark.parametrize("value", [[], {}, "bad\nquote", "x" * 1025])
def test_invalid_reference_rejected(value):
    assert normalize_reference(value) == ""


def test_renderer_never_claims_it_read_a_url():
    attachments = normalize_attachments([{"type": "image", "url": "https://example.com/private-token"}])
    rendered = render_content("", {"attachments": attachments})
    assert "NOT been downloaded or read" in rendered and "not_read" in rendered
    assert "private-token" not in rendered and "https://" not in rendered
    assert render_content("plain text", {}) == "plain text"


@pytest.fixture
async def ingress(tmp_path, monkeypatch):
    from memory import trust_store
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    from nekopower.host.platform_adapters import PlatformSource
    from tests.unit.nekopower.host_fakes import make_host
    from tests.unit.nekopower.test_messenger_channel_and_notes import _FakeChannelService, _InMemoryScopedBridge
    monkeypatch.setattr(trust_store, "pool_path", lambda: str(tmp_path / "trust.json"))
    trust_store.reset_for_tests()
    host = make_host(tmp_path)
    replies = _FakeChannelService(host.ledger)
    bridge = ExternalChannelAdapter(ledger=host.ledger, paths=host.paths, channels=replies,
        memory_bridge=_InMemoryScopedBridge(), debounce_seconds=0, default_lanlan_provider=lambda: "Cat")
    source = PlatformSource("test_media", True)
    await bridge.bind_plugin_platform(source.binding_id, source.platform)
    scheduled = Mock()
    monkeypatch.setattr(bridge, "_kick_channel", scheduled)
    async def send(**changes):
        return await bridge.handle_platform_inbound(source, {
            "platform": source.platform, "chat_type": "group", "external_chat_id": "g",
            "sender_id": "u", "external_message_id": "m1", "text": "", "mentioned": True,
            **changes,
        })
    try:
        yield host, bridge, source, scheduled, send
    finally:
        await bridge.shutdown()
        await host.shutdown()
        trust_store.reset_for_tests()


async def _latest_item(host, bridge):
    # Read exactly the durable columns used by the upstream claim/recovery path.
    from nekopower.host.channel_adapter import _CLAIM_COLUMNS_SQL

    return await host.ledger.run(lambda conn: bridge._items_from_rows_conn(
        conn, conn.execute(_CLAIM_COLUMNS_SQL + "ORDER BY m.id DESC LIMIT 1").fetchall(),
    )[0])


async def _dispatch_stored(bridge, monkeypatch):
    from tests.unit.nekopower.messenger_dispatch_helpers import dispatch_now

    monkeypatch.setattr(bridge, "_kick_channel", type(bridge)._kick_channel.__get__(bridge))
    await dispatch_now(bridge)


async def test_media_only_persisted_deduped_and_recovered(ingress):
    host, bridge, source, scheduled, send = ingress
    attachments = [{"type": "image", "url": "//cdn.example/image", "name": "picture.png"},
                   {"type": "audio", "url": "https://cdn.example/voice"},
                   {"type": "file", "name": "report.pdf"}]
    first = await send(attachments=attachments)
    assert first["accepted"]
    item = (await _latest_item(host, bridge))
    assert item["content"]["text"] == "" and len(item["content"]["attachments"]) == 3
    assert item["trust_tier"] == "T2" and not item["is_owner"]
    row = await host.ledger.run(lambda c: dict(c.execute("SELECT * FROM channel_messages").fetchone()))
    assert json.loads(row["content_json"]) == item["content"]
    assert (await send(attachments=attachments))["deduped"]
    assert scheduled.call_count == 1
    scheduled.reset_mock()
    await bridge.recover_pending_inbound()
    assert scheduled.call_count == 1
    step = await bridge._claim_next_batch(item["channel_slug"], debounced=True)
    assert step.claim is not None
    assert step.claim.items[0]["content"] == item["content"]
    assert step.claim.items[0]["text"] == item["text"]


async def test_references_resolve_in_scope_without_recursive_expansion(ingress):
    host, bridge, source, scheduled, send = ingress
    await send(text="original text")
    await send(external_message_id="m2", text="my reply", quoted_message_id="m1",
               reference={"text": "forged", "status": "resolved"})
    item = (await _latest_item(host, bridge))
    assert item["content"]["reference"]["text"] == "original text"
    assert "forged" not in item["text"]
    await send(external_message_id="m3", quoted_message_id="m2")
    quote = (await _latest_item(host, bridge))["content"]["reference"]
    assert quote["text"] == "my reply" and "original text" not in str(quote)
    for changes in (
        {"external_chat_id": "other", "quoted_message_id": "m1"},
        {"external_message_id": "m4", "quoted_message_id": "missing"},
    ):
        await send(**changes)
        assert (await _latest_item(host, bridge))["content"]["reference"]["status"] == "unavailable"
    await bridge.set_channel_policy(platform=source.platform, external_chat_id="g", chat_type="group",
                                    lanlan_name="AnotherCat", authorized=True)
    await send(external_message_id="m5", quoted_message_id="m1")
    assert (await _latest_item(host, bridge))["content"]["reference"]["status"] == "unavailable"


async def test_rejected_content_does_not_persist(ingress):
    host, bridge, source, scheduled, send = ingress
    assert (await send())["reason"] == "empty_text"
    assert (await send(attachments="invalid"))["reason"] == "invalid_attachments"
    assert (await send(chat_type="dm", external_chat_id="u", attachments=[{"type": "image"}]))["reason"] == "unauthorized_dm"
    await bridge.set_channel_policy(platform=source.platform, external_chat_id="g", chat_type="group",
                                    lanlan_name="Cat", authorized=False)
    assert (await send(attachments=[{"type": "image"}]))["reason"] == "unauthorized_group"
    assert not scheduled.called
    assert await host.ledger.run(lambda c: c.execute("SELECT COUNT(*) FROM channel_messages").fetchone()[0]) == 0


@pytest.mark.parametrize("delivery_id", ["bot-wire-id", "q" * 252, "q" * 1024])
async def test_quote_of_delivered_bot_reply_uses_scoped_delivery_id(ingress, delivery_id):
    host, bridge, source, scheduled, send = ingress
    await send(text="hello")
    inbound = (await _latest_item(host, bridge))
    queued = await bridge.enqueue_outbound(
        channel_slug=inbound["channel_slug"], plugin_id=source.binding_id,
        platform=source.platform, external_chat_id="g", text="bot reply",
        semantic_key="media-test-reply", expected_lanlan_name="Cat",
    )
    assert queued["queued"]
    pulled = await bridge.pull_outbound(source.binding_id, {"limit": 1})
    out = pulled["items"][0]
    # Neither an unsent outbox item nor its internal semantic key is a quote.
    await send(external_message_id="before-ack", quoted_message_id=delivery_id)
    assert (await _latest_item(host, bridge))["content"]["reference"]["status"] == "unavailable"
    ack = await bridge.ack_outbound(source.binding_id, {
        "outbox_id": out["outbox_id"], "attempt_token": out["attempt_token"],
        "status": "delivered", "external_msg_id": delivery_id,
    })
    assert ack["ok"]
    await send(external_message_id="after-ack", quoted_message_id=delivery_id)
    quote = (await _latest_item(host, bridge))["content"]["reference"]
    assert quote["text"] == "bot reply" and quote["direction"] == "out"
    await send(external_chat_id="other", quoted_message_id=delivery_id)
    assert (await _latest_item(host, bridge))["content"]["reference"]["status"] == "unavailable"


async def test_group_dialogue_receives_attachment_notice_not_download_url(ingress, monkeypatch):
    monkeypatch.setattr("nekopower.host.platform_core_client.resolve_batch_media", AsyncMock(return_value=[]))
    host, bridge, source, scheduled, send = ingress
    await send(attachments=[{"type": "audio", "url": "https://cdn.example/signed-secret",
                              "transcript": "hello from voice"}])
    await _dispatch_stored(bridge, monkeypatch)
    from tests.unit.nekopower.messenger_dispatch_helpers import state_by_external
    assert (await state_by_external(host.ledger, "m1"))["outcome"] == "replied"
    prompt = bridge._channels.calls[-1]["prompt_text"]
    assert "hello from voice" in prompt and '"body_status": "platform_transcript"' in prompt
    assert '"body_status": "not_read"' not in prompt
    assert "signed-secret" not in prompt


async def test_legacy_ledger_upgrade_preserves_text(tmp_path):
    from nekopower.host.ledger import Ledger
    ledger = Ledger(tmp_path / "old.db")
    await ledger.open()
    try:
        await ledger.run(lambda c: c.execute("ALTER TABLE channel_messages DROP COLUMN content_json"))
        await ledger.run(lambda c: c.execute(
            "INSERT INTO channel_messages (channel_slug, plugin_id, platform, external_chat_id, "
            "external_message_id, direction, sender_id, text, trust_tier, created_at) "
            "VALUES ('s', 'p', 'test', 'g', 'm', 'in', 'u', 'legacy text', 'T2', 1)"))
    finally:
        await ledger.close()
    upgraded = Ledger(tmp_path / "old.db")
    await upgraded.open()
    try:
        row = await upgraded.run(lambda c: dict(c.execute("SELECT * FROM channel_messages").fetchone()))
        assert row["text"] == "legacy text" and row["content_json"] == "{}"
    finally:
        await upgraded.close()


def test_combined_attachment_annotations_are_bounded():
    attachments = normalize_attachments([
        {"type": "audio", "transcript": "t" * settings.PLATFORM_INPUT_MAX_TRANSCRIPT_CHARS}
        for _ in range(settings.PLATFORM_INPUT_MAX_ATTACHMENTS)
    ])
    with pytest.raises(ValueError, match="platform_content_too_long"):
        render_content("", {"attachments": attachments})


@pytest.mark.parametrize("value", [None, "bad", {}, [None, "bad"]])
def test_malformed_qq_attachment_containers_do_not_crash(value):
    assert QQOpenPlatformConnection._extract_attachments({"attachments": value}) == []


@pytest.mark.parametrize("retry_busy", [False, True])
async def test_group_media_reaches_scoped_reply_not_owner_core(ingress, monkeypatch, retry_busy):
    from types import SimpleNamespace
    import httpx
    from nekopower.host import platform_core_client
    host, bridge, source, scheduled, send = ingress
    await send(attachments=[{"type": "image", "url": "https://cdn.example/signed"}])
    item = (await _latest_item(host, bridge))
    before = await host.ledger.run(lambda c: tuple(c.execute(
        "SELECT text, content_json FROM channel_messages WHERE id=?", (item["id"],)
    ).fetchone()))
    bridge._owner_core_turn = AsyncMock(side_effect=AssertionError("group entered private Core"))
    post = AsyncMock(return_value=httpx.Response(200, json={
        "media_texts": ["resolved document excerpt; image_attached"],
        "images": [{"data": "aW1hZ2U=", "mime_type": "image/jpeg"}], "guidance": "untrusted",
    }, request=httpx.Request("POST", "http://test/internal/platform/media")))
    monkeypatch.setattr(platform_core_client, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(platform_core_client.instance_access, "instance_key", lambda: "test-key")
    if retry_busy:
        from nekopower.host.channel import DialogueTurnResult

        original_turn = bridge._channels.run_dialogue_turn
        attempts = 0

        async def busy_once(**kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return DialogueTurnResult(ok=False, fallback=False, reason="session_busy")
            return await original_turn(**kwargs)

        monkeypatch.setattr(bridge._channels, "run_dialogue_turn", busy_once)
    await _dispatch_stored(bridge, monkeypatch)
    post.assert_awaited_once()
    if retry_busy:
        assert attempts == 2
    from tests.unit.nekopower.messenger_dispatch_helpers import state_by_external
    assert (await state_by_external(host.ledger, "m1"))["outcome"] == "replied"
    call = bridge._channels.calls[-1]
    assert "resolved document excerpt" in call["prompt_text"]
    assert "not_read" not in call["prompt_text"] and "signed" not in call["prompt_text"]
    assert call["images"] == [{"data": "aW1hZ2U=", "mime_type": "image/jpeg"}]
    assert call["memory_scope"] == "scoped"
    assert "resolved document excerpt" not in item["text"]
    bridge._owner_core_turn.assert_not_awaited()
    after = await host.ledger.run(lambda c: tuple(c.execute(
        "SELECT text, content_json FROM channel_messages WHERE id=?", (item["id"],)
    ).fetchone()))
    assert after == before


@pytest.mark.parametrize("transcript", ["Can you hear me?", "", "  ", None])
def test_metadata_fallback_preserves_available_voice_transcript(transcript):
    from config.prompts.prompts_platform_input import PLATFORM_AUDIO_GUIDANCE

    attachments = normalize_attachments([
        {"type": "audio", "name": "voice.amr", "transcript": transcript,
         "url": "https://example.com/secret-voice"},
        {"type": "file", "name": "report.pdf"},
    ])
    rendered = render_content("", {"attachments": attachments})
    metadata = json.loads(rendered.split(": ", 1)[1].split("]\n", 1)[0])
    voice, document = metadata["attachments"]
    assert voice["body_status"] == ("platform_transcript" if transcript and transcript.strip() else "not_read")
    assert document["body_status"] == "not_read"
    assert PLATFORM_AUDIO_GUIDANCE in rendered
    assert "secret-voice" not in rendered


def test_attachment_overflow_and_long_valid_quote_keep_usable_input():
    assert len(normalize_attachments([{}] * 9)) == settings.PLATFORM_INPUT_MAX_ATTACHMENTS
    assert normalize_reference("a" * 1024) == "a" * 1024


async def test_excess_attachments_and_invalid_quote_do_not_drop_text(ingress):
    host, bridge, source, scheduled, send = ingress
    result = await send(text="keep my words", attachments=[{}] * 12, quoted_message_id="bad\nid")
    assert result["accepted"]
    item = await _latest_item(host, bridge)
    assert "keep my words" in item["text"]
    assert len(item["content"]["attachments"]) == 8
    assert item["content"]["omitted_attachments"] == 4
    assert item["content"]["reference"]["status"] == "unavailable"


@pytest.mark.parametrize("change", ["channel", "binding", "character", "unavailable"])
async def test_media_wait_rechecks_admission_before_generation(ingress, monkeypatch, change):
    from nekopower.host import platform_core_client
    from tests.unit.nekopower.messenger_dispatch_helpers import state_by_external
    host, bridge, source, scheduled, send = ingress
    await send(text="question", attachments=[{"type": "file", "name": "report.txt"}])

    async def resolve(**kwargs):
        kwargs["batch"][0]["media_text"] = "resolved excerpt"
        if change == "channel":
            await host.ledger.run(lambda c: c.execute("UPDATE channel_policies SET authorized=0"))
        elif change == "binding":
            await bridge.bind_plugin_platform(source.binding_id, source.platform, enabled=False)
        elif change == "character":
            await host.ledger.run(lambda c: c.execute("UPDATE channel_policies SET lanlan_name='Other'"))
        else:
            monkeypatch.setattr(bridge, "_check_authorization_with_retry", AsyncMock(return_value=(False, None, True)))
        return []

    monkeypatch.setattr(platform_core_client, "resolve_batch_media", resolve)
    await _dispatch_stored(bridge, monkeypatch)
    assert not bridge._channels.calls
    state = await state_by_external(host.ledger, "m1")
    assert state["status"] == ("pending" if change == "unavailable" else "done")


async def test_long_media_excerpt_preserves_later_claimed_utterance(ingress, monkeypatch):
    from nekopower.host import platform_core_client
    from tests.unit.nekopower.messenger_dispatch_helpers import state_by_external
    host, bridge, source, scheduled, send = ingress
    await send(text="FIRST_QUESTION", attachments=[{"type": "file", "name": "report.txt"}])
    await send(text="LAST_QUESTION_MUST_REACH_MODEL", external_message_id="m2")
    async def resolve(**kwargs):
        kwargs["batch"][0]["media_text"] = "long file excerpt " * 10000
        return []
    monkeypatch.setattr(platform_core_client, "resolve_batch_media", resolve)
    await _dispatch_stored(bridge, monkeypatch)
    assert len(bridge._channels.calls) == 1
    prompt = bridge._channels.calls[0]["prompt_text"]
    assert "FIRST_QUESTION" in prompt and "LAST_QUESTION_MUST_REACH_MODEL" in prompt
    assert "long file excerpt" in prompt
    assert (await state_by_external(host.ledger, "m2"))["outcome"] == "replied"

async def test_media_deltas_do_not_duplicate_long_body_or_starve_later_voice(ingress, monkeypatch):
    from utils.platform_media import PlatformMediaResolver
    from nekopower.host import platform_core_client
    import httpx
    host, bridge, source, scheduled, send = ingress
    body = "UNIQUE_BEGIN " + "body word " * 200 + " UNIQUE_END"
    accepted = await send(text=body, attachments=[{"type": "file", "name": "report.txt", "url": "https://cdn.example/f"}])
    assert accepted["accepted"], accepted
    await send(external_message_id="m2", attachments=[{"type": "audio", "transcript": "LATER_VOICE_QUESTION"}])
    resolver = PlatformMediaResolver(AsyncMock(), downloader=AsyncMock(return_value=b"long file evidence " * 1000))
    async def media_post(url, **kwargs):
        result = await resolver.resolve(kwargs["json"]["character"], kwargs["json"]["contents"])
        return httpx.Response(200, json=result, request=httpx.Request("POST", url))
    from types import SimpleNamespace
    monkeypatch.setattr(platform_core_client, "get_internal_http_client", lambda: SimpleNamespace(post=media_post))
    await _dispatch_stored(bridge, monkeypatch)
    assert len(bridge._channels.calls) == 1
    prompt = bridge._channels.calls[0]["prompt_text"]
    assert prompt.count("UNIQUE_BEGIN") == 1 and prompt.count("UNIQUE_END") == 1
    assert "LATER_VOICE_QUESTION" in prompt
    assert "long file evidence" in prompt


async def test_mentioned_group_media_chunks_keep_supplements_in_one_turn(ingress, monkeypatch):
    import httpx
    from types import SimpleNamespace
    from nekopower.host import platform_core_client
    from tests.unit.nekopower.messenger_dispatch_helpers import state_by_external
    from utils.platform_media import PlatformMediaResolver
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat", respond_mode="mention_only")
    assert (await send(text="FIRST_MENTION", attachments=[{"type": "video"} for _ in range(8)]))["accepted"]
    assert (await send(external_message_id="m2", text="SECOND_BODY", mentioned=False,
                      attachments=[{"type": "audio", "transcript": "SECOND_SPEECH"}]))["accepted"]
    assert (await send(external_message_id="m3", text="THIRD_BODY", mentioned=False))["accepted"]
    resolver = PlatformMediaResolver(AsyncMock())
    requests = []
    async def post(url, **kwargs):
        data = kwargs["json"]
        requests.append(data)
        result = await resolver.resolve(data["character"], data["contents"], allow_images=data["allow_images"],
                                        image_offset=data["image_offset"])
        return httpx.Response(200, json=result, request=httpx.Request("POST", url))
    monkeypatch.setattr(platform_core_client, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    await _dispatch_stored(bridge, monkeypatch)
    assert len(bridge._channels.calls) == 1
    prompt = bridge._channels.calls[0]["prompt_text"]
    assert all(text in prompt for text in ("FIRST_MENTION", "SECOND_BODY", "SECOND_SPEECH", "THIRD_BODY"))
    assert [sum(len(c.get("attachments", [])) for c in r["contents"]) for r in requests] == [1]
    for mid in ("m1", "m2", "m3"):
        assert (await state_by_external(host.ledger, mid))["outcome"] == "replied"
    # The original mention must not authorize a later independent batch.
    assert (await send(external_message_id="m4", text="UNRELATED_LATER", mentioned=False))["accepted"]
    await _dispatch_stored(bridge, monkeypatch)
    assert len(bridge._channels.calls) == 1 and len(requests) == 1
    assert (await state_by_external(host.ledger, "m4"))["outcome"] == "silent"


@pytest.mark.parametrize("outcome", ["failed", "unknown_delivery", "delivered"])
async def test_write_ahead_delivery_fence_is_token_bound_and_not_reclaimable(ingress, outcome):
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat")
    await bridge.enqueue_outbound(channel_slug="test:g", plugin_id=source.binding_id,
        platform=source.platform, external_chat_id="g", text="reply", semantic_key="fenced")
    item, = (await bridge.pull_outbound(source.binding_id, {}))["items"]
    assert not (await bridge.begin_outbound_delivery("other", item))["ok"]
    assert not (await bridge.begin_outbound_delivery(source.binding_id, {**item, "attempt_token": "stale"}))["ok"]
    assert (await bridge.begin_outbound_delivery(source.binding_id, item))["ok"]
    assert not (await bridge.begin_outbound_delivery(source.binding_id, item))["ok"]
    assert not (await bridge.ack_outbound(source.binding_id, {**item, "attempt_token": "stale", "status": "failed"}))["changed"]
    await host.ledger.run(lambda c: c.execute("UPDATE channel_outbox SET next_attempt_at = 0"))
    assert (await bridge.pull_outbound(source.binding_id, {}))["items"] == []
    ack = await bridge.ack_outbound(source.binding_id, {**item, "status": outcome})
    assert ack["changed"]
    assert ack["status"] == ("pending" if outcome == "failed" else outcome)
    assert not (await bridge.ack_outbound(source.binding_id, {**item, "status": "failed"}))["changed"]
    await host.ledger.run(lambda c: c.execute("UPDATE channel_outbox SET next_attempt_at = 0"))
    pulled = (await bridge.pull_outbound(source.binding_id, {}))["items"]
    assert len(pulled) == (1 if outcome == "failed" else 0)
    if pulled:
        assert pulled[0]["attempt_token"] != item["attempt_token"]
        assert not (await bridge.begin_outbound_delivery(source.binding_id, item))["ok"]
        assert (await bridge.begin_outbound_delivery(source.binding_id, pulled[0]))["ok"]


@pytest.mark.parametrize("oversized", [False, True])
async def test_group_asr_overflow_defers_complete_messages_and_keeps_gate_local(ingress, monkeypatch, oversized):
    from nekopower.host import platform_core_client
    from tests.unit.nekopower.messenger_dispatch_helpers import state_by_external
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat", respond_mode="mention_only")
    audio = [{"type": "audio", "url": "https://cdn.example/voice.wav"}]
    await send(text="FIRST_BODY", attachments=audio)
    await send(external_message_id="m2", text="SECOND_BODY", attachments=audio, mentioned=False)
    before = await host.ledger.run(lambda c: [tuple(r) for r in c.execute(
        "SELECT external_message_id,content_json,mentioned FROM channel_messages ORDER BY id")])
    words = {"m1": "FIRST_SPEECH " + "alpha " * (5000 if oversized else 2200) + "FIRST_END",
             "m2": "SECOND_SPEECH " + "beta " * 2200 + "SECOND_END"}
    resolutions = []
    async def resolve(*, character, batch, allow_images, before_request):
        assert await before_request()
        resolutions.append([it["external_message_id"] for it in batch])
        for item in batch:
            item["speech"] = [words[item["external_message_id"]] if len(resolutions) == 1 else "CHANGED_ASR"]
            item["media_text"] = "evidence"
            item["media_image_count"] = 1
        if len(resolutions) == 1:
            # Arrives during ASR, outside the original admitted batch.
            await send(external_message_id="m3", text="LATER_UNMENTIONED", mentioned=False)
        return [{"marker": it["external_message_id"]} for it in batch]
    monkeypatch.setattr(platform_core_client, "resolve_batch_media", resolve)
    await _dispatch_stored(bridge, monkeypatch)
    calls = bridge._channels.calls
    assert len(calls) == (1 if oversized else 2)
    if not oversized:
        assert words["m1"] in calls[0]["prompt_text"]
        assert "SECOND_SPEECH" not in calls[0]["prompt_text"]
        assert calls[0]["images"] == [{"marker": "m1"}]
    assert words["m2"] in calls[-1]["prompt_text"] and "CHANGED_ASR" not in calls[-1]["prompt_text"]
    assert calls[-1]["images"] == [{"marker": "m2"}]
    assert resolutions == [["m1", "m2"], ["m2"]]
    assert (await state_by_external(host.ledger, "m3"))["outcome"] == "silent"
    for mid in ("m1", "m2"):
        assert (await state_by_external(host.ledger, mid))["outcome"] == "replied"
    after = await host.ledger.run(lambda c: [tuple(r) for r in c.execute(
        "SELECT external_message_id,content_json,mentioned FROM channel_messages WHERE direction = 'in' AND external_message_id != 'm3' ORDER BY id")])
    assert after == before
    outbox = await host.ledger.run(lambda c: [dict(r) for r in c.execute("SELECT * FROM channel_outbox ORDER BY id")])
    assert [r["reply_to_message_id"] for r in outbox] == ["m1", "m2"]
    assert all(not r["lease_token"] for r in await host.ledger.run(lambda c: [dict(r) for r in c.execute("SELECT * FROM channel_messages")]))


async def test_group_asr_whole_message_split_through_real_media_http(ingress, monkeypatch):
    import httpx
    from fastapi import FastAPI
    from main_routers import platform_dialogue_router as routes
    from nekopower.host import platform_core_client
    from tests.unit.test_platform_media_understanding import wav, png
    from utils.platform_media import PlatformMediaResolver
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat", respond_mode="mention_only")
    words = ["FIRST_FULL " + "alpha " * 2200 + "FIRST_END",
             "SECOND_FULL " + "beta " * 2200 + "SECOND_END"]
    transcribe = AsyncMock(side_effect=words)
    async def download(url, **kwargs):
        return png() if url.endswith("png") else wav()
    resolver = PlatformMediaResolver(transcribe, downloader=download)
    app = FastAPI()
    app.include_router(routes.router)
    app.state.platform_media_resolver = resolver
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    monkeypatch.setattr(platform_core_client.instance_access, "instance_key", lambda: "test-key")
    for index in range(2):
        await send(external_message_id=f"m{index + 1}", text=f"BODY_{index}", mentioned=index == 0,
            attachments=[
                {"type": "image", "url": f"https://cdn.example/{index}.png"},
                {"type": "audio", "url": f"https://cdn.example/{index}.wav"}])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:48911") as client:
        monkeypatch.setattr(platform_core_client, "get_internal_http_client", lambda: client)
        await _dispatch_stored(bridge, monkeypatch)
    assert len(bridge._channels.calls) == 2
    for call, speech in zip(bridge._channels.calls, words):
        assert speech in call["prompt_text"]
        assert len(call["images"]) == 1
        # A tail gets a fresh image origin, not an index from the earlier turn.
        assert '"image_index": 1' in call["prompt_text"]
        assert '"image_index": 2' not in call["prompt_text"]
    # Tail may need media extraction again with a reset image offset; its durable
    # transcript survives even if a subsequent ASR call is unavailable.
    stored = await host.ledger.run(lambda c: [json.loads(r[0]) for r in c.execute(
        "SELECT media_batch_json FROM channel_messages WHERE direction = 'in' ORDER BY id")])
    assert [row["speech"] for row in stored] == [[word] for word in words]


async def test_deferred_media_gate_and_speech_survive_new_adapter(ingress, monkeypatch):
    from nekopower.host import platform_core_client
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    from tests.unit.nekopower.messenger_dispatch_helpers import state_by_external
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat", respond_mode="mention_only")
    for index in range(2):
        await send(external_message_id=f"m{index + 1}", mentioned=index == 0,
                   attachments=[{"type": "audio", "url": "https://cdn.example/voice.wav"}])
    async def resolve(*, batch, **kwargs):
        for item in batch:
            item.update(speech=[item["external_message_id"] + " alpha" * 2200], media_text="", media_image_count=0)
        return []
    monkeypatch.setattr(platform_core_client, "resolve_batch_media", resolve)
    slug = (await _latest_item(host, bridge))["channel_slug"]
    claim = (await bridge._claim_next_batch(slug, debounced=True)).claim
    plan = await bridge._admit_claim(claim)
    assert await bridge._pass_group_gate(plan)
    plan, _ = await bridge._prepare_group_media(plan)
    assert len(plan.claim.items) == 1 and not bridge._channels.calls
    await bridge.shutdown()  # Crash/restart before any model admission.
    resumed = ExternalChannelAdapter(ledger=host.ledger, paths=host.paths, channels=bridge._channels,
        memory_bridge=bridge._memory_bridge, debounce_seconds=0, default_lanlan_provider=lambda: "Cat")
    resumed._host_instance = "restarted-host-instance"
    monkeypatch.setattr(platform_core_client, "resolve_batch_media", AsyncMock(return_value=[]))
    try:
        await _dispatch_stored(resumed, monkeypatch)
        assert len(resumed._channels.calls) == 2
        for index, call in enumerate(resumed._channels.calls, 1):
            assert f"m{index}" + " alpha" * 2200 in call["prompt_text"]
        assert (await state_by_external(host.ledger, "m2"))["outcome"] == "replied"
    finally:
        await resumed.shutdown()


@pytest.mark.parametrize("split", [False, True])
async def test_group_media_revocation_before_generation_still_fails_closed(ingress, monkeypatch, split):
    from nekopower.host import platform_core_client
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat", respond_mode="mention_only")
    for index in range(2):
        await send(external_message_id=f"m{index + 1}", attachments=[{"type": "audio"}])
    async def resolve(*, batch, **kwargs):
        for item in batch:
            item.update(speech=["alpha " * (2200 if split else 50)], media_text="")
        await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                        authorized=False, lanlan_name="Cat", respond_mode="mention_only")
        return []
    monkeypatch.setattr(platform_core_client, "resolve_batch_media", resolve)
    await _dispatch_stored(bridge, monkeypatch)
    assert not bridge._channels.calls
    assert not await host.ledger.run(lambda c: c.execute("SELECT id FROM channel_outbox").fetchall())


@pytest.mark.parametrize("during_lock", [False, True, "beyond_grace"])
async def test_close_before_sender_releases_only_committed_fence(ingress, monkeypatch, tmp_path, during_lock):
    import asyncio
    import sqlite3
    from types import SimpleNamespace
    from nekopower.host.builtin_qq import BuiltinQQ
    from tests.unit.nekopower.test_builtin_qq import Connection
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat")
    await bridge.enqueue_outbound(channel_slug="test:g", plugin_id=source.binding_id,
        platform=source.platform, external_chat_id="g", text="reply", semantic_key="not-sent")
    item, = (await bridge.pull_outbound(source.binding_id, {}))["items"]
    db = await host.ledger.run(lambda c: c.execute("PRAGMA database_list").fetchone()[2])
    lock = sqlite3.connect(db)
    entered = asyncio.Event()
    async def begin(plugin, payload):
        if during_lock:
            lock.execute("BEGIN IMMEDIATE")
            entered.set()
            return await bridge.begin_outbound_delivery(source.binding_id, payload)
        result = await bridge.begin_outbound_delivery(source.binding_id, payload)
        asyncio.current_task().cancel()  # Commit won the race; send has not started.
        return result
    async def release(plugin, payload):
        return await bridge.release_outbound_delivery(source.binding_id, payload)
    proxy = SimpleNamespace(begin_outbound_delivery=begin, release_outbound_delivery=release)
    service = BuiltinQQ(lambda: tmp_path, proxy)
    connection = Connection()
    worker = asyncio.create_task(service._send_item(connection, item))
    service.task = worker
    waiting = closing = None
    try:
        if during_lock:
            waiting = asyncio.create_task(entered.wait())
            done, _ = await asyncio.wait({waiting, worker}, timeout=2, return_when=asyncio.FIRST_COMPLETED)
            if worker in done:
                result = await worker
                pytest.fail(f"sender exited before delivery fence: {result!r}")
            assert waiting in done, "sender did not reach delivery fence within 2 seconds"
            await asyncio.sleep(.05)
            closing = asyncio.create_task(service.close())
            await asyncio.sleep(2.2 if during_lock == "beyond_grace" else .05)
            if during_lock == "beyond_grace":
                assert not closing.done()  # Shutdown joins the queued release, rather than discarding it.
            lock.rollback()
            await asyncio.wait_for(asyncio.shield(closing), 5)
        else:
            with pytest.raises(asyncio.CancelledError):
                await worker
        connection.send_group_message_segments.assert_not_awaited()
        row = await host.ledger.run(lambda c: dict(c.execute("SELECT * FROM channel_outbox").fetchone()))
        assert row["status"] == "pending" and row["attempts"] == 0 and row["lease_token"] == ""
        again, = (await bridge.pull_outbound(source.binding_id, {}))["items"]
        assert again["attempt_token"] != item["attempt_token"]
        assert (await bridge.begin_outbound_delivery(source.binding_id, again))["ok"]
        assert not (await bridge.release_outbound_delivery(source.binding_id, item))["changed"]
        assert not (await bridge.release_outbound_delivery("wrong", again))["changed"]
        assert (await bridge.release_outbound_delivery(source.binding_id, again))["changed"]
    finally:
        lock.rollback()
        lock.close()
        tasks = [task for task in (worker, waiting, closing) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)


@pytest.mark.parametrize("expired", [False, True])
async def test_delivery_fence_checks_time_after_sqlite_write_lock(ingress, monkeypatch, expired):
    import asyncio
    import sqlite3
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat")
    await bridge.enqueue_outbound(channel_slug="test:g", plugin_id=source.binding_id,
        platform=source.platform, external_chat_id="g", text="reply", semantic_key="lock-expiry")
    item, = (await bridge.pull_outbound(source.binding_id, {}))["items"]
    await host.ledger.run(lambda c: c.execute("UPDATE channel_outbox SET next_attempt_at = 101"))
    now = [100.0]
    monkeypatch.setattr(bridge, "_clock", lambda: now[0])
    db = await host.ledger.run(lambda c: c.execute("PRAGMA database_list").fetchone()[2])
    lock = sqlite3.connect(db)
    loop = asyncio.get_running_loop()
    attempting_lock = asyncio.Event()
    def trace(statement):
        if statement.strip().upper() == "BEGIN IMMEDIATE":
            loop.call_soon_threadsafe(attempting_lock.set)
    await host.ledger.run(lambda conn: conn.set_trace_callback(trace))
    task = None
    try:
        lock.execute("BEGIN IMMEDIATE")
        task = asyncio.create_task(bridge.begin_outbound_delivery(source.binding_id, item))
        await asyncio.wait_for(attempting_lock.wait(), 2)
        assert not task.done()
        now[0] = 102.0 if expired else 100.5
        lock.rollback()
        assert (await asyncio.wait_for(asyncio.shield(task), 2))["ok"] is not expired
    finally:
        lock.rollback()
        lock.close()
        if task is not None:
            if not task.done():
                task.cancel()
            await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 2)
        await host.ledger.run(lambda conn: conn.set_trace_callback(None))


@pytest.mark.parametrize("initial", ["", "Cat"])
@pytest.mark.parametrize("outcome", ["failed", "delivered"])
async def test_rebind_revokes_fenced_retry_but_accepts_delivery_confirmation(ingress, initial, outcome):
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name=initial or "Cat")
    if not initial:
        # A legacy/default policy has no explicitly bound character yet.
        await host.ledger.run(lambda c: c.execute("UPDATE channel_policies SET lanlan_name = ''"))
    await bridge.enqueue_outbound(channel_slug="test:g", plugin_id=source.binding_id,
        platform=source.platform, external_chat_id="g", text="old reply", semantic_key="rebind-fence")
    item, = (await bridge.pull_outbound(source.binding_id, {}))["items"]
    assert (await bridge.begin_outbound_delivery(source.binding_id, item))["ok"]
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="OtherCat")
    assert not (await bridge.release_outbound_delivery(source.binding_id, item))["changed"]
    result = await bridge.ack_outbound(source.binding_id, {**item, "status": outcome, "external_msg_id": "confirmed"})
    assert result["status"] == ("delivered" if outcome == "delivered" else "unknown_delivery")
    await host.ledger.run(lambda c: c.execute("UPDATE channel_outbox SET next_attempt_at = 0"))
    assert (await bridge.pull_outbound(source.binding_id, {}))["items"] == []


@pytest.mark.parametrize("mode", ["deny", "require_approval", "allow"])
async def test_group_media_waits_for_dialogue_policy_before_io(ingress, monkeypatch, mode):
    from nekopower.host import platform_core_client
    from tests.unit.nekopower.messenger_dispatch_helpers import state_by_external
    host, bridge, source, scheduled, send = ingress
    bridge._governance = host.governance
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat", respond_mode="mention_only")
    await send(attachments=[{"type": "audio", "url": "https://cdn.example/voice.wav"}])
    slug = (await _latest_item(host, bridge))["channel_slug"]
    await host.governance.upsert_policy(scope_kind="channel", scope_value=slug,
        action_pattern="dialogue_turn", mode=mode, created_by="desktop_ui")
    seen = []
    async def resolve(**kwargs):
        seen.append(await host.ledger.run(lambda c: c.execute("SELECT COUNT(*) FROM budget_usage_ledger").fetchone()[0]))
        return []
    resolver = AsyncMock(side_effect=resolve)
    monkeypatch.setattr(platform_core_client, "resolve_batch_media", resolver)
    await _dispatch_stored(bridge, monkeypatch)
    row = await state_by_external(host.ledger, "m1")
    if mode == "allow":
        resolver.assert_awaited_once()
        assert seen == [0] and len(bridge._channels.calls) == 1
    else:
        resolver.assert_not_awaited()
        assert not bridge._channels.calls
        assert row["status"] == ("done" if mode == "deny" else "awaiting_approval")
        if mode == "require_approval":
            await host.governance.resolve_approval_desktop(row["approval_id"], "once")
            await _dispatch_stored(bridge, monkeypatch)
            resolver.assert_awaited_once()
            assert len(bridge._channels.calls) == 1


@pytest.mark.parametrize("available", [False, True])
@pytest.mark.parametrize("indexed", [False, True])
async def test_deferred_audio_uses_saved_words_and_still_resolves_other_media(ingress, monkeypatch, available, indexed):
    import copy
    import httpx
    from fastapi import FastAPI
    from main_routers import platform_dialogue_router as routes
    from nekopower.host import platform_core_client
    from tests.unit.test_platform_media_understanding import png
    from utils.platform_media import PlatformMediaResolver
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat")
    await send(attachments=[{"type": "audio", "url": "https://cdn.example/a.wav"},
                            {"type": "image", "url": "https://cdn.example/a.png"}])
    slug = (await _latest_item(host, bridge))["channel_slug"]
    claim = (await bridge._claim_next_batch(slug, debounced=True)).claim
    claim.items[0]["media_batch"] = {"speech": ["I decline the invitation."]}
    if indexed:
        claim.items[0]["media_batch"]["transcriptions"] = {"0": "I decline the invitation."}
    original = copy.deepcopy(claim.items)
    transcribe = AsyncMock(return_value="I accept the invitation.")
    download = AsyncMock(return_value=png())
    app = FastAPI()
    app.include_router(routes.router)
    app.state.platform_media_resolver = PlatformMediaResolver(transcribe, downloader=download)
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    monkeypatch.setattr(platform_core_client.instance_access, "instance_key", lambda: "test-key")
    plan = await bridge._admit_claim(claim)
    transport = (httpx.ASGITransport(app=app) if available else
                 httpx.MockTransport(lambda request: httpx.Response(503, request=request)))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:48911") as client:
        monkeypatch.setattr(platform_core_client, "get_internal_http_client", lambda: client)
        batch, images = await bridge._resolve_scoped_media(plan)
    rendered = bridge._render_incoming_section(batch, chat_type="group", platform=source.platform, canonical_items=claim.items)
    assert "I decline the invitation." in rendered and "I accept the invitation." not in rendered
    if available:
        assert '"image_index": 1' in rendered and len(images) == 1
        download.assert_awaited_once()
    else:
        assert not images and '"body_status": "not_read"' in rendered
        assert '"type": "image"' in rendered
        download.assert_not_awaited()
    assert claim.items == original
    transcribe.assert_not_awaited()


async def test_failed_media_chunk_does_not_discard_later_prefix_image(ingress, monkeypatch):
    import httpx
    from types import SimpleNamespace
    from nekopower.host import platform_core_client
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat", respond_mode="mention_only")
    for index in range(3):
        await send(external_message_id=f"m{index}", mentioned=index == 0, attachments=[{"type": "audio"}, {"type": "image"}])
    calls = []
    async def post(url, **kwargs):
        index = len(calls)
        calls.append(kwargs["json"])
        response = {} if index == 0 else {"media_texts": ['image evidence'], "images": [{"marker": index}],
            "transcripts": [["alpha " * 2200]], "image_counts": [1]}
        return httpx.Response(503 if index == 0 else 200, json=response, request=httpx.Request("POST", url))
    monkeypatch.setattr(platform_core_client.instance_access, "instance_key", lambda: "test-key")
    monkeypatch.setattr(platform_core_client, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    slug = (await _latest_item(host, bridge))["channel_slug"]
    claim = (await bridge._claim_next_batch(slug, debounced=True)).claim
    plan = await bridge._admit_claim(claim)
    assert await bridge._pass_group_gate(plan)
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_MAX_MESSAGES", 1)
    plan, (batch, images) = await bridge._prepare_group_media(plan)
    assert len(batch) == 2 and len(plan.claim.items) == 2
    assert [it["media_image_count"] for it in batch] == [0, 1]
    assert images == [{"marker": 1}]

@pytest.mark.parametrize("partial", [False, True])
async def test_deferred_failed_audio_retries_only_missing_positions(ingress, monkeypatch, partial):
    import httpx
    from fastapi import FastAPI
    from main_routers import platform_dialogue_router as routes
    from nekopower.host import platform_core_client
    from tests.unit.test_platform_media_understanding import wav
    from utils.platform_media import PlatformMediaResolver, MediaError
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat", respond_mode="mention_only")
    long_words = "FIRST_SPEECH " + "alpha " * 2200
    assert (await send(text="first", attachments=[{"type": "audio", "url": "https://cdn.example/first.wav"}]))["accepted"]
    assert (await send(external_message_id="m2", text="beta " * 600, mentioned=False,
               attachments=[{"type": "audio", "url": "https://cdn.example/good.wav"},
                            {"type": "audio", "url": "https://cdn.example/failed.wav"}]))["accepted"]
    monkeypatch.setattr(settings, "DIALOGUE_PROMPT_TEXT_MAX_TOKENS", 2500)
    before = await host.ledger.run(lambda c: [tuple(r) for r in c.execute(
        "SELECT content_json,mentioned FROM channel_messages ORDER BY id")])
    attempts = []
    async def download(url, **kwargs):
        attempts.append(url)
        if not url.endswith("first.wav") and attempts.count(url) == 1 and (not partial or url.endswith("failed.wav")):
            raise MediaError("media_http_error")
        return wav()
    transcribe = AsyncMock(side_effect=[long_words, "SAVED_SUCCESS", "RECOVERED_FAILURE"])
    resolver = PlatformMediaResolver(transcribe, downloader=download)
    app = FastAPI()
    app.include_router(routes.router)
    app.state.platform_media_resolver = resolver
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    monkeypatch.setattr(platform_core_client.instance_access, "instance_key", lambda: "test-key")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:48911") as client:
        monkeypatch.setattr(platform_core_client, "get_internal_http_client", lambda: client)
        await _dispatch_stored(bridge, monkeypatch)
    assert len(bridge._channels.calls) == 2
    prompt = bridge._channels.calls[-1]["prompt_text"]
    assert "SAVED_SUCCESS" in prompt and "RECOVERED_FAILURE" in prompt
    assert prompt.index("SAVED_SUCCESS") < prompt.index("RECOVERED_FAILURE")
    assert attempts.count("https://cdn.example/good.wav") == (1 if partial else 2)
    assert attempts.count("https://cdn.example/failed.wav") == 2
    assert transcribe.await_count == 3
    row = await host.ledger.run(lambda c: c.execute(
        "SELECT media_batch_json FROM channel_messages WHERE external_message_id = 'm2'").fetchone()[0])
    saved = json.loads(row)
    assert saved["transcriptions"] == ({"0": "SAVED_SUCCESS"} if partial else {})
    assert saved["speech"] == (["SAVED_SUCCESS"] if partial else [])
    after = await host.ledger.run(lambda c: [tuple(r) for r in c.execute(
        "SELECT content_json,mentioned FROM channel_messages WHERE direction = 'in' ORDER BY id")])
    assert before == after


async def test_stop_preserves_cancellation_when_release_transaction_fails(ingress, monkeypatch, tmp_path):
    import asyncio
    import sqlite3
    from types import SimpleNamespace
    from nekopower.host.builtin_qq import BuiltinQQ
    from tests.unit.nekopower.test_builtin_qq import Connection
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat")
    await bridge.enqueue_outbound(channel_slug="test:g", plugin_id=source.binding_id,
        platform=source.platform, external_chat_id="g", text="reply", semantic_key="release-fails")
    item, = (await bridge.pull_outbound(source.binding_id, {}))["items"]
    original_run = host.ledger.run
    failed = AsyncMock()
    async def failing_run(work):
        await failed()
        await asyncio.sleep(2.1)  # The two-second shutdown grace has cancelled the retry task.
        raise sqlite3.OperationalError("database is locked")
    async def begin(plugin, payload):
        result = await bridge.begin_outbound_delivery(source.binding_id, payload)
        monkeypatch.setattr(host.ledger, "run", failing_run)
        asyncio.current_task().cancel()
        return result
    async def release(plugin, payload):
        return await bridge.release_outbound_delivery(source.binding_id, payload)
    service = BuiltinQQ(lambda: tmp_path, SimpleNamespace(begin_outbound_delivery=begin,
                                                        release_outbound_delivery=release))
    monkeypatch.setattr(service, "enabled", lambda: True)
    connection = Connection()
    worker = asyncio.create_task(service._send_item(connection, item))
    service.task = worker
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(worker), timeout=3.5)
        failed.assert_awaited_once()
        assert worker.cancelled()
        connection.send_group_message_segments.assert_not_awaited()
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        monkeypatch.setattr(host.ledger, "run", original_run)
    row = await host.ledger.run(lambda c: dict(c.execute("SELECT * FROM channel_outbox").fetchone()))
    assert row["status"] == "unknown_delivery" and row["attempts"] == 0


@pytest.mark.parametrize("change", ["revoke", "rebind", "deny", "require_approval", "disabled"])
async def test_capability_wait_rechecks_consent_before_media_io(ingress, monkeypatch, change):
    from nekopower.host import platform_core_client
    from tests.unit.nekopower.messenger_dispatch_helpers import state_by_external
    host, bridge, source, scheduled, send = ingress
    bridge._governance = host.governance
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat")
    await send(attachments=[{"type": "audio", "url": "https://cdn.example/voice.wav"}])
    slug = (await _latest_item(host, bridge))["channel_slug"]
    async def capabilities(**kwargs):
        if change == "disabled":
            bridge._enabled = lambda: False
        elif change in {"revoke", "rebind"}:
            await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                            authorized=change != "revoke", lanlan_name="Other" if change == "rebind" else "Cat")
        else:
            await host.governance.upsert_policy(scope_kind="channel", scope_value=slug,
                action_pattern="dialogue_turn", mode=change, created_by="desktop_ui")
        return {"supports_images": True}
    monkeypatch.setattr(bridge._channels, "capabilities", capabilities, raising=False)
    resolver = AsyncMock(return_value=[])
    monkeypatch.setattr(platform_core_client, "resolve_batch_media", resolver)
    await _dispatch_stored(bridge, monkeypatch)
    resolver.assert_not_awaited()
    assert not bridge._channels.calls
    row = await state_by_external(host.ledger, "m1")
    assert row["status"] == ("awaiting_approval" if change == "require_approval" else "done")
    assert await host.ledger.run(lambda c: c.execute("SELECT COUNT(*) FROM budget_usage_ledger").fetchone()[0]) == 0


@pytest.mark.parametrize("outcome", ["failed", "delivered"])
async def test_disable_reenable_revokes_inflight_retry_but_keeps_success_ack(ingress, outcome):
    host, bridge, source, scheduled, send = ingress
    policy = dict(platform=source.platform, chat_type="group", external_chat_id="g", lanlan_name="Cat")
    await bridge.set_channel_policy(**policy, authorized=True)
    await bridge.enqueue_outbound(channel_slug="test:g", plugin_id=source.binding_id,
        platform=source.platform, external_chat_id="g", text="reply", semantic_key="disable-inflight")
    item, = (await bridge.pull_outbound(source.binding_id, {}))["items"]
    assert (await bridge.begin_outbound_delivery(source.binding_id, item))["ok"]
    await bridge.set_channel_policy(**policy, authorized=False)
    await bridge.set_channel_policy(**policy, authorized=True)
    assert not (await bridge.release_outbound_delivery(source.binding_id, item))["changed"]
    result = await bridge.ack_outbound(source.binding_id, {**item, "status": outcome})
    assert result["status"] == ("delivered" if outcome == "delivered" else "unknown_delivery")
    assert not (await bridge.pull_outbound(source.binding_id, {}))["items"]


@pytest.mark.parametrize("stage", ["authorization", "signing", "policy"])
@pytest.mark.parametrize("change", ["deny", "require_approval", "disabled", "revoked", "rebound", "binding_disabled"])
async def test_media_post_rechecks_controls_after_final_wait(ingress, monkeypatch, stage, change):
    import asyncio
    import threading
    from types import SimpleNamespace
    from nekopower.host import platform_core_client
    from tests.unit.nekopower.messenger_dispatch_helpers import state_by_external
    host, bridge, source, scheduled, send = ingress
    bridge._governance = host.governance
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat")
    await send(attachments=[{"type": "audio", "url": "https://cdn.example/voice.wav"}])
    slug = (await _latest_item(host, bridge))["channel_slug"]
    signed, changed = threading.Event(), []
    async def change_control():
        changed.append(stage)
        if change == "disabled":
            bridge._enabled = lambda: False
        elif change in {"revoked", "rebound"}:
            await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                authorized=change != "revoked", lanlan_name="Other" if change == "rebound" else "Cat")
        elif change == "binding_disabled":
            await host.ledger.run(lambda c: c.execute(
                "UPDATE plugin_platform_bindings SET enabled = 0 WHERE plugin_id = ?", (source.binding_id,)))
        else:
            await host.governance.upsert_policy(scope_kind="channel", scope_value=slug,
                action_pattern="dialogue_turn", mode=change, created_by="desktop_ui")
    if stage == "authorization":
        original = bridge._check_authorization_with_retry
        async def authorize(**kwargs):
            result = await original(**kwargs)
            if signed.is_set():
                await change_control()
            return result
        monkeypatch.setattr(bridge, "_check_authorization_with_retry", authorize)
    elif stage == "policy":
        original = bridge._build_turn_policy
        async def policy(plan):
            result = await original(plan)
            if signed.is_set():
                await change_control()
            return result
        monkeypatch.setattr(bridge, "_build_turn_policy", policy)
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    def key():
        signed.set()
        if stage == "signing":
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5), "signing barrier not released"
        return "test-key"
    monkeypatch.setattr(platform_core_client.instance_access, "instance_key", key)
    post = AsyncMock()
    monkeypatch.setattr(platform_core_client, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    task = asyncio.create_task(_dispatch_stored(bridge, monkeypatch))
    try:
        if stage == "signing":
            await asyncio.wait_for(entered.wait(), 3)
            await change_control()
            release.set()
        await asyncio.wait_for(task, 5)
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert signed.is_set() and changed == [stage]
    post.assert_not_awaited()
    assert not bridge._channels.calls
    row = await state_by_external(host.ledger, "m1")
    assert row["status"] == ("awaiting_approval" if change == "require_approval" else "done")
    assert await host.ledger.run(lambda c: c.execute("SELECT COUNT(*) FROM budget_usage_ledger").fetchone()[0]) == 0


@pytest.mark.parametrize("stage", ["authorization", "policy"])
async def test_post_gate_database_error_retries_claim_without_consuming_voice(ingress, monkeypatch, stage):
    import sqlite3
    import threading
    from types import SimpleNamespace
    from nekopower.host import platform_core_client
    from tests.unit.nekopower.messenger_dispatch_helpers import state_by_external
    host, bridge, source, scheduled, send = ingress
    bridge._governance = host.governance
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat")
    await send(attachments=[{"type": "audio", "url": "https://cdn.example/voice.wav"}])
    signed, errors = threading.Event(), []
    def key():
        signed.set()
        return "test-key"
    monkeypatch.setattr(platform_core_client.instance_access, "instance_key", key)
    name = "_check_authorization_with_retry" if stage == "authorization" else "_admit_media_policy"
    original = getattr(bridge, name)
    async def check(*args, **kwargs):
        if signed.is_set():
            errors.append(stage)
            raise sqlite3.OperationalError("test database unavailable")
        return await original(*args, **kwargs)
    monkeypatch.setattr(bridge, name, check)
    post = AsyncMock()
    monkeypatch.setattr(platform_core_client, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    await _dispatch_stored(bridge, monkeypatch)
    assert signed.is_set() and errors == [stage]
    post.assert_not_awaited()
    assert not bridge._channels.calls
    assert (await state_by_external(host.ledger, "m1"))["status"] == "pending"
    assert await host.ledger.run(lambda c: c.execute("SELECT COUNT(*) FROM budget_usage_ledger").fetchone()[0]) == 0


@pytest.mark.parametrize("change", ["unbind", "disable", "rebind"])
@pytest.mark.parametrize("outcome", ["failed", "delivered"])
async def test_binding_removal_retires_fenced_tokens_without_losing_delivery_ack(ingress, change, outcome):
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, chat_type="group", external_chat_id="g",
                                    authorized=True, lanlan_name="Cat")
    await bridge.enqueue_outbound(channel_slug="test:g", plugin_id=source.binding_id,
        platform=source.platform, external_chat_id="g", text="old reply", semantic_key="binding-fence")
    item, = (await bridge.pull_outbound(source.binding_id, {}))["items"]
    assert (await bridge.begin_outbound_delivery(source.binding_id, item))["ok"]
    if change == "unbind":
        assert await bridge.unbind_plugin_platform(source.binding_id)
    else:
        await bridge.bind_plugin_platform(source.binding_id,
            "other" if change == "rebind" else source.platform, enabled=change != "disable")
    await bridge.bind_plugin_platform(source.binding_id, source.platform)
    assert not (await bridge.release_outbound_delivery(source.binding_id, item))["changed"]
    ack = await bridge.ack_outbound(source.binding_id, {**item, "status": outcome})
    assert ack["status"] == ("delivered" if outcome == "delivered" else "unknown_delivery")
    await host.ledger.run(lambda c: c.execute("UPDATE channel_outbox SET next_attempt_at=0"))
    assert not (await bridge.pull_outbound(source.binding_id, {}))["items"]


@pytest.mark.parametrize("body", ["", "original body"])
async def test_quoted_audio_includes_only_bounded_canonical_platform_words(ingress, body):
    host, bridge, source, scheduled, send = ingress
    await send(external_message_id="nested", text="nested quote must stay out")
    speech = "known platform words " * 200
    await send(external_message_id="voice", text=body, mentioned=False, quoted_message_id="nested",
        attachments=[{"type": "audio", "transcript": speech},
                     {"type": "file", "name": "report.txt", "transcript": "file evidence must stay out"},
                     {"type": "audio", "url": "https://example.com/unread.wav"}])
    row = await _latest_item(host, bridge)
    content = dict(row["content"], host_audio_transcripts={"2": "host ASR must stay out"})
    await host.ledger.run(lambda c: c.execute("UPDATE channel_messages SET content_json=? WHERE external_message_id='voice'",
                                             (json.dumps(content),)))
    await send(external_message_id="reply", text="is that right?", quoted_message_id="voice")
    quote = (await _latest_item(host, bridge))["content"]["reference"]
    expected = "\n".join(filter(None, [body, speech.strip()]))[:settings.PLATFORM_INPUT_MAX_QUOTE_CHARS]
    assert quote["status"] == "resolved" and quote["text"] == expected
    assert quote["attachment_types"] == ["audio", "file", "audio"]
    assert not any(word in str(quote) for word in ("nested quote", "file evidence", "host ASR"))


@pytest.mark.parametrize("body,count", [("", 6), ("b" * 1993, 7)])
async def test_annotation_overflow_preserves_all_canonical_words(ingress, body, count):
    from utils.platform_content import canonical_platform_words
    host, bridge, source, scheduled, send = ingress
    attachments = [{"type": "audio", "transcript": str(i) * 2000} for i in range(count)]
    result = await send(text=body, attachments=attachments)
    assert result["accepted"], result
    from config.prompts.prompts_platform_input import PLATFORM_CONTENT_COMPACT_NOTE
    item = await _latest_item(host, bridge)
    expected = "\n".join(filter(None, [body, *(a["transcript"] for a in attachments)]))
    assert canonical_platform_words([item["content"]]) == expected
    compact = expected + "\n" + PLATFORM_CONTENT_COMPACT_NOTE
    assert item["text"] == (compact if len(compact) <= settings.PLATFORM_CORE_MAX_TEXT_CHARS else expected)
    assert len(item["text"]) <= settings.PLATFORM_CORE_MAX_TEXT_CHARS
    scheduled.assert_called_once()


@pytest.mark.parametrize("kind", ["body", "speech"])
async def test_oversized_input_gets_one_authorized_reply_without_storing_body(ingress, kind):
    from config.prompts.prompts_platform_input import get_platform_input_too_long_reply
    from utils.language_utils import get_global_language_full
    host, bridge, source, scheduled, send = ingress
    payload = ({"text": "x" * (settings.MESSENGER_INBOUND_MAX_CHARS + 1)} if kind == "body" else
               {"attachments": [{"type": "audio", "transcript": "t" * 2000} for _ in range(8)]})
    for _ in range(2):
        result = await send(**payload)
        assert not result["accepted"] and result["reply_queued"], result
    assert not scheduled.called
    assert await host.ledger.run(lambda c: c.execute("SELECT COUNT(*) FROM channel_messages WHERE direction = 'in'").fetchone()[0]) == 0
    rows = await host.ledger.run(lambda c: c.execute("SELECT payload_json FROM channel_outbox").fetchall())
    assert len(rows) == 1
    assert json.loads(rows[0][0])["text"] == get_platform_input_too_long_reply(get_global_language_full())


@pytest.mark.parametrize("chat_type", ["group", "dm"])
async def test_oversized_input_cannot_reply_to_disabled_channel(ingress, chat_type):
    host, bridge, source, scheduled, send = ingress
    await bridge.set_channel_policy(platform=source.platform, external_chat_id="g", chat_type=chat_type,
                                    authorized=False, lanlan_name="Cat")
    result = await send(chat_type=chat_type, text="x" * 4001)
    assert result["reason"] == ("unauthorized_group" if chat_type == "group" else "channel_disabled")
    assert not scheduled.called
    assert await host.ledger.run(lambda c: c.execute("SELECT COUNT(*) FROM channel_outbox").fetchone()[0]) == 0


async def test_unmentioned_oversize_group_input_does_not_bypass_response_gate(ingress):
    host, bridge, source, scheduled, send = ingress
    result = await send(text="x" * 4001, mentioned=False)
    assert not result["accepted"] and not result["reply_queued"]
    assert not scheduled.called
    assert await host.ledger.run(lambda c: c.execute("SELECT COUNT(*) FROM channel_outbox").fetchone()[0]) == 0


async def test_oversized_input_rechecks_authorization_before_queuing_reply(ingress, monkeypatch):
    host, bridge, source, scheduled, send = ingress
    original = bridge.enqueue_outbound
    async def revoked(**kwargs):
        await bridge.set_channel_policy(platform=source.platform, external_chat_id="g", chat_type="group",
                                        authorized=False, lanlan_name="Cat")
        return await original(**kwargs)
    monkeypatch.setattr(bridge, "enqueue_outbound", revoked)
    result = await send(text="x" * 4001)
    assert not result["accepted"] and not result["reply_queued"]
    assert not scheduled.called
    assert await host.ledger.run(lambda c: c.execute("SELECT COUNT(*) FROM channel_outbox").fetchone()[0]) == 0


@pytest.mark.parametrize("scope", ["conversation", "platform"])
async def test_oversize_reply_dedup_is_scoped_to_conversation(ingress, scope):
    from nekopower.host.platform_adapters import PlatformSource
    host, bridge, source, scheduled, send = ingress
    other_source = source
    second = {"external_chat_id": "g2"} if scope == "conversation" else {}
    if scope == "platform":
        other_source = PlatformSource("other_media", True)
        await bridge.bind_plugin_platform(other_source.binding_id, other_source.platform)
    payload = {"chat_type": "group", "external_chat_id": "g", "sender_id": "u",
               "external_message_id": "42", "text": "x" * 4001, "mentioned": True}
    for _ in range(2):
        for selected, changes in [(source, {}), (other_source, second)]:
            result = await bridge.handle_platform_inbound(selected, {
                **payload, "platform": selected.platform, **changes})
            assert not result["accepted"] and result["reply_queued"], result
    rows = await host.ledger.run(lambda c: c.execute(
        "SELECT plugin_id,platform,external_chat_id,chat_type,semantic_key,reply_to_message_id "
        "FROM channel_outbox").fetchall())
    assert len(rows) == 2
    assert len({row["semantic_key"] for row in rows}) == 2
    assert {(row["plugin_id"], row["platform"], row["external_chat_id"], row["chat_type"]) for row in rows} == {
        (source.binding_id, source.platform, "g", "group"),
        (other_source.binding_id, other_source.platform, second.get("external_chat_id", "g"),
         second.get("chat_type", "group")),
    }
    assert all(row["reply_to_message_id"] == "42" for row in rows)
    assert await host.ledger.run(lambda c: c.execute(
        "SELECT COUNT(*) FROM channel_messages WHERE direction='in'").fetchone()[0]) == 0
    scheduled.assert_not_called()
