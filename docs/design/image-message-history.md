# Image message history

> Status: current contract for `utils/image_history.py` and the offline
> client's history image retention, enforced by the tests listed below. See
> "2026-12-03 status" for the stripping paths added since the first version.

An offline image turn contains `image_url` blocks and a text block. Temporary
prompt text may be replaced after the reply, while later user turns still need
the original pixels. Replacing the whole message content with a string loses
those pixels immediately, even though the first request carried the image.

`utils/image_history.py` owns two pure transformations:

- `replace_history_text` replaces only the matching temporary text block. Image
  and other attachment blocks, their order, and unrelated text remain intact.
- `without_image_pixels` removes image blocks and adds a bounded attachment
  receipt. It leaves other blocks intact and is idempotent.

The streaming finalizer retains its existing identity check, so cancellation or
a concurrent history change cannot replace another turn. Message replacement
preserves metadata and rebinds resident knowledge to the replacement. Image
eviction uses the same metadata and resident-anchor contract.

Retention remains bounded to the latest two image-bearing user turns by
default. A zero retention limit removes all image pixels. Eviction records
attachment presence, not successful delivery, visual understanding, or a
generated image summary. Previous assistant descriptions are not independently
verified visual facts. No additional model call, disk storage or logging of
image bytes is introduced.

The receipt lives with the original turn and follows normal history trimming
and context clearing. Restart persistence is the responsibility of the history
store; this module does not reconstruct deleted pixels.

## 2026-12-03 status

Besides the two-turn eviction (`_evict_old_images`), the offline client now
drops history pixels through `without_image_pixels` on three more paths. All of
them keep text and the attachment receipt.

- Live screen-share frames serve only the turn they rode; the next turn keeps a
  receipt (`_strip_answered_live_frames`). The message metadata records each
  image's kind, so images the user attached keep their pixels; a turn whose
  kind mapping was lost is stripped whole if it held live frames (#3791).
- When screen consent is revoked, automatically captured images (live share and
  voice vision frames, proactive screenshots) leave history; user attachments
  stay (`discard_auto_captured_history_images`, #3791).
- Images now go to the chat model; a separate vision model configured before
  #3941 keeps receiving them, with a deprecation warning. When the chat model
  rejects an image, history images lose their pixels
  (`_drop_history_image_pixels`) so later text turns do not resend them, and
  the refusal is remembered for that chat route in this run: when no separate
  vision model is configured, later image turns to it send text with receipts
  only (#3941).

Tests for these paths: `tests/unit/test_history_image_provenance.py` and
`tests/unit/test_offline_legacy_vision_fallback.py`.

Regression checks use generated image fixtures and the real offline streaming
and request-projection code, with only provider transport replaced:

```sh
uv run --no-sync python -m pytest -q \
  tests/unit/test_image_history.py \
  tests/unit/test_offline_turn_cancellation_e2e.py \
  tests/unit/test_turn_context_request_view.py \
  tests/unit/test_proactive_vision_screenshot_staging.py \
  tests/unit/test_offline_provider_frame_publish.py \
  tests/unit/test_tool_calling.py
```
