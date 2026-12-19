# Standard Image-Generation / Editing Plugin Contract & Task-Agent Media Loop

**Status: current contract** for the media loop in section 1. The request and result shapes in section 2 are a convention for plugins: the validators exist, but N.E.K.O does not run them on a plugin's call.

This document specifies N.E.K.O.'s vendor-agnostic contract for optional image-generation / image-editing plugins and the core task-agent inline media artifact loop.

> Core runtime never hardcodes vendor image-generation APIs or adds a core settings model slot. Any image generator/editor lives in a user plugin (or external MCP/CLI tool invoked by a task agent) and plugs into the shared local artifact loop below.

## 1. End-to-End Inline Media Loop

```text
Plugin / Tool writes image into commission workdir or session outputs/
  -> Task agent inspects visual deliverable once via `read_image`
  -> Task agent calls `report(status="ready", summary=..., artifacts=[...])`
     (or references safe local `![alt](path)` inside report text)
  -> `nekopower/host/media_artifacts.py` validates containment + magic bytes + Pillow decode + sha256
     (and stages worktree-resident artifacts into durable `<session_outputs>/.report_media/` before worktree cleanup)
  -> `nekopower/host/reports.py` attaches `media_artifacts`, per-report `report_id`, and `output_hint` to outbox `task_result`
  -> `app/main_server/character_runtime.py` re-validates bytes + sha256 off the event loop,
     registers opaque ID in bounded LRU+TTL store (`main_routers/agent_media_router.py`)
  -> `mgr.render_chat_blocks(...)` sends `chat_blocks` with `/api/agent/media/{artifact_id}`
  -> `frontend/app-shell/src/chat/app-chat-adapter.ts` renders once (full & compact, skipping Electron Pet window,
     deduplicated per report by `task-media:<task_id>:<report_id>`) via `MessageImageBlock`
  -> Companion callback receives `output_hint` ONLY when inline rendering succeeded
```

## 2. Standard Image-Gen / Image-Edit Plugin Contract

A plugin that generates or edits images offers a [`@plugin_entry`](/plugins/entries) with these parameters and this result, so that a task agent can pass its picture on to the chat. The shapes are written down as code in `validate_image_gen_request` and `validate_image_gen_result` in `nekopower/host/media_artifacts.py`. That module is host-internal: plugins do not import it.

### Request Schema

| Field | Type | Required | Rules |
| --- | --- | --- | --- |
| `mode` | `"generate" \| "edit"` | Yes | Selects creation from scratch (`generate`, optional style/subject references) or targeted modification (`edit`, requires at least one reference image). |
| `prompt` | `string` | Yes | Non-empty natural-language generation or editing instruction. |
| `referenced_image_paths` | `string[]` | Conditional | Explicit local image paths. Mutually exclusive with `num_last_images_to_include`. At most `IMAGE_GEN_MAX_REFERENCE_IMAGES` (5) paths. Every path must resolve strictly inside approved workspace/outputs roots. |
| `num_last_images_to_include` | `integer` | Conditional | Include the last *N* images from recent session context (`1..5`). Mutually exclusive with `referenced_image_paths`. Booleans and non-positive values are rejected. |
| `output_path` | `string` | No | Preferred output path inside the session `outputs/` directory or workspace. A plugin does not know these folders, so it may make the parameter required, as the example below does. |
| `size` | `string` | No | Optional provider-supported resolution hint (for example `"1024x1024"`). |
| `aspect_ratio` | `string` | No | Optional aspect ratio hint (for example `"16:9"`, `"1:1"`). |
| `background` | `"auto" \| "opaque" \| "transparent"` | No | Defaults to `"auto"`. |

### Result Schema

| Field | Type | Required | Rules |
| --- | --- | --- | --- |
| `output_path` | `string` | Yes | Local path to the saved raster image inside approved workspace/`outputs/` roots. |
| `output_hint` | `string` | No | Companion-facing hint. Suggested text (`MEDIA_ARTIFACTS_OUTPUT_HINT`): *"The generated image(s) have already been displayed inline to the user; do not repeat raw local file paths or paste duplicate image links."* A plugin leaves it out: when it returns, nothing has been shown yet. The host adds the suggested text once the image is in the chat. |
| `mime` | `string` | No | One of `image/png`, `image/jpeg`, `image/webp`, `image/gif`. |
| `width` / `height` | `integer` | No | Positive pixel dimensions (used by `MessageImageBlock` to preserve layout aspect ratio). |
| `alt` | `string` | No | Short accessible description (capped at 200 characters). |

A plugin returns these fields as a plain dict and lists the ones the task agent must read:

```python
from pathlib import Path

from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry


@neko_plugin
class SketchPlugin(NekoPluginBase):
    @plugin_entry(
        id="generate_image",
        description="Create an image from a description and save it at output_path.",
        llm_result_fields=["output_path", "alt"],
        timeout=120,
    )
    async def generate_image(self, mode: str, prompt: str, output_path: str, **_):
        if mode != "generate":
            return Err(SdkError("only mode='generate' is supported"))
        target = Path(output_path)
        await self._render(prompt, target)  # your generator writes a PNG here
        return Ok({
            "output_path": str(target),
            "mime": "image/png",
            "alt": prompt[:200],
        })
```

Write to the `output_path` the caller gave. A file anywhere else, for example in the plugin's own data folder, is outside the approved roots and is not shown. Declare `system.fs:write`, because that path is outside the plugin's own folders, and whatever the generator itself needs ([permissions](/plugins/permissions)).

`build_image_gen_result(...)` in the same module verifies a written file and builds the result. It is for host adapters only.

## 3. Security & Resource Limits

Configured in `config/nekopower_settings.py`:

- **Containment**: Candidate paths are resolved with `Path.resolve(strict=True)` (normalizing `..` segments and following symlinks) and accepted only when the final realpath is a regular file strictly inside approved task-agent roots (session `outputs/` or commission `workdir`). Any path escaping approved roots via parent traversal (`..`) or symlinks, as well as symlink loops, filesystem/drive roots, UNC escapes, alternate data streams (`file.png:stream`), and non-regular files, is rejected.
- **Binary validation**: Magic-byte sniffing allows only `image/png`, `image/jpeg`, `image/webp`, and `image/gif` (rejecting non-raster formats such as SVG, HTML, scripts, and plain text), corroborated by Pillow container verification (`verify()`), primary-frame raster decode (`load()`), and byte/pixel/animation-frame ceilings.
- **Ceilings**:
  - `TASK_AGENT_MEDIA_ARTIFACT_MAX_BYTES` = 10 MiB per artifact
  - `TASK_AGENT_MEDIA_ARTIFACT_MAX_COUNT` = 4 artifacts per report
  - `TASK_AGENT_MEDIA_ARTIFACT_MAX_PIXELS` = 16,777,216 pixels (16 MP; total `frames * width * height` for animations)
  - `TASK_AGENT_MEDIA_ARTIFACT_MAX_ANIMATION_FRAMES` = 300 frames
  - `TASK_AGENT_MEDIA_STORE_MAX_BYTES` = 64 MiB total in-memory store ceiling (LRU eviction)
  - `TASK_AGENT_MEDIA_STORE_TTL_SECONDS` = 3600 s per entry
  - `IMAGE_GEN_MAX_REFERENCE_IMAGES` = 5 reference images
- **TOCTOU & Origin Integrity**: The main server accepts `media_artifacts` only from `event_type == "task_result"` on `channel == "task_agent"`, re-reads each file off the event loop via `asyncio.to_thread`, verifies an exact `sha256` match against the host digest, and serves bytes exclusively from memory at `GET /api/agent/media/{artifact_id}` with `X-Content-Type-Options: nosniff` and `Cache-Control: private, max-age=300`.
