"""Existing canvas images enter the shared vision service without screen capture."""
import asyncio
import base64
import json
import sys
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from main_routers import game_router
from main_routers.game_router import drawing_guess as game


def canvas_image():
    with Image.new("RGB", (480, 360), "white") as image, BytesIO() as output:
        image.save(output, "JPEG")
        return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii")


@pytest.mark.parametrize("field", ["session_id", "round_id", "client_round_token", "phase",
                                    "lanlan_name", "_sdk_route_instance_id"])
def test_each_round_identity_change_retires_vision_scope(field):
    session = {"session_id": "s", "round_id": "r", "lanlan_name": "YUI"}
    current = game._drawing_vision_scope(session)
    assert current()
    session[field] = "changed"
    assert not current()


@pytest.fixture
def shared_service(monkeypatch):
    calls = []
    from utils import config_manager, llm_client

    async def config(_slot):
        return {}

    async def forbid_direct_model(**kwargs):
        raise AssertionError("integration tests must not call a remote model")

    monkeypatch.setattr(config_manager, "get_config_manager", lambda: SimpleNamespace(aget_model_api_config=config))
    monkeypatch.setattr(llm_client, "create_chat_llm_async", forbid_direct_model)

    async def analyze(**kwargs):
        calls.append(kwargs)
        return json.dumps({"guess_id": "banana", "confidence": .9, "short_line": "A banana?", "issues": []})

    monkeypatch.setitem(sys.modules, "utils.game_vision", SimpleNamespace(analyze_game_vision=analyze))
    monkeypatch.setattr(game_router, "_get_character_info", lambda name: {
        "lanlan_name": name, "master_name": "player", "character_prompt": "A warm companion.",
    })
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("review", [False, True])
async def test_existing_canvas_and_game_prompts_use_one_shared_request(shared_service, review):
    session = {"session_id": "vision-integration", "round_id": "round-1", "ai_word_id": "banana",
               "user_word_id": "apple", "ai_guess_attempts": 1, "game_chat_history": []}
    request = dict(session=session, locale="en", character_name="YUI", image_data_url=canvas_image())
    result = await (game._review_ai_drawing(**request) if review else
                    game._generate_vision_guess(**request, user_hint="yellow"))
    assert len(shared_service) == 1, "game bypassed the shared image channel"
    call = shared_service[0]
    assert len(call["attachments"]) == 1
    assert call["attachments"][0]["type"] == "image"
    assert call["attachments"][0]["image_data_url"].startswith("data:image/jpeg;base64,")
    assert "region" not in call and "source" not in call
    text = call["text"]
    if not review:
        text = text.removeprefix(game.DRAWING_GUESS_CONTEXT_BEGIN).removesuffix(game.DRAWING_GUESS_CONTEXT_END).strip()
    payload = json.loads(text)
    assert len(payload["candidates"]) == game.VISION_GUESS_MAX_CANDIDATES
    assert "answer_id" not in payload and "answer_label" not in payload
    assert call["max_completion_tokens"] == (260 if review else 420)
    assert call["timeout"] == (24 if review else 300)
    assert call["is_current"]()
    session["round_id"] = "round-2"
    assert not call["is_current"]()
    assert result["accepted"] if review else result["word"].id == "banana"


@pytest.mark.asyncio
@pytest.mark.parametrize("review", [False, True])
async def test_cancel_from_shared_channel_is_not_swallowed(monkeypatch, shared_service, review):
    async def cancel(**kwargs):
        raise asyncio.CancelledError

    sys.modules["utils.game_vision"].analyze_game_vision = cancel
    request = dict(session={"session_id": "cancel", "round_id": "r"}, locale="en",
                   lanlan_name="YUI", image_data_url=canvas_image())
    with pytest.raises(asyncio.CancelledError):
        await (game._review_ai_drawing(**request) if review else
               game._generate_vision_guess(**request, user_hint=""))


@pytest.mark.asyncio
@pytest.mark.parametrize("review", [False, True])
async def test_stale_shared_channel_does_not_become_a_game_result(monkeypatch, shared_service, review):
    async def stale(**kwargs):
        raise ValueError("route_inactive")

    sys.modules["utils.game_vision"].analyze_game_vision = stale
    request = dict(session={"session_id": "stale", "round_id": "r"}, locale="en",
                   lanlan_name="YUI", image_data_url=canvas_image())
    with pytest.raises(asyncio.CancelledError):
        await (game._review_ai_drawing(**request) if review else
               game._generate_vision_guess(**request, user_hint=""))


@pytest.mark.asyncio
async def test_guess_snapshot_keeps_original_round_fence(monkeypatch, shared_service):
    session = {"session_id": "snapshot", "round_id": "r1", "phase": "ai_guessing",
               "user_word_id": "apple", "game_chat_history": []}

    async def retire(**kwargs):
        assert kwargs["is_current"]()
        session["round_id"] = "r2"
        assert not kwargs["is_current"](), "copied prompt state hid the retired original round"
        raise ValueError("route_inactive")

    async def forbid_fallback(**kwargs):
        pytest.fail("retired vision must not start a text-model fallback")

    sys.modules["utils.game_vision"].analyze_game_vision = retire
    monkeypatch.setattr(game, "_generate_text_context_guess", forbid_fallback)
    with pytest.raises(asyncio.CancelledError):
        await game._run_drawing_guess_vision_turn(session=session, locale="en", character_name="YUI",
                                                 image_data_url=canvas_image(), user_hint="")
    assert "ai_score" not in session and "ai_guess_attempts" not in session


@pytest.mark.asyncio
@pytest.mark.parametrize("review", [False, True])
@pytest.mark.parametrize("action", ["cancel", "replace"])
async def test_real_service_cancellation_keeps_slot_until_provider_settles(monkeypatch, review, action):
    from utils import game_vision as service

    started, finish, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    session = {"character_name": "YUI", "session_id": "owned", "round_id": "r1",
               "ai_word_id": "banana", "phase": "user_guessing" if review else "ai_guessing"}
    monkeypatch.setattr(game, "_drawing_guess_sessions", {game._session_key("YUI", "owned"): session})
    monkeypatch.setattr(game_router, "_get_character_info", lambda name: {"character_name": name})

    async def config(slot):
        assert slot in ("conversation", "vision")
        return {"model": "test-vision"}

    class LLM:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def ainvoke(self, messages):
            started.set()
            try:
                await finish.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await finish.wait()
            return SimpleNamespace(content='{"guess_id":"banana","confidence":1}')

    async def create(**kwargs):
        assert kwargs["max_retries"] == 0
        return LLM()

    monkeypatch.setattr(service, "get_config_manager", lambda: SimpleNamespace(aget_model_api_config=config))
    monkeypatch.setattr(service, "create_chat_llm_async", create)
    assert not service._active_analyses
    request = dict(session=session, locale="en", character_name="YUI", image_data_url=canvas_image())
    task = asyncio.create_task(game._review_ai_drawing(**request) if review else
                               game._generate_vision_guess(**request, user_hint=""))
    try:
        await asyncio.wait_for(started.wait(), 2)
        if action == "cancel":
            task.cancel()
        else:
            game._drawing_guess_sessions[game._session_key("YUI", "owned")] = dict(session)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
        await asyncio.wait_for(cancelled.wait(), 2)
        assert len(service._active_analyses) == 1
    finally:
        finish.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.gather(*list(service._active_analyses), return_exceptions=True)
        await asyncio.sleep(0)
    assert not service._active_analyses


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("review", [False, True])
async def test_shared_service_is_the_only_image_normalization_layer(monkeypatch, review):
    from utils import game_vision as service

    # Hidden blue RGB under full transparency must become white, not blue.
    with Image.new("RGBA", (2048, 1024), (0, 0, 255, 0)) as picture, BytesIO() as output:
        picture.save(output, "PNG")
        original = "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")
    supplied, model_inputs, encodings = [], [], []
    analyze = service.analyze_game_vision
    save = Image.Image.save

    async def observe_service(**kwargs):
        supplied.append(kwargs["attachments"][0]["image_data_url"])
        return await analyze(**kwargs)

    async def invoke(**kwargs):
        model_inputs.append(kwargs["attachments"][0]["image_data_url"])
        return '{"guess_id":"banana","confidence":1,"issues":[]}'

    def observe_encoding(picture, output, format=None, **kwargs):
        encodings.append(format)
        return save(picture, output, format=format, **kwargs)

    monkeypatch.setattr(game_router, "_get_character_info", lambda name: {"character_name": name})
    monkeypatch.setattr(service, "analyze_game_vision", observe_service)
    monkeypatch.setattr(service, "_invoke", invoke)
    monkeypatch.setattr(Image.Image, "save", observe_encoding)
    request = dict(session={"session_id": "single-image-pass", "ai_word_id": "banana"},
                   locale="en", lanlan_name="YUI", image_data_url=original)
    result = await (game._review_ai_drawing(**request) if review else
                    game._generate_vision_guess(**request, user_hint=""))

    assert result["accepted"] if review else result["word"].id == "banana"
    assert supplied == [original], "the game rewrote the original image before the shared service"
    assert encodings == ["JPEG"], "the image was compressed more than once"
    assert len(model_inputs) == 1
    with Image.open(BytesIO(base64.b64decode(model_inputs[0].split(",", 1)[1]))) as prepared:
        assert prepared.format == "JPEG"
        assert prepared.size == (1280, 640)
        assert prepared.getpixel((0, 0)) == (255, 255, 255)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("review", [False, True])
@pytest.mark.parametrize("invalid", ["base64", "mime", "dimensions", "pixels", "animated"])
async def test_shared_image_validation_rejects_original_input_before_model(monkeypatch, review, invalid):
    from utils import game_vision as service

    if invalid == "base64":
        original = "data:image/png;base64,invalid!"
    else:
        size = {"dimensions": (4097, 1), "pixels": (2049, 2048)}.get(invalid, (8, 8))
        with Image.new("RGB", size, "red") as first, Image.new("RGB", size, "blue") as second, BytesIO() as output:
            options = {"save_all": True, "append_images": [second], "duration": 100} if invalid == "animated" else {}
            first.save(output, "PNG", **options)
            mime = "jpeg" if invalid == "mime" else "png"
            original = f"data:image/{mime};base64," + base64.b64encode(output.getvalue()).decode("ascii")

    model_calls = []

    async def forbid_model(**kwargs):
        model_calls.append(kwargs)
        pytest.fail("the shared service accepted invalid original image bytes")

    monkeypatch.setattr(game_router, "_get_character_info", lambda name: {"character_name": name})
    monkeypatch.setattr(service, "_invoke", forbid_model)
    request = dict(session={"session_id": "invalid-original", "ai_word_id": "banana"},
                   locale="en", lanlan_name="YUI", image_data_url=original)
    result = await (game._review_ai_drawing(**request) if review else
                    game._generate_vision_guess(**request, user_hint=""))

    if review:
        assert result["available"] is False
        assert result["reason"] == "invalid_image"
    else:
        assert result is None
    assert not model_calls
