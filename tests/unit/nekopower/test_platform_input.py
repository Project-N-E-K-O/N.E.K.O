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


async def test_quote_of_delivered_bot_reply_uses_scoped_delivery_id(ingress):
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
    await send(external_message_id="before-ack", quoted_message_id="bot-wire-id")
    assert (await _latest_item(host, bridge))["content"]["reference"]["status"] == "unavailable"
    ack = await bridge.ack_outbound(source.binding_id, {
        "outbox_id": out["outbox_id"], "attempt_token": out["attempt_token"],
        "status": "delivered", "external_msg_id": "bot-wire-id",
    })
    assert ack["ok"]
    await send(external_message_id="after-ack", quoted_message_id="bot-wire-id")
    quote = (await _latest_item(host, bridge))["content"]["reference"]
    assert quote["text"] == "bot reply" and quote["direction"] == "out"
    await send(external_chat_id="other", quoted_message_id="bot-wire-id")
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
    assert [sum(len(c.get("attachments", [])) for c in r["contents"]) for r in requests] == [8, 1]
    for mid in ("m1", "m2", "m3"):
        assert (await state_by_external(host.ledger, mid))["outcome"] == "replied"
    # The original mention must not authorize a later independent batch.
    assert (await send(external_message_id="m4", text="UNRELATED_LATER", mentioned=False))["accepted"]
    await _dispatch_stored(bridge, monkeypatch)
    assert len(bridge._channels.calls) == 1 and len(requests) == 2
    assert (await state_by_external(host.ledger, "m4"))["outcome"] == "silent"
