"""Frontend pins for the turn-keyed independent-ASR preview bubble.

Codex P2 (second dispatcher boundary): ``TranscriptDispatcher.submit()`` only
queues the final on its own worker task while ``_handle_independent_asr_final``
goes on to activate the pending turn, so a previous turn's ``on_final`` can
reach Core *after* the next turn already streamed partials. Both frontend
removal paths used to drop the singleton preview unconditionally, erasing the
new turn's bubble. Previews now carry ``asr_turn_id`` and the clear path is
keyed by it; the identity-free ``user_transcript`` path stays unconditional and
is repaired backend-side (asr_runtime.py _restore_core_asr_preview_after_final).
"""

import shutil
import subprocess
import textwrap
from pathlib import Path
from unittest.mock import AsyncMock, call

import pytest

from tests.node_harness import run_node_script
from tests.support.websocket_source_harness import read_websocket_js, websocket_handlers


REPO_ROOT = Path(__file__).resolve().parents[2]


def _slice(source: str, start: str, end: str) -> str:
    return source.split(start, 1)[1].split(end, 1)[0]


def _preview_branch_body() -> str:
    return websocket_handlers()["user_transcript_preview"]


def test_preview_clear_is_keyed_by_asr_turn_id():
    body = _preview_branch_body()

    assert "String(response.asr_turn_id || '')" in body
    # The clear no longer removes unconditionally: it is gated on the id of
    # the bubble currently on screen.
    empty_branch = _slice(body, "if (externalPreviewText === '') {", "} else {")
    assert "displayedPreview.asrTurnId" in empty_branch
    assert "externalPreviewTurnId === displayedPreviewTurnId" in empty_branch
    # Backward compat: a missing id on either side keeps the old behaviour.
    assert "!externalPreviewTurnId || !displayedPreviewTurnId" in empty_branch
    # Non-empty partials keep stamping the bubble with their own turn id.
    else_branch = body.split("} else {", 1)[1]
    assert "S.externalAsrPreviewMessage.asrTurnId = externalPreviewTurnId;" in else_branch


@pytest.mark.asyncio
async def test_user_transcript_removal_is_repaired_backend_side():
    from main_logic.asr_client.lifecycle import VoiceTurnToken
    from main_logic.voice_turn.contracts import VoicePartialEvent
    from tests.support.asr_fakes import _Runtime

    # The identity-free final removes the current bubble. Core must re-send
    # the newer preview even after a delayed clear for the previous turn.
    assert "removeExternalAsrPreview();" in websocket_handlers()["user_transcript"]

    runtime = _Runtime()
    runtime._set_microphone_route("independent")
    runtime.websocket = AsyncMock()
    runtime.session.prepare_external_voice_turn = AsyncMock(return_value=False)
    runtime.current_speech_id = "speech-8"
    ingress = runtime._capture_ingress_token()
    token = VoiceTurnToken(ingress=ingress, turn_id=8)
    assert await runtime._prepare_core_voice_turn(token)
    old_id = f"asr-{ingress.session_epoch}-7"
    current_id = f"asr-{ingress.session_epoch}-8"

    await runtime._send_core_asr_preview(VoicePartialEvent(turn_token=token, text="new text"))
    await runtime._send_core_asr_preview_clear(old_id)
    await runtime._restore_core_asr_preview_after_final(old_id, session_epoch=ingress.session_epoch)
    await runtime._send_core_asr_preview_clear(current_id)
    await runtime._restore_core_asr_preview_after_final(old_id, session_epoch=ingress.session_epoch)

    preview = {
        "type": "user_transcript_preview", "text": "new text",
        "turn_id": "speech-8", "asr_turn_id": current_id,
    }
    sent = runtime.websocket.send_json.await_args_list
    assert sent == [
        call(preview),
        call({"type": "user_transcript_preview", "text": "", "turn_id": old_id, "asr_turn_id": old_id}),
        call(preview),
        call({"type": "user_transcript_preview", "text": "", "turn_id": current_id, "asr_turn_id": current_id}),
    ]
    assert all(type(item.args[0]["type"]) is str for item in sent)


def _run_preview_node_harness(script: str) -> subprocess.CompletedProcess[str]:
    node_path = shutil.which("node")
    if not node_path:
        pytest.skip("node is not installed; skipping preview keying harness test")
    # run_node_script writes the script to a temp file: node -e would put the
    # whole harness on the command line, which Windows refuses past 32767
    # characters and which encodes under the locale codec rather than UTF-8.
    return run_node_script(
        node_path,
        script,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_stale_clear_keeps_newer_turn_preview_harness():
    # Behavioral pin: drive the real upsert/remove helpers and the real
    # user_transcript_preview branch. A turn-7 clear arriving after turn 8
    # already rendered must be a no-op; turn 8's own clear must still remove.
    source = read_websocket_js()
    upsert_fn = "function upsertExternalAsrPreview(text) {" + _slice(
        source,
        "function upsertExternalAsrPreview(text) {",
        "function removeExternalAsrPreview()",
    )
    remove_fn = "function removeExternalAsrPreview() {" + _slice(
        source,
        "function removeExternalAsrPreview() {",
        "window.removeExternalAsrPreview = removeExternalAsrPreview;",
    )
    harness = textwrap.dedent(
        """
        function assert(cond, msg) {
          if (!cond) throw new Error('ASSERT: ' + msg);
        }

        const messages = new Map();
        const host = {
          appendMessage(msg) { messages.set(msg.id, msg); },
          updateMessage(id, patch) {
            const existing = messages.get(id);
            assert(existing, 'updateMessage on a missing bubble: ' + id);
            Object.assign(existing, patch);
          },
          removeMessage(id) { messages.delete(id); },
        };
        const window = { reactChatWindowHost: host, getCurrentTimeString: () => '00:00' };
        const S = {
          externalAsrPreviewMessage: null,
          lastVoiceUserMessage: null,
          lastVoiceUserMessageTime: 0,
        };

        __UPSERT__
        __REMOVE__

        function handlePreview(response) {
        __BRANCH__
        }

        function bubbleText() {
          const preview = S.externalAsrPreviewMessage;
          if (!preview) return null;
          const message = messages.get(preview.dataset.reactChatMessageId);
          return message ? message.blocks[0].text : null;
        }

        // Turn 7 streams, then turn 8 takes the bubble over.
        handlePreview({ text: 'old text', asr_turn_id: 'asr-1-7' });
        assert(bubbleText() === 'old text', 'turn 7 partial must render');
        handlePreview({ text: 'new text', asr_turn_id: 'asr-1-8' });
        assert(bubbleText() === 'new text', 'turn 8 partial must render');

        // The delayed turn-7 clear must NOT erase turn 8's bubble.
        handlePreview({ text: '', asr_turn_id: 'asr-1-7' });
        assert(bubbleText() === 'new text', 'stale clear erased the newer preview');
        assert(messages.size === 1, 'stale clear removed the react message');

        // Turn 8's own clear still removes it.
        handlePreview({ text: '', asr_turn_id: 'asr-1-8' });
        assert(S.externalAsrPreviewMessage === null, 'matching clear must remove');
        assert(messages.size === 0, 'matching clear must drop the react message');

        // Backward compat: an unkeyed backend keeps the unconditional path.
        handlePreview({ text: 'legacy' });
        assert(bubbleText() === 'legacy', 'unkeyed partial must render');
        handlePreview({ text: '' });
        assert(S.externalAsrPreviewMessage === null, 'unkeyed clear must remove');

        // Mixed pairing (keyed clear, unkeyed bubble) also stays unconditional.
        handlePreview({ text: 'legacy again' });
        handlePreview({ text: '', asr_turn_id: 'asr-1-9' });
        assert(S.externalAsrPreviewMessage === null, 'unkeyed bubble must still clear');

        console.log('OK');
        """
    )
    harness = (
        harness.replace("__UPSERT__", upsert_fn)
        .replace("__REMOVE__", remove_fn)
        .replace("__BRANCH__", _preview_branch_body())
    )

    result = _run_preview_node_harness(harness)

    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout
