"""The first text attempt can be superseded before it yields a chunk."""

from types import SimpleNamespace

import pytest

from main_logic.proactive_chat import contracts, generation
from main_logic.proactive_chat.attention import Opportunity, ProactiveDispatch
from main_logic.role_runtime import composition, runtime
from main_logic.session_state import SessionStateMachine


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled, interrupted", [(True, True), (True, False), (False, True)])
async def test_text_retry_rechecks_the_original_opening(monkeypatch, enabled, interrupted):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1" if enabled else "0")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    mgr = SimpleNamespace(
        lanlan_name="Yui", character_basic_config={"Yui": {"_reserved": {"character_uid": "a" * 32}}},
        state=SessionStateMachine("Yui"), last_user_engagement_time=None, last_user_message_time=None,
        current_speech_id="s", is_active=False,
    )
    opening = Opportunity.capture(mgr)
    dispatch = ProactiveDispatch(opening.owner.kernel.role_id, opening.current) if opening else None
    assert (dispatch is not None) is enabled

    async def synthetic_stream(*, before_cache_retry, **kwargs):
        # No first chunk yet. The speech claim alone still looks current.
        if interrupted:
            runtime.interrupt(mgr)
        if not enabled:
            assert before_cache_retry is None
        retry = before_cache_retry is None or await before_cache_retry()
        return generation.Phase2Generation(result=contracts.ProactiveChatResult(body={"retry": retry}))

    monkeypatch.setattr(generation, "should_use_messenger_proactive", lambda *args, **kwargs: False)
    monkeypatch.setattr(generation, "_generate_phase2_stream", synthetic_stream)
    try:
        output = await generation._run_phase2_generation(
            dispatch=dispatch, round_is_current=lambda: True, mgr=mgr, proactive_sid="s",
            model_config=SimpleNamespace(conversation_model="synthetic", vision_model="", image_choice=None),
            character_name="Yui", proactive_lang="en", master_name="Local", system_prompt="test",
            dynamic_context="", screenshot_b64=None, focus_thinking=False, expects_source_tag=True,
            active_channels=[], selected_music_link=None, selected_meme_link=None, music_content=None,
            meme_content=None, is_playing_music=False, music_cooldown=False,
        )
        assert output.result.body["retry"] is (not enabled or not interrupted)
    finally:
        await runtime.close_all([mgr])
