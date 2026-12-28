# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit and integration tests for task-agent media artifacts, serving, and image-gen contract."""

from __future__ import annotations

import asyncio
import collections
import hashlib
import io
import os
import shutil
import stat
import struct
import types
import zlib
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from main_logic.core.callback_render import (
    _build_callback_instruction,
    _format_voice_swap_item,
)
from main_routers import agent_media_router
from nekopower.host.ledger import Ledger
from nekopower.host.media_artifacts import (
    MEDIA_ARTIFACTS_OUTPUT_HINT,
    acollect_media_artifacts,
    aread_validated_media_artifact,
    build_image_gen_result,
    collect_media_artifacts,
    extract_markdown_local_image_links,
    is_path_within_approved_roots,
    read_validated_media_artifact,
    sniff_image_mime,
    validate_image_gen_request,
    validate_image_gen_result,
)
from nekopower.host.paths import HostPaths
from nekopower.host.reports import CHANNEL_TASK_AGENT, Reporter
from nekopower.host.task_agents.manager import TaskAgentManager
from nekopower.runtime.prompt import build_system_prompt
from nekopower.runtime.tools import tool_schemas
from nekopower.runtime.tools.base import SessionInbox, SpillStore, ToolContext
from nekopower.runtime.tools.host_tools import build_host_tools

from tests.support.cut_off_work import until_cut_off


REPO_ROOT = Path(__file__).resolve().parents[3]


def _make_image_bytes(fmt: str = "PNG", size: tuple[int, int] = (24, 16), color: tuple[int, int, int] = (40, 120, 220)) -> bytes:
    """Create a small valid raster image in memory."""
    buf = io.BytesIO()
    mode = "RGB" if fmt == "JPEG" else "RGBA"
    fill = color if mode == "RGB" else (*color, 255)
    img = Image.new(mode, size, fill)
    img.save(buf, format=fmt)
    return buf.getvalue()


def _make_animated_gif(frames: int = 5, size: tuple[int, int] = (8, 8)) -> bytes:
    """Create an animated GIF with ``frames`` frames."""
    buf = io.BytesIO()
    imgs = [Image.new("RGB", size, (i * 20 % 255, 80, 140)) for i in range(frames)]
    imgs[0].save(buf, format="GIF", save_all=True, append_images=imgs[1:], duration=40, loop=0)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Security containment & binary validation
# ---------------------------------------------------------------------------


def test_sniff_image_mime_accepts_only_raster_magic_bytes() -> None:
    """Only PNG, JPEG, WebP, and GIF magic headers are recognized."""
    assert sniff_image_mime(_make_image_bytes("PNG")) == "image/png"
    assert sniff_image_mime(_make_image_bytes("JPEG")) == "image/jpeg"
    assert sniff_image_mime(_make_image_bytes("WEBP")) == "image/webp"
    assert sniff_image_mime(_make_image_bytes("GIF")) == "image/gif"
    assert sniff_image_mime(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>") is None
    assert sniff_image_mime(b"<html><body>not an image</body></html>") is None
    assert sniff_image_mime(b"plain text file content") is None
    assert sniff_image_mime(b"short") is None


def test_containment_accepts_approved_roots_and_rejects_escapes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Containment allows files strictly inside outputs/workdir and blocks escapes."""
    outputs_dir = tmp_path / "session" / "outputs"
    work_dir = tmp_path / "session" / "work"
    outside_dir = tmp_path / "outside"
    outputs_dir.mkdir(parents=True)
    work_dir.mkdir(parents=True)
    outside_dir.mkdir(parents=True)

    valid_out = outputs_dir / "chart.png"
    valid_work = work_dir / "poster.webp"
    outside_img = outside_dir / "secret.png"
    valid_out.write_bytes(_make_image_bytes("PNG", (32, 24)))
    valid_work.write_bytes(_make_image_bytes("WEBP", (40, 20)))
    outside_img.write_bytes(_make_image_bytes("PNG", (16, 16)))

    roots = [outputs_dir, work_dir]

    # Relative path via outputs/ prefix and direct workdir filename both resolve cleanly.
    assert is_path_within_approved_roots("outputs/chart.png", roots) == valid_out.resolve()
    assert is_path_within_approved_roots("poster.webp", roots) == valid_work.resolve()
    assert is_path_within_approved_roots(valid_out, roots) == valid_out.resolve()

    # Escapes, traversal, directories, ADS, NUL, and filesystem roots are rejected.
    assert is_path_within_approved_roots(outside_img, roots) is None
    assert is_path_within_approved_roots("../outside/secret.png", roots) is None
    assert is_path_within_approved_roots("../../outside/secret.png", roots) is None
    assert is_path_within_approved_roots(outputs_dir, roots) is None
    assert is_path_within_approved_roots("chart.png:hidden_stream", roots) is None
    assert is_path_within_approved_roots("chart.png\x00.png", roots) is None
    assert is_path_within_approved_roots(str(Path(tmp_path.anchor)), [Path(tmp_path.anchor)]) is None
    assert is_path_within_approved_roots(outside_img, [Path(tmp_path.anchor)]) is None

    # Symlink escape: test real symlink when OS allows it, plus deterministic resolve simulation.
    escaped_link = work_dir / "escape.png"
    try:
        escaped_link.symlink_to(outside_img)
    except OSError:
        real_resolve = Path.resolve

        def _fake_resolve(self: Path, strict: bool = False) -> Path:
            if self.name == "escape.png":
                return outside_img.resolve(strict=True)
            return real_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", _fake_resolve)
        assert is_path_within_approved_roots(work_dir / "escape.png", roots) is None
    else:
        assert is_path_within_approved_roots(escaped_link, roots) is None


def test_collect_media_artifacts_validates_binary_caps_dedup_and_markdown(tmp_path: Path) -> None:
    """Collector enforces magic-byte/Pillow verification, byte/count caps, dedup, and safe markdown links."""
    work_dir = tmp_path / "work"
    outputs_dir = tmp_path / "outputs"
    outside_dir = tmp_path / "outside"
    work_dir.mkdir()
    outputs_dir.mkdir()
    outside_dir.mkdir()

    img_a = outputs_dir / "a.png"
    img_b = work_dir / "b.jpg"
    img_c = work_dir / "c.webp"
    img_d = work_dir / "d.gif"
    img_e = work_dir / "e.png"
    img_dup = work_dir / "dup_of_a.png"
    fake_svg = work_dir / "fake.png"
    corrupt_png = work_dir / "corrupt.png"
    outside_img = outside_dir / "leak.png"

    png_a = _make_image_bytes("PNG", (20, 10), (10, 20, 30))
    img_a.write_bytes(png_a)
    img_dup.write_bytes(png_a)  # Identical content to a.png -> deduplicated by sha256.
    img_b.write_bytes(_make_image_bytes("JPEG", (22, 12), (200, 100, 50)))
    img_c.write_bytes(_make_image_bytes("WEBP", (24, 14), (50, 200, 100)))
    img_d.write_bytes(_make_image_bytes("GIF", (26, 16), (120, 80, 200)))
    img_e.write_bytes(_make_image_bytes("PNG", (28, 18), (90, 90, 90)))
    fake_svg.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>")
    corrupt_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    outside_img.write_bytes(_make_image_bytes("PNG", (16, 16)))

    md_text = (
        f"Here is the chart ![Sales Chart](outputs/a.png), "
        f"an external link ![Ext](https://example.com/x.png), "
        f"a data URI ![Inline](data:image/png;base64,AAAA), "
        f"an escape ![Leak](<{outside_img.as_posix()}>), "
        f"and ![Photo](b.jpg)."
    )
    extracted = extract_markdown_local_image_links(md_text)
    assert [item[0] for item in extracted] == ["outputs/a.png", outside_img.as_posix(), "b.jpg"]

    collected = collect_media_artifacts(
        explicit_paths=[
            {"path": "outputs/a.png", "alt": "Primary chart"},
            "dup_of_a.png",
            "fake.png",
            "corrupt.png",
            str(outside_img),
            "c.webp",
            "d.gif",
            "e.png",
        ],
        text=md_text,
        allowed_roots=[outputs_dir, work_dir],
        max_count=4,
    )

    assert len(collected.artifacts) == 4
    assert [a.filename for a in collected.artifacts] == ["a.png", "c.webp", "d.gif", "e.png"]
    assert collected.artifacts[0].alt == "Primary chart"
    assert collected.artifacts[0].mime == "image/png"
    assert collected.artifacts[0].width == 20 and collected.artifacts[0].height == 10
    assert collected.artifacts[0].sha256 == hashlib.sha256(png_a).hexdigest()
    assert collected.output_hint == MEDIA_ARTIFACTS_OUTPUT_HINT

    assert ("fake.png", "unsupported_mime") in collected.rejected
    assert ("corrupt.png", "corrupt_image") in collected.rejected
    assert (str(outside_img), "outside_approved_roots") in collected.rejected
    assert ("b.jpg", "max_count_exceeded") in collected.rejected


def test_collect_rejects_oversized_pixel_bomb_and_excess_animation_frames(tmp_path: Path) -> None:
    """Size cap, pixel-area cap, and animation frame cap reject unsafe files."""
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    normal = work_dir / "normal.png"
    normal.write_bytes(_make_image_bytes("PNG", (64, 64)))
    gif = work_dir / "anim.gif"
    gif.write_bytes(_make_animated_gif(frames=6))

    too_big = collect_media_artifacts(
        explicit_paths=["normal.png"],
        allowed_roots=[work_dir],
        max_bytes=64,
    )
    assert too_big.artifacts == ()
    assert too_big.rejected == (("normal.png", "too_large"),)

    too_many_pixels = collect_media_artifacts(
        explicit_paths=["normal.png"],
        allowed_roots=[work_dir],
        max_pixels=100,
    )
    assert too_many_pixels.artifacts == ()
    assert too_many_pixels.rejected == (("normal.png", "dimensions_exceeded"),)

    too_many_frames = collect_media_artifacts(
        explicit_paths=["anim.gif"],
        allowed_roots=[work_dir],
        max_animation_frames=3,
    )
    assert too_many_frames.artifacts == ()
    assert too_many_frames.rejected == (("anim.gif", "too_many_frames"),)

    # Multi-frame animation fits per-canvas pixels (10*10=100 <= 250) and frame cap (4 <= 10),
    # but exceeds total animated frame-pixel budget (4 * 100 = 400 > 250).
    anim_budget = work_dir / "anim_budget.gif"
    anim_budget.write_bytes(_make_animated_gif(frames=4, size=(10, 10)))
    over_total_anim_pixels = collect_media_artifacts(
        explicit_paths=["anim_budget.gif"],
        allowed_roots=[work_dir],
        max_pixels=250,
        max_animation_frames=10,
    )
    assert over_total_anim_pixels.artifacts == ()
    assert over_total_anim_pixels.rejected == (("anim_budget.gif", "dimensions_exceeded"),)

    within_total_anim_pixels = collect_media_artifacts(
        explicit_paths=["anim_budget.gif"],
        allowed_roots=[work_dir],
        max_pixels=400,
        max_animation_frames=10,
    )
    assert [a.filename for a in within_total_anim_pixels.artifacts] == ["anim_budget.gif"]


def _make_png_dimension_bomb(width: int = 14_000, height: int = 14_000) -> bytes:
    """Build a minimal valid-CRC PNG header declaring huge dimensions that trip Pillow DecompressionBombError."""
    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IEND", b"")


def test_collect_and_read_catch_pillow_decompression_bomb_error_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 16,000x16,000 PNG header raising Pillow DecompressionBombError is rejected cleanly without crashing."""
    # Isolate against other tests in the same xdist worker that mutate global PIL Image.MAX_IMAGE_PIXELS
    # (for example cards.py raising it to 100_000_000, whose 2x error threshold is 200_000_000).
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 89_478_485)
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    bomb_bytes = _make_png_dimension_bomb(16_000, 16_000)
    assert len(bomb_bytes) < 128

    # Confirm the fixture genuinely triggers Pillow's DecompressionBombError before testing our handler.
    with pytest.raises(Image.DecompressionBombError):
        Image.open(io.BytesIO(bomb_bytes))

    bomb_path = work_dir / "bomb.png"
    bomb_path.write_bytes(bomb_bytes)
    good_path = work_dir / "good.png"
    good_path.write_bytes(_make_image_bytes("PNG", (24, 16)))

    collected = collect_media_artifacts(
        explicit_paths=["bomb.png", "good.png"],
        allowed_roots=[work_dir],
    )
    assert [a.filename for a in collected.artifacts] == ["good.png"]
    assert dict(collected.rejected)["bomb.png"] == "dimensions_exceeded"

    forged_entry = {
        "path": str(bomb_path.resolve()),
        "mime": "image/png",
        "filename": "bomb.png",
        "alt": "bomb",
        "size_bytes": len(bomb_bytes),
        "sha256": hashlib.sha256(bomb_bytes).hexdigest(),
        "width": 16_000,
        "height": 16_000,
    }
    assert read_validated_media_artifact(forged_entry, allowed_roots=[work_dir]) is None


@pytest.mark.asyncio
async def test_async_collect_and_toctou_sha256_verification(tmp_path: Path) -> None:
    """Async collector runs off-thread and receiver re-validation blocks TOCTOU swaps."""
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    img = work_dir / "chart.png"
    original = _make_image_bytes("PNG", (30, 20), (10, 150, 200))
    img.write_bytes(original)

    collected = await acollect_media_artifacts(
        explicit_paths=["chart.png"],
        allowed_roots=[work_dir],
    )
    assert len(collected.artifacts) == 1
    entry = collected.to_payload_list()[0]

    loaded = await aread_validated_media_artifact(entry, allowed_roots=[work_dir])
    assert loaded is not None
    raw_bytes, artifact = loaded
    assert raw_bytes == original
    assert artifact.mime == "image/png"

    # Tamper with file bytes on disk (TOCTOU swap) -> sha256 check rejects it.
    img.write_bytes(_make_image_bytes("PNG", (30, 20), (255, 0, 0)))
    assert read_validated_media_artifact(entry, allowed_roots=[work_dir]) is None


# ---------------------------------------------------------------------------
# Standard Image-Gen / Image-Edit Plugin Contract
# ---------------------------------------------------------------------------


def test_image_gen_plugin_contract_validation(tmp_path: Path) -> None:
    """Contract validator enforces mode, mutual exclusivity, max 5 refs, containment, and result shape."""
    work_dir = tmp_path / "work"
    outside_dir = tmp_path / "outside"
    work_dir.mkdir()
    outside_dir.mkdir()

    ref_paths: list[str] = []
    for idx in range(6):
        p = work_dir / f"ref_{idx}.png"
        p.write_bytes(_make_image_bytes("PNG", (16, 16), (idx * 30, 100, 180)))
        ref_paths.append(str(p))

    outside_ref = outside_dir / "secret.png"
    outside_ref.write_bytes(_make_image_bytes("PNG"))

    # Valid generate (no refs) and edit (up to 5 refs or num_last_images_to_include).
    gen_req = validate_image_gen_request({"mode": "generate", "prompt": "a cozy watercolor cat"})
    assert gen_req.mode == "generate" and gen_req.background == "auto"

    edit_refs = validate_image_gen_request(
        {"mode": "edit", "prompt": "add soft sunset lighting", "referenced_image_paths": ref_paths[:5]},
        allowed_roots=[work_dir],
    )
    assert len(edit_refs.referenced_image_paths) == 5

    edit_last = validate_image_gen_request(
        {"mode": "edit", "prompt": "make background transparent", "num_last_images_to_include": 2, "background": "transparent"},
    )
    assert edit_last.num_last_images_to_include == 2 and edit_last.background == "transparent"

    # Mutually exclusive selectors rejected.
    with pytest.raises(ValueError, match="mutually exclusive"):
        validate_image_gen_request(
            {
                "mode": "edit",
                "prompt": "recolor",
                "referenced_image_paths": [ref_paths[0]],
                "num_last_images_to_include": 1,
            }
        )

    # Max 5 reference images enforced for both selectors.
    with pytest.raises(ValueError, match="at most 5"):
        validate_image_gen_request(
            {"mode": "edit", "prompt": "merge", "referenced_image_paths": ref_paths},
            allowed_roots=[work_dir],
        )
    with pytest.raises(ValueError, match="between 1 and 5"):
        validate_image_gen_request({"mode": "edit", "prompt": "edit", "num_last_images_to_include": 6})
    with pytest.raises(ValueError, match="integer"):
        validate_image_gen_request({"mode": "edit", "prompt": "edit", "num_last_images_to_include": True})

    # Edit without any reference selector rejected.
    with pytest.raises(ValueError, match="mode='edit' requires"):
        validate_image_gen_request({"mode": "edit", "prompt": "remove hat"})

    # Outside reference path rejected when allowed_roots provided.
    with pytest.raises(ValueError, match="escapes approved roots"):
        validate_image_gen_request(
            {"mode": "edit", "prompt": "edit", "referenced_image_paths": [str(outside_ref)]},
            allowed_roots=[work_dir],
        )

    # Single-use iterator for allowed_roots works across multiple referenced_image_paths.
    iter_refs = validate_image_gen_request(
        {"mode": "edit", "prompt": "combine", "referenced_image_paths": ref_paths[:2]},
        allowed_roots=iter([work_dir]),
    )
    assert len(iter_refs.referenced_image_paths) == 2

    # Non-string prompt, mode, background, and mime are rejected rather than stringified.
    with pytest.raises(ValueError, match="prompt must be a non-empty string"):
        validate_image_gen_request({"mode": "generate", "prompt": [1]})
    with pytest.raises(ValueError, match="prompt must be a non-empty string"):
        validate_image_gen_request({"mode": "generate", "prompt": 123})
    with pytest.raises(ValueError, match="mode must be"):
        validate_image_gen_request({"mode": 123, "prompt": "cat"})
    with pytest.raises(ValueError, match="background must be"):
        validate_image_gen_request({"mode": "generate", "prompt": "cat", "background": ["auto"]})
    with pytest.raises(ValueError, match="unsupported mime type"):
        validate_image_gen_result({"output_path": "outputs/out.png", "mime": ["image/png"]})

    # Output result verification and builder.
    built = build_image_gen_result(ref_paths[0], allowed_roots=[work_dir], alt="Generated cat")
    assert built.output_hint == MEDIA_ARTIFACTS_OUTPUT_HINT
    assert built.mime == "image/png" and built.width == 16 and built.height == 16
    assert built.to_dict()["output_hint"] == MEDIA_ARTIFACTS_OUTPUT_HINT

    res = validate_image_gen_result({"output_path": "outputs/out.png"})
    assert res.output_hint == MEDIA_ARTIFACTS_OUTPUT_HINT


def test_symlink_loop_malformed_file_uri_and_toctou_identity_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Symlink loops, malformed file:// URIs, and lstat/fstat TOCTOU swaps are rejected cleanly."""
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    img = work_dir / "ok.png"
    img_bytes = _make_image_bytes("PNG", (16, 16))
    img.write_bytes(img_bytes)

    # 1. Malformed file:// URI with broken IPv6 host does not crash Markdown extraction.
    links = extract_markdown_local_image_links(
        "bad ![Broken](file://[bad/a.png) and good ![Good](ok.png)"
    )
    assert links == [("ok.png", "Good")]

    # 2. Symlink loop raising RuntimeError during Path.resolve(strict=True) is caught everywhere.
    real_resolve = Path.resolve

    def _loop_resolve(self: Path, strict: bool = False) -> Path:
        if self.name == "loop.png":
            raise RuntimeError("Symlink loop from loop.png")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _loop_resolve)
    assert is_path_within_approved_roots("loop.png", [work_dir]) is None
    collected_loop = collect_media_artifacts(
        explicit_paths=["loop.png", "ok.png"],
        allowed_roots=[work_dir],
    )
    assert [a.filename for a in collected_loop.artifacts] == ["ok.png"]
    assert ("loop.png", "outside_approved_roots") in collected_loop.rejected
    assert (
        read_validated_media_artifact(
            {
                "path": str(work_dir / "loop.png"),
                "mime": "image/png",
                "sha256": hashlib.sha256(img_bytes).hexdigest(),
            }
        )
        is None
    )
    monkeypatch.undo()

    # 3. TOCTOU swap between os.lstat and os.fstat (inode mismatch) is rejected cleanly.
    real_fstat = os.fstat

    def _mismatched_fstat(fd: int) -> Any:
        st = real_fstat(fd)
        return types.SimpleNamespace(
            st_mode=st.st_mode,
            st_dev=st.st_dev,
            st_ino=(st.st_ino + 1) if st.st_ino else 999_999,
            st_size=st.st_size,
            st_mtime_ns=st.st_mtime_ns,
        )

    monkeypatch.setattr(os, "fstat", _mismatched_fstat)
    swapped = collect_media_artifacts(explicit_paths=["ok.png"], allowed_roots=[work_dir])
    assert swapped.artifacts == ()
    assert swapped.rejected == (("ok.png", "identity_mismatch"),)
    monkeypatch.undo()

    # 4. POSIX-safe symlink race & FIFO non-blocking open checks directly on _read_regular_file_bounded.
    from nekopower.host.media_artifacts import _read_regular_file_bounded

    real_lstat = os.lstat

    def _symlink_lstat(target: Any, *args: Any, **kwargs: Any) -> Any:
        st = real_lstat(target, *args, **kwargs)
        return types.SimpleNamespace(
            st_mode=(st.st_mode & ~stat.S_IFMT(st.st_mode)) | stat.S_IFLNK,
            st_dev=st.st_dev,
            st_ino=st.st_ino,
            st_size=st.st_size,
            st_mtime_ns=st.st_mtime_ns,
        )

    monkeypatch.setattr(os, "lstat", _symlink_lstat)
    data, err = _read_regular_file_bounded(img, max_bytes=1024 * 1024)
    assert data is None and err == "not_regular_file"
    monkeypatch.undo()

    # 5. _read_regular_file_bounded passes O_NONBLOCK (when supported) and rejects post-open FIFOs.
    seen_flags: list[int] = []
    real_open = os.open

    def _spy_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        seen_flags.append(flags)
        return real_open(path, flags, *args, **kwargs)

    def _fifo_fstat(fd: int) -> Any:
        st = real_fstat(fd)
        return types.SimpleNamespace(
            st_mode=(st.st_mode & ~stat.S_IFMT(st.st_mode)) | stat.S_IFIFO,
            st_dev=st.st_dev,
            st_ino=st.st_ino,
            st_size=st.st_size,
            st_mtime_ns=st.st_mtime_ns,
        )

    monkeypatch.setattr(os, "open", _spy_open)
    monkeypatch.setattr(os, "fstat", _fifo_fstat)
    fifo_data, fifo_err = _read_regular_file_bounded(img, max_bytes=1024 * 1024)
    assert fifo_data is None and fifo_err == "not_regular_file"
    assert seen_flags, "expected os.open to be invoked"
    expected_nonblock = getattr(os, "O_NONBLOCK", 0)
    assert (seen_flags[0] & expected_nonblock) == expected_nonblock


def test_staging_refuses_symlinked_or_unanchored_report_media_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Staging refuses symlinked .report_media dirs and stage_dir paths outside stage_root, and ephemeral_roots never expands reads."""
    worktree_dir = tmp_path / "wt"
    outputs_dir = tmp_path / "session" / "outputs"
    outside_dir = tmp_path / "outside"
    worktree_dir.mkdir()
    outputs_dir.mkdir(parents=True)
    outside_dir.mkdir()

    wt_img = worktree_dir / "diagram.png"
    wt_img.write_bytes(_make_image_bytes("PNG", (24, 24), (10, 200, 120)))

    # 0. ephemeral_roots is staging classification only and must NEVER authorize reads outside allowed_roots.
    unauth_ephemeral = collect_media_artifacts(
        explicit_paths=[str(wt_img)],
        allowed_roots=[outputs_dir],
        ephemeral_roots=[worktree_dir],
        stage_root=outputs_dir,
    )
    assert unauth_ephemeral.artifacts == ()
    assert unauth_ephemeral.rejected == ((str(wt_img), "outside_approved_roots"),)

    # 1. Explicit stage_dir outside stage_root is refused without touching outside_dir.
    escaped_stage = collect_media_artifacts(
        explicit_paths=[str(wt_img)],
        allowed_roots=[outputs_dir, worktree_dir],
        ephemeral_roots=[worktree_dir],
        stage_dir=outside_dir / ".report_media",
        stage_root=outputs_dir,
    )
    assert escaped_stage.artifacts == ()
    assert escaped_stage.rejected == ((str(wt_img), "stage_failed"),)
    assert list(outside_dir.iterdir()) == []

    # 2. Symlinked outputs/.report_media pointing to outside_dir is refused.
    stage_link = outputs_dir / ".report_media"
    try:
        stage_link.symlink_to(outside_dir, target_is_directory=True)
    except OSError:
        real_is_symlink = Path.is_symlink

        def _fake_is_symlink(self: Path) -> bool:
            if self.name == ".report_media":
                return True
            return real_is_symlink(self)

        monkeypatch.setattr(Path, "is_symlink", _fake_is_symlink)

    symlink_stage = collect_media_artifacts(
        explicit_paths=[str(wt_img)],
        allowed_roots=[outputs_dir, worktree_dir],
        ephemeral_roots=[worktree_dir],
        stage_dir=stage_link,
        stage_root=outputs_dir,
    )
    assert symlink_stage.artifacts == ()
    assert symlink_stage.rejected == ((str(wt_img), "stage_failed"),)
    assert list(outside_dir.iterdir()) == []


# ---------------------------------------------------------------------------
# Read-Only Agent Media Store & Route
# ---------------------------------------------------------------------------


def test_agent_media_store_and_route_lru_ttl_and_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    """GET /api/agent/media/{artifact_id} serves stored bytes with safe headers and enforces LRU/TTL."""
    now = [100.0]
    png_a = _make_image_bytes("PNG", (16, 16), (1, 2, 3))
    png_b = _make_image_bytes("PNG", (16, 16), (4, 5, 6))
    store = agent_media_router.AgentMediaStore(
        max_bytes=len(png_a) + len(png_b),
        max_item_bytes=len(png_a) + len(png_b),
        ttl_seconds=60.0,
        clock=lambda: now[0],
    )
    monkeypatch.setattr(agent_media_router, "get_agent_media_store", lambda: store)

    with pytest.raises(ValueError, match="unsupported media mime"):
        store.put(b"<svg/>", mime="image/svg+xml")

    id_a = store.put(png_a, mime="image/png", filename="a.png")
    id_b = store.put(png_b, mime="image/png", filename="b.png")

    app = FastAPI()
    app.include_router(agent_media_router.router)
    client = TestClient(app)

    resp_a = client.get(f"/api/agent/media/{id_a}")
    assert resp_a.status_code == 200
    assert resp_a.content == png_a
    assert resp_a.headers["content-type"] == "image/png"
    assert resp_a.headers["x-content-type-options"] == "nosniff"
    assert "private" in resp_a.headers["cache-control"]

    # Accessing id_a refreshed its LRU position; inserting png_c evicts id_b first.
    png_c = _make_image_bytes("PNG", (16, 16), (7, 8, 9))
    id_c = store.put(png_c, mime="image/png", filename="c.png")
    assert client.get(f"/api/agent/media/{id_b}").status_code == 404
    assert client.get(f"/api/agent/media/{id_a}").status_code == 200
    assert client.get(f"/api/agent/media/{id_c}").status_code == 200

    # Invalid IDs and expired entries return 404.
    assert client.get("/api/agent/media/short").status_code == 404
    assert client.get("/api/agent/media/bad$id$chars$12345").status_code == 404
    now[0] += 120.0
    assert client.get(f"/api/agent/media/{id_c}").status_code == 404


# ---------------------------------------------------------------------------
# End-to-End Loop: report tool -> host outbox -> character_runtime -> callback_render
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_report_tool_forwards_artifacts_only_when_provided(tmp_path: Path) -> None:
    """Built-in report tool passes optional artifacts to host and ReportEvent."""
    captured_host: list[dict[str, Any]] = []
    captured_reports: list[dict[str, Any]] = []

    class _FakeHost:
        capabilities = frozenset({"report"})

        async def call(self, session_id: str, name: str, payload: dict[str, Any]) -> dict[str, Any]:
            captured_host.append({"session_id": session_id, "name": name, "payload": payload})
            return {"ok": True}

    ctx = ToolContext(
        session_id="s-1",
        workdir=tmp_path,
        spill=SpillStore(tmp_path / "outputs"),
        host=_FakeHost(),  # type: ignore[arg-type]
        limits=None,  # type: ignore[arg-type]
        supports_images=True,
        platform="win32",
        inbox=SessionInbox(),
        jobs=None,  # type: ignore[arg-type]
        todos=None,  # type: ignore[arg-type]
        goals=None,  # type: ignore[arg-type]
        emit_report=captured_reports.append,
        top_level=True,
    )
    tools = {t.name: t for t in build_host_tools(ctx, tool_schemas())}
    report_tool = tools["report"]
    assert "artifacts" in report_tool.parameters["properties"]

    await report_tool.execute("c1", {"status": "ready", "summary": "Text only"}, None, None)
    assert "artifacts" not in captured_reports[-1]

    await report_tool.execute(
        "c2",
        {"status": "ready", "summary": "Chart ready", "artifacts": ["outputs/chart.png", "  "]},
        None,
        None,
    )
    assert captured_reports[-1]["artifacts"] == ["outputs/chart.png"]
    assert captured_host[-1]["payload"]["artifacts"] == ["outputs/chart.png"]


@pytest.mark.asyncio
async def test_end_to_end_task_agent_media_loop_and_callback_hint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end: TaskAgentManager._end -> outbox -> character_runtime -> AgentMediaStore + chat_blocks -> callback_render."""
    host_root = tmp_path / "nekopower"
    paths = HostPaths(host_root)
    ledger = Ledger(paths.ledger_db())
    await ledger.open()
    try:
        reporter = Reporter(ledger)
        work_dir = tmp_path / "work"
        session_dir = tmp_path / "session"
        outputs_dir = session_dir / "outputs"
        outside_dir = tmp_path / "outside"
        work_dir.mkdir()
        outputs_dir.mkdir(parents=True)
        outside_dir.mkdir()

        good_img = outputs_dir / "result.png"
        good_bytes = _make_image_bytes("PNG", (48, 32), (30, 144, 255))
        good_img.write_bytes(good_bytes)
        bad_outside = outside_dir / "leak.png"
        bad_outside.write_bytes(_make_image_bytes("PNG", (16, 16)))

        commission, _created = await ledger.create(
            lanlan_name="Neko",
            title="Render chart",
            dispatch_text="make a chart",
            source="dispatch",
            route="task_agent",
            workdir=str(work_dir),
            session_dir=str(session_dir),
        )
        await ledger.transition(commission.id, "working", reason="started")

        # Exercise TaskAgentManager._end directly on real Ledger + Reporter.
        manager = TaskAgentManager.__new__(TaskAgentManager)
        manager._reported = {}
        manager._ledger = ledger
        manager._reporter = reporter
        manager._paths = paths
        manager._tainted_commissions = set()
        manager._tainted_sessions = set()
        manager._looked = lambda fn, **_what: fn()
        manager._settles, manager._refusals, manager._being_put_down = {}, {}, {}

        ended = await manager._end(
            commission.id,
            "done",
            reason="the task agent reported ready",
            text="Chart finished.",
            report_artifacts=["outputs/result.png", str(bad_outside)],
            result_summary="Chart finished.",
        )
        assert ended is True

        outbox_rows = await ledger.outbox_pending()
        assert len(outbox_rows) == 1
        outbox_payload = outbox_rows[0].payload
        assert outbox_payload["channel"] == CHANNEL_TASK_AGENT
        assert len(outbox_payload["media_artifacts"]) == 1
        assert outbox_payload["media_artifacts"][0]["filename"] == "result.png"
        assert outbox_payload["output_hint"] == MEDIA_ARTIFACTS_OUTPUT_HINT

        # Feed the exact outbox task_result event through character_runtime._handle_agent_event.
        from app.main_server import character_runtime

        test_store = agent_media_router.AgentMediaStore()
        monkeypatch.setattr(agent_media_router, "get_agent_media_store", lambda: test_store)

        class _FakeMgr:
            lanlan_name = "Neko"
            master_name = "Master"
            websocket = None

            def __init__(self, render_succeeds: bool) -> None:
                self.render_succeeds = render_succeeds
                self.rendered_calls: list[dict[str, Any]] = []
                self.proactive_callbacks: list[dict[str, Any]] = []

            async def render_chat_blocks(
                self,
                blocks: list[dict[str, Any]],
                *,
                request_id: str | None = None,
                source: str = "plugin",
                source_name: str | None = None,
            ) -> bool:
                self.rendered_calls.append(
                    {
                        "blocks": blocks,
                        "request_id": request_id,
                        "source": source,
                        "source_name": source_name,
                    }
                )
                return self.render_succeeds

            def submit_proactive_callback(self, cb: dict[str, Any], **kwargs: Any) -> None:
                self.proactive_callbacks.append(cb)

        event = {"event_type": "task_result", **outbox_payload}

        # Case 1: Connected WS -> inline chat_blocks emitted + output_hint attached to callback.
        mgr_ok = _FakeMgr(render_succeeds=True)
        monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_ok if name == "Neko" else None)
        await character_runtime._handle_agent_event(event)

        assert len(mgr_ok.rendered_calls) == 1
        call = mgr_ok.rendered_calls[0]
        report_id = outbox_payload["report_id"]
        assert isinstance(report_id, str) and len(report_id) >= 16
        assert call["request_id"] == f"task-media:{commission.id}:{report_id}"
        assert call["source"] == "task_agent"
        assert call["source_name"] == "Render chart"
        assert len(call["blocks"]) == 1
        block = call["blocks"][0]
        assert block["type"] == "image"
        assert block["url"].startswith("/api/agent/media/")
        assert block["width"] == 48 and block["height"] == 32

        # Serve the minted URL through agent_media_router to verify exact bytes.
        artifact_id = block["url"].rsplit("/", 1)[-1]
        record = test_store.get(artifact_id)
        assert record is not None and record.data == good_bytes and record.mime == "image/png"

        assert len(mgr_ok.proactive_callbacks) == 1
        cb = mgr_ok.proactive_callbacks[0]
        assert cb["output_hint"] == MEDIA_ARTIFACTS_OUTPUT_HINT

        rendered_prompt = _build_callback_instruction(
            [cb], lang="en", character_name="Neko", master_name="Master"
        )
        assert MEDIA_ARTIFACTS_OUTPUT_HINT in rendered_prompt
        voice_line = _format_voice_swap_item(cb, "en", character_name="Neko", master_name="Master")
        assert MEDIA_ARTIFACTS_OUTPUT_HINT in voice_line

        # Case 2: Disconnected WS (render_chat_blocks -> False) -> output_hint MUST NOT be attached.
        mgr_offline = _FakeMgr(render_succeeds=False)
        monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_offline if name == "Neko" else None)
        await character_runtime._handle_agent_event(event)
        assert len(mgr_offline.proactive_callbacks) == 1
        assert "output_hint" not in mgr_offline.proactive_callbacks[0]

        # Case 3: Non-task_agent channel (user_plugin) cannot inject local media_artifacts.
        mgr_plugin = _FakeMgr(render_succeeds=True)
        monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_plugin if name == "Neko" else None)
        forged_plugin_event = {**event, "channel": "user_plugin"}
        await character_runtime._handle_agent_event(forged_plugin_event)
        assert mgr_plugin.rendered_calls == []
        assert "output_hint" not in mgr_plugin.proactive_callbacks[0]

        # Case 4: Non-chat visibility (e.g. ["hud"]) suppresses inline chat rendering and output_hint,
        # while explicit ["chat"] visibility renders inline as expected.
        mgr_hud = _FakeMgr(render_succeeds=True)
        monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_hud if name == "Neko" else None)
        await character_runtime._handle_agent_event({**event, "visibility": ["hud"]})
        assert mgr_hud.rendered_calls == []
        assert "output_hint" not in mgr_hud.proactive_callbacks[0]

        mgr_chat = _FakeMgr(render_succeeds=True)
        monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_chat if name == "Neko" else None)
        await character_runtime._handle_agent_event({**event, "visibility": ["chat"]})
        media_calls = [
            c for c in mgr_chat.rendered_calls if str(c.get("request_id") or "").startswith("task-media:")
        ]
        assert len(media_calls) == 1
        assert mgr_chat.proactive_callbacks[0]["output_hint"] == MEDIA_ARTIFACTS_OUTPUT_HINT

        # Case 5: Re-validation skip (tampered/missing file) logs a warning without leaking host path.
        good_img.unlink()
        warnings_logged: list[str] = []
        orig_warn = character_runtime.logger.warning

        def _capture_warn(msg: str, *args: Any, **kwargs: Any) -> None:
            warnings_logged.append(msg % args if args else msg)
            orig_warn(msg, *args, **kwargs)

        monkeypatch.setattr(character_runtime.logger, "warning", _capture_warn)
        mgr_missing = _FakeMgr(render_succeeds=True)
        monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_missing if name == "Neko" else None)
        await character_runtime._handle_agent_event(event)
        assert mgr_missing.rendered_calls == []
        assert any("skipped during re-validation" in w and "result.png" in w for w in warnings_logged)
        assert all(str(outputs_dir) not in w for w in warnings_logged)
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_collect_report_media_retries_transient_ledger_read_and_fails_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Transient ledger failure retries once; persistent media failure never aborts _end; CancelledError propagates."""
    host_root = tmp_path / "nekopower"
    paths = HostPaths(host_root)
    ledger = Ledger(paths.ledger_db())
    await ledger.open()
    try:
        reporter = Reporter(ledger)
        work_dir = tmp_path / "work"
        session_dir = tmp_path / "session"
        outputs_dir = session_dir / "outputs"
        work_dir.mkdir()
        outputs_dir.mkdir(parents=True)
        chart_img = outputs_dir / "chart.png"
        chart_img.write_bytes(_make_image_bytes("PNG", (24, 16)))

        # Store session metadata in ledger while leaving commission.session_dir empty so get_session is required.
        kept_session = await ledger.create_session(
            lanlan_name="Neko",
            workdir=str(work_dir),
            session_dir=str(session_dir),
        )
        comm_retry, _ = await ledger.create(
            lanlan_name="Neko",
            title="Retry chart",
            dispatch_text="make chart",
            source="dispatch",
            route="task_agent",
            workdir=str(work_dir),
            session_id=kept_session.id,
        )
        await ledger.transition(comm_retry.id, "working", reason="started")

        real_get_session = ledger.get_session
        session_calls = [0]

        async def _flaky_get_session(session_id: str) -> Any:
            session_calls[0] += 1
            if session_calls[0] == 1:
                raise RuntimeError("sqlite database is locked")
            return await real_get_session(session_id)

        monkeypatch.setattr(ledger, "get_session", _flaky_get_session)

        manager = TaskAgentManager.__new__(TaskAgentManager)
        manager._reported = {}
        manager._ledger = ledger
        manager._reporter = reporter
        manager._paths = paths
        manager._tainted_commissions = set()
        manager._tainted_sessions = set()
        manager._looked = lambda fn, **_what: fn()
        manager._settles, manager._refusals, manager._being_put_down = {}, {}, {}

        artifacts, hint = await manager._collect_report_media_artifacts(
            comm_retry,
            text="Done.",
            explicit_paths=["outputs/chart.png"],
        )
        assert session_calls[0] == 2
        assert len(artifacts) == 1 and artifacts[0]["filename"] == "chart.png"
        assert hint == MEDIA_ARTIFACTS_OUTPUT_HINT

        # Persistent unexpected error in acollect_media_artifacts fails open so _end still commits done + report.
        from nekopower.host import media_artifacts as media_mod

        async def _boom(**kwargs: Any) -> Any:
            raise RuntimeError("unexpected disk failure")

        monkeypatch.setattr(media_mod, "acollect_media_artifacts", _boom)
        ended = await manager._end(
            comm_retry.id,
            "done",
            reason="completed",
            text="Text report survived.",
            report_artifacts=["outputs/chart.png"],
            result_summary="Text report survived.",
        )
        assert ended is True
        finished = await ledger.get(comm_retry.id)
        assert finished is not None and finished.status == "done"
        outbox = await ledger.outbox_pending()
        assert len(outbox) == 1
        assert outbox[0].payload["summary"] == "Text report survived."
        assert "media_artifacts" not in outbox[0].payload

        # CancelledError must never be swallowed.
        async def _cancelled(**kwargs: Any) -> Any:
            raise asyncio.CancelledError()

        monkeypatch.setattr(media_mod, "acollect_media_artifacts", _cancelled)
        with pytest.raises(asyncio.CancelledError):
            await manager._collect_report_media_artifacts(
                comm_retry,
                text="Done.",
                explicit_paths=["outputs/chart.png"],
            )
    finally:
        await ledger.close()


def test_tree_work_run_over_in_tree_preserves_or_clears_artifacts() -> None:
    """_run_over_in_tree keeps done.artifacts when follow-up has no text, and clears them when text changes."""
    from nekopower.host.tree_work import TreeWork, _Done

    class _DummyTreeHost(TreeWork):
        def __init__(self) -> None:
            self._dones, self._reported = {}, {}

    host = _DummyTreeHost()
    initial = _Done(
        text="Initial chart ready.",
        reason="reported",
        delivery="proactive",
        sent=1,
        artifacts=("outputs/chart.png",),
    )
    host._dones["comm-1"] = initial

    # Case 1: Follow-up run ended without new text -> falls back to done.text AND keeps done.artifacts.
    sess_empty = types.SimpleNamespace(commission_id="comm-1", sent=2, idle=False, reported=None)
    assert host._run_over_in_tree(sess_empty, {"text": ""}) is True
    kept = host._dones["comm-1"]
    assert kept.text == "Initial chart ready."
    assert kept.artifacts == ("outputs/chart.png",)
    assert kept.sent == 2

    # Case 2: Follow-up run produced replacement text -> replaces text AND clears stale artifacts.
    sess_replaced = types.SimpleNamespace(commission_id="comm-1", sent=3, idle=False, reported=None)
    assert host._run_over_in_tree(sess_replaced, {"text": "Updated outcome without old image."}) is True
    updated = host._dones["comm-1"]
    assert updated.text == "Updated outcome without old image."
    assert updated.artifacts == ()
    assert updated.sent == 3


@pytest.mark.asyncio
async def test_worktree_artifacts_staged_durably_survive_worktree_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Authorized worktree project artifacts are staged before cleanup while sibling dirs under worktree root stay blocked."""
    host_root = tmp_path / "nekopower"
    paths = HostPaths(host_root)
    ledger = Ledger(paths.ledger_db())
    await ledger.open()
    try:
        reporter = Reporter(ledger)
        project_dir = tmp_path / "project"
        session_dir = tmp_path / "session"
        worktree_root = tmp_path / "wt" / "tree-1"
        worktree_project = worktree_root / "apps" / "web"
        sibling_dir = worktree_root / "sibling"
        project_dir.mkdir()
        session_dir.mkdir()
        worktree_project.mkdir(parents=True)
        sibling_dir.mkdir(parents=True)

        wt_img = worktree_project / "diagram.png"
        wt_bytes = _make_image_bytes("PNG", (40, 24), (20, 180, 120))
        wt_img.write_bytes(wt_bytes)

        sibling_secret = sibling_dir / "secret.png"
        sibling_secret.write_bytes(_make_image_bytes("PNG", (16, 16), (255, 0, 0)))

        commission, _created = await ledger.create(
            lanlan_name="Neko",
            title="Worktree diagram",
            dispatch_text="draw architecture diagram",
            source="dispatch",
            route="task_agent",
            workdir=str(project_dir),
            session_dir=str(session_dir),
        )
        await ledger.transition(commission.id, "working", reason="started")

        manager = TaskAgentManager.__new__(TaskAgentManager)
        manager._reported = {}
        manager._ledger = ledger
        manager._reporter = reporter
        manager._paths = paths
        manager._tainted_commissions = set()
        manager._tainted_sessions = set()
        manager._looked = lambda fn, **_what: fn()
        manager._settles, manager._refusals, manager._being_put_down = {}, {}, {}

        ended = await manager._end(
            commission.id,
            "done",
            reason="landed",
            text="Diagram ready.",
            report_artifacts=[str(wt_img), str(sibling_secret)],
            report_allowed_roots=(str(worktree_project),),
            ephemeral_roots=(str(worktree_project), str(worktree_root)),
            result_summary="Diagram ready.",
        )
        assert ended is True

        # Simulate _seen_to_once_landed removing the worktree BEFORE main_server processes the outbox event.
        shutil.rmtree(worktree_root)
        assert not worktree_root.exists()

        outbox_rows = await ledger.outbox_pending()
        assert len(outbox_rows) == 1
        outbox_payload = outbox_rows[0].payload
        assert len(outbox_payload["media_artifacts"]) == 1
        assert outbox_payload["media_artifacts"][0]["filename"] == "diagram.png"
        staged_path = Path(outbox_payload["media_artifacts"][0]["path"])
        assert staged_path.is_file()
        assert (session_dir / "outputs" / ".report_media").resolve() in staged_path.resolve().parents

        from app.main_server import character_runtime

        test_store = agent_media_router.AgentMediaStore()
        monkeypatch.setattr(agent_media_router, "get_agent_media_store", lambda: test_store)

        rendered: list[dict[str, Any]] = []
        callbacks: list[dict[str, Any]] = []

        class _Mgr:
            lanlan_name = "Neko"
            master_name = "Master"
            websocket = None

            async def render_chat_blocks(self, blocks: list[dict[str, Any]], **kwargs: Any) -> bool:
                rendered.append({"blocks": blocks, **kwargs})
                return True

            def submit_proactive_callback(self, cb: dict[str, Any], **kwargs: Any) -> None:
                callbacks.append(cb)

        monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: _Mgr() if name == "Neko" else None)
        await character_runtime._handle_agent_event({"event_type": "task_result", **outbox_payload})

        assert len(rendered) == 1
        artifact_id = rendered[0]["blocks"][0]["url"].rsplit("/", 1)[-1]
        record = test_store.get(artifact_id)
        assert record is not None and record.data == wt_bytes
        assert callbacks[0]["output_hint"] == MEDIA_ARTIFACTS_OUTPUT_HINT
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_collect_report_media_skips_derived_fallback_when_ledger_dirs_present_and_keeps_tree_workdir_scoped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Derived fallback dirs are skipped when ledger supplies actual dirs, and _tree_of authorizes only row.workdir."""
    host_root = tmp_path / "nekopower"
    paths = HostPaths(host_root)
    ledger = Ledger(paths.ledger_db())
    await ledger.open()
    try:
        reporter = Reporter(ledger)
        actual_work = tmp_path / "actual_work"
        actual_session = tmp_path / "actual_session"
        (actual_session / "outputs").mkdir(parents=True)
        actual_work.mkdir()

        comm_explicit, _ = await ledger.create(
            lanlan_name="Neko",
            title="Explicit dirs",
            dispatch_text="render chart",
            source="dispatch",
            route="task_agent",
            workdir=str(actual_work),
            session_dir=str(actual_session),
        )
        # Seed stale same-name images in the default commission-derived session/work dirs.
        derived_outputs = paths.session_dir(comm_explicit.id, comm_explicit.project) / "outputs"
        derived_work = paths.work_dir(comm_explicit.id, comm_explicit.project)
        derived_outputs.mkdir(parents=True, exist_ok=True)
        derived_work.mkdir(parents=True, exist_ok=True)
        (derived_outputs / "stale.png").write_bytes(_make_image_bytes("PNG", (16, 16), (255, 0, 0)))
        (derived_work / "stale.png").write_bytes(_make_image_bytes("PNG", (16, 16), (255, 0, 0)))

        manager = TaskAgentManager.__new__(TaskAgentManager)
        manager._reported = {}
        manager._ledger = ledger
        manager._reporter = reporter
        manager._paths = paths
        manager._tainted_commissions = set()
        manager._tainted_sessions = set()
        manager._looked = lambda fn, **_what: fn()
        manager._settles, manager._refusals, manager._being_put_down = {}, {}, {}

        # Actual session_dir & workdir were provided -> stale fallback images MUST NOT be picked up.
        artifacts, hint = await manager._collect_report_media_artifacts(
            comm_explicit,
            text="Done.",
            explicit_paths=["outputs/stale.png", "stale.png"],
        )
        assert artifacts == []
        assert hint == ""

        # When ledger tree row has row.workdir under row.path, only row.workdir is authorized (never sibling under row.path).
        wt_root = tmp_path / "wt_ledger"
        wt_proj = wt_root / "subproject"
        wt_sibling = wt_root / "other_subproject"
        wt_proj.mkdir(parents=True)
        wt_sibling.mkdir(parents=True)
        allowed_wt_img = wt_proj / "ok.png"
        sibling_wt_img = wt_sibling / "nope.png"
        allowed_wt_img.write_bytes(_make_image_bytes("PNG", (20, 12), (20, 160, 80)))
        sibling_wt_img.write_bytes(_make_image_bytes("PNG", (20, 12), (200, 40, 40)))

        manager._tree_of = {comm_explicit.id: "tree-row-1"}

        async def _fake_get_tree(tree_id: str) -> Any:
            if tree_id == "tree-row-1":
                return types.SimpleNamespace(path=str(wt_root), workdir=str(wt_proj))
            return None

        monkeypatch.setattr(ledger, "get_tree", _fake_get_tree)
        tree_artifacts, tree_hint = await manager._collect_report_media_artifacts(
            comm_explicit,
            text="Done.",
            explicit_paths=[str(allowed_wt_img), str(sibling_wt_img)],
        )
        assert len(tree_artifacts) == 1
        assert tree_artifacts[0]["filename"] == "ok.png"
        assert (actual_session / "outputs" / ".report_media").resolve() in Path(tree_artifacts[0]["path"]).resolve().parents
        assert tree_hint == MEDIA_ARTIFACTS_OUTPUT_HINT
        manager._tree_of = {}

        # When commission omits session_dir/workdir and ONLY get_session() supplies them,
        # actual session dirs are used while stale same-named files in derived default dirs are ignored.
        sess_actual_work = tmp_path / "sess_only_work"
        sess_actual_dir = tmp_path / "sess_only_dir"
        (sess_actual_dir / "outputs").mkdir(parents=True)
        sess_actual_work.mkdir()
        kept_only_img = sess_actual_dir / "outputs" / "fresh.png"
        kept_only_bytes = _make_image_bytes("PNG", (22, 14), (15, 190, 95))
        kept_only_img.write_bytes(kept_only_bytes)
        kept_work_img = sess_actual_work / "work_fresh.png"
        kept_work_bytes = _make_image_bytes("PNG", (18, 20), (80, 90, 210))
        kept_work_img.write_bytes(kept_work_bytes)

        sess_row = await ledger.create_session(
            lanlan_name="Neko",
            workdir=str(sess_actual_work),
            session_dir=str(sess_actual_dir),
        )
        comm_session_only, _ = await ledger.create(
            lanlan_name="Neko",
            title="Session-only dirs",
            dispatch_text="render chart",
            source="dispatch",
            route="task_agent",
            session_id=sess_row.id,
        )
        assert not comm_session_only.session_dir and not comm_session_only.workdir
        # Seed stale images in commission-derived default dirs (including same filename as fresh.png and stale_only.png).
        so_derived_outputs = paths.session_dir(comm_session_only.id, comm_session_only.project) / "outputs"
        so_derived_work = paths.work_dir(comm_session_only.id, comm_session_only.project)
        so_derived_outputs.mkdir(parents=True, exist_ok=True)
        so_derived_work.mkdir(parents=True, exist_ok=True)
        (so_derived_outputs / "stale_only.png").write_bytes(_make_image_bytes("PNG", (16, 16), (255, 0, 0)))
        (so_derived_work / "stale_only.png").write_bytes(_make_image_bytes("PNG", (16, 16), (255, 0, 0)))

        so_artifacts, so_hint = await manager._collect_report_media_artifacts(
            comm_session_only,
            text="Done.",
            explicit_paths=["outputs/fresh.png", "work_fresh.png", "outputs/stale_only.png", "stale_only.png"],
        )
        assert [a["filename"] for a in so_artifacts] == ["fresh.png", "work_fresh.png"]
        assert [a["sha256"] for a in so_artifacts] == [
            hashlib.sha256(kept_only_bytes).hexdigest(),
            hashlib.sha256(kept_work_bytes).hexdigest(),
        ]
        assert so_hint == MEDIA_ARTIFACTS_OUTPUT_HINT

        # When ledger lacks session_dir and workdir, derived fallback dirs ARE still consulted.
        comm_empty, _ = await ledger.create(
            lanlan_name="Neko",
            title="Fallback dirs",
            dispatch_text="render chart",
            source="dispatch",
            route="task_agent",
        )
        fb_outputs = paths.session_dir(comm_empty.id, comm_empty.project) / "outputs"
        fb_outputs.mkdir(parents=True, exist_ok=True)
        (fb_outputs / "fallback_ok.png").write_bytes(_make_image_bytes("PNG", (24, 18), (40, 120, 220)))

        fb_artifacts, fb_hint = await manager._collect_report_media_artifacts(
            comm_empty,
            text="Done.",
            explicit_paths=["outputs/fallback_ok.png"],
        )
        assert len(fb_artifacts) == 1
        assert fb_artifacts[0]["filename"] == "fallback_ok.png"
        assert fb_hint == MEDIA_ARTIFACTS_OUTPUT_HINT
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_end_bounds_hung_media_collector_with_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_end bounds media collection via TASK_AGENT_MEDIA_ARTIFACT_COLLECT_TIMEOUT_SECONDS and still submits text."""
    import config.nekopower_settings as np_settings

    host_root = tmp_path / "nekopower"
    paths = HostPaths(host_root)
    ledger = Ledger(paths.ledger_db())
    await ledger.open()
    try:
        reporter = Reporter(ledger)
        work_dir = tmp_path / "work"
        session_dir = tmp_path / "session"
        (session_dir / "outputs").mkdir(parents=True)
        work_dir.mkdir()

        commission, _ = await ledger.create(
            lanlan_name="Neko",
            title="Slow media",
            dispatch_text="render chart",
            source="dispatch",
            route="task_agent",
            workdir=str(work_dir),
            session_dir=str(session_dir),
        )
        await ledger.transition(commission.id, "working", reason="started")

        manager = TaskAgentManager.__new__(TaskAgentManager)
        manager._reported = {}
        manager._ledger = ledger
        manager._reporter = reporter
        manager._paths = paths
        manager._tainted_commissions = set()
        manager._tainted_sessions = set()
        manager._looked = lambda fn, **_what: fn()
        manager._settles, manager._refusals, manager._being_put_down = {}, {}, {}

        async def _hung_collect(*args: Any, **kwargs: Any) -> tuple[list[dict[str, Any]], str]:
            await until_cut_off()
            return [], ""

        monkeypatch.setattr(np_settings, "TASK_AGENT_MEDIA_ARTIFACT_COLLECT_TIMEOUT_SECONDS", 0.05)
        monkeypatch.setattr(manager, "_collect_report_media_artifacts", _hung_collect)

        started = asyncio.get_running_loop().time()
        ended = await manager._end(
            commission.id,
            "done",
            reason="completed",
            text="Text report delivered promptly.",
            report_artifacts=["outputs/slow.png"],
            result_summary="Text report delivered promptly.",
        )
        elapsed = asyncio.get_running_loop().time() - started
        assert ended is True
        assert elapsed < 1.5
        finished = await ledger.get(commission.id)
        assert finished is not None and finished.status == "done"
        outbox = await ledger.outbox_pending()
        assert len(outbox) == 1
        assert outbox[0].payload["summary"] == "Text report delivered promptly."
        assert "media_artifacts" not in outbox[0].payload

        # Simultaneous completion + external cancellation must propagate CancelledError
        # (Python 3.11 asyncio.wait_for could swallow cancel here; asyncio.timeout preserves it).
        comm_cancel, _ = await ledger.create(
            lanlan_name="Neko",
            title="Shutdown race",
            dispatch_text="render chart",
            source="dispatch",
            route="task_agent",
            workdir=str(work_dir),
            session_dir=str(session_dir),
        )
        await ledger.transition(comm_cancel.id, "working", reason="started")
        gate: asyncio.Future[tuple[list[dict[str, Any]], str]] = asyncio.get_running_loop().create_future()
        entered = asyncio.Event()

        async def _gated_collect(*args: Any, **kwargs: Any) -> tuple[list[dict[str, Any]], str]:
            entered.set()
            return await gate

        monkeypatch.setattr(np_settings, "TASK_AGENT_MEDIA_ARTIFACT_COLLECT_TIMEOUT_SECONDS", 5.0)
        monkeypatch.setattr(manager, "_collect_report_media_artifacts", _gated_collect)

        end_task = asyncio.create_task(
            manager._end(
                comm_cancel.id,
                "done",
                reason="completed",
                text="Should not commit after cancel.",
                report_artifacts=["outputs/slow.png"],
                result_summary="Should not commit after cancel.",
            )
        )
        await entered.wait()
        # Resolve inner awaitable and cancel outer task in the same loop turn.
        gate.set_result(([], ""))
        end_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await end_task
        still_working = await ledger.get(comm_cancel.id)
        assert still_working is not None and still_working.status == "working"
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_on_report_guards_done_against_redirect_during_media_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_on_report aborts target='done' if session.sent advances while awaiting media collection, but still ends blocked."""
    from nekopower.host.task_agents.untold import Untold

    host_root = tmp_path / "nekopower"
    paths = HostPaths(host_root)
    ledger = Ledger(paths.ledger_db())
    await ledger.open()
    try:
        reporter = Reporter(ledger)
        work_dir = tmp_path / "work"
        session_dir = tmp_path / "session"
        (session_dir / "outputs").mkdir(parents=True)
        work_dir.mkdir()

        comm_done, _ = await ledger.create(
            lanlan_name="Neko",
            title="Redirected done",
            dispatch_text="render chart",
            source="dispatch",
            route="task_agent",
            workdir=str(work_dir),
            session_dir=str(session_dir),
        )
        await ledger.transition(comm_done.id, "working", reason="started")

        manager = TaskAgentManager.__new__(TaskAgentManager)
        manager._reported = {}
        manager._ledger = ledger
        manager._reporter = reporter
        manager._paths = paths
        manager._tainted_commissions = set()
        manager._tainted_sessions = set()
        manager._tree_of = {}
        manager._closed = False
        manager._looked = lambda fn, **_what: fn()
        manager._settles, manager._refusals, manager._being_put_down = {}, {}, {}
        manager._untold, manager._results_to_come = Untold(), collections.Counter()

        session = types.SimpleNamespace(
            commission_id=comm_done.id,
            sent=1,
            given=[],
            unwritten=[],
            handing_over=None,
            carries_on_for=None,
            handing_back=None,
            awaiting_prompt=False,
            wind_up_left=None,
            sent_to=None,
            reported=None,
        )

        async def _collect_with_concurrent_redirect(*args: Any, **kwargs: Any) -> tuple[list[dict[str, Any]], str]:
            # Simulate a user redirect/steer arriving while media collection awaits.
            session.sent += 1
            return [], ""

        monkeypatch.setattr(manager, "_collect_report_media_artifacts", _collect_with_concurrent_redirect)
        await manager._on_report(
            session,
            {"status": "ready", "summary": "Old work done", "artifacts": ["outputs/chart.png"]},
        )
        still_working = await ledger.get(comm_done.id)
        assert still_working is not None and still_working.status == "working"
        assert await ledger.outbox_pending() == []

        # Non-done status ("blocked") does NOT pass unless and still transitions cleanly.
        await manager._on_report(
            session,
            {"status": "blocked", "summary": "Needs help", "artifacts": ["outputs/chart.png"]},
        )
        blocked = await ledger.get(comm_done.id)
        assert blocked is not None and blocked.status == "blocked"
        assert len(await ledger.outbox_pending()) == 1
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_resumed_commission_emits_distinct_per_report_request_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Blocked-then-resumed commissions emit distinct per-report request_ids so later images are not dropped."""
    host_root = tmp_path / "nekopower"
    paths = HostPaths(host_root)
    ledger = Ledger(paths.ledger_db())
    await ledger.open()
    try:
        reporter = Reporter(ledger)
        work_dir = tmp_path / "work"
        session_dir = tmp_path / "session"
        outputs_dir = session_dir / "outputs"
        work_dir.mkdir()
        outputs_dir.mkdir(parents=True)

        img_v1 = outputs_dir / "draft.png"
        img_v2 = outputs_dir / "final.png"
        img_v1.write_bytes(_make_image_bytes("PNG", (24, 24), (200, 80, 40)))
        img_v2.write_bytes(_make_image_bytes("PNG", (32, 32), (40, 120, 240)))

        commission, _created = await ledger.create(
            lanlan_name="Neko",
            title="Iterative poster",
            dispatch_text="design poster",
            source="dispatch",
            route="task_agent",
            workdir=str(work_dir),
            session_dir=str(session_dir),
        )
        await ledger.transition(commission.id, "working", reason="started")

        manager = TaskAgentManager.__new__(TaskAgentManager)
        manager._reported = {}
        manager._ledger = ledger
        manager._reporter = reporter
        manager._paths = paths
        manager._tainted_commissions = set()
        manager._tainted_sessions = set()
        manager._looked = lambda fn, **_what: fn()
        manager._settles, manager._refusals, manager._being_put_down = {}, {}, {}

        # First report: commission blocks with draft image.
        assert await manager._end(
            commission.id,
            "blocked",
            reason="needs feedback",
            text="Draft poster attached.",
            report_artifacts=["outputs/draft.png"],
            result_summary="Draft poster attached.",
        )

        # Resume the SAME commission and finish with final image.
        await ledger.transition(commission.id, "working", reason="resumed by user")
        assert await manager._end(
            commission.id,
            "done",
            reason="completed",
            text="Final poster ready.",
            report_artifacts=["outputs/final.png"],
            result_summary="Final poster ready.",
        )

        rows = await ledger.outbox_pending()
        assert len(rows) == 2
        rep1, rep2 = rows[0].payload, rows[1].payload
        assert rep1["task_id"] == rep2["task_id"] == commission.id
        assert rep1["report_id"] != rep2["report_id"]

        from app.main_server import character_runtime

        test_store = agent_media_router.AgentMediaStore()
        monkeypatch.setattr(agent_media_router, "get_agent_media_store", lambda: test_store)
        rendered_ids: list[str] = []

        class _Mgr:
            lanlan_name = "Neko"
            master_name = "Master"
            websocket = None

            async def render_chat_blocks(self, blocks: list[dict[str, Any]], *, request_id: str | None = None, **kwargs: Any) -> bool:
                rendered_ids.append(str(request_id or ""))
                return True

            def submit_proactive_callback(self, cb: dict[str, Any], **kwargs: Any) -> None:
                pass

        monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: _Mgr() if name == "Neko" else None)

        await character_runtime._handle_agent_event({"event_type": "task_result", **rep1})
        await character_runtime._handle_agent_event({"event_type": "task_result", **rep2})
        assert len(rendered_ids) == 2
        assert rendered_ids[0] == f"task-media:{commission.id}:{rep1['report_id']}"
        assert rendered_ids[1] == f"task-media:{commission.id}:{rep2['report_id']}"
        assert rendered_ids[0] != rendered_ids[1]

        # Legacy event without report_id/event_id falls back to sha256 content hash:
        # distinct image digests yield distinct request_ids, identical replay yields same request_id.
        rendered_ids.clear()
        legacy_1 = {"event_type": "task_result", **{k: v for k, v in rep1.items() if k != "report_id"}}
        legacy_2 = {"event_type": "task_result", **{k: v for k, v in rep2.items() if k != "report_id"}}
        await character_runtime._handle_agent_event(legacy_1)
        await character_runtime._handle_agent_event(legacy_1)
        await character_runtime._handle_agent_event(legacy_2)
        assert rendered_ids[0] == rendered_ids[1]
        assert rendered_ids[0] != rendered_ids[2]
    finally:
        await ledger.close()


# ---------------------------------------------------------------------------
# Visual self-check prompt guidance
# ---------------------------------------------------------------------------


def test_visual_self_check_prompt_guidance_is_conditional_and_concise() -> None:
    """Guidance appears only when read_image is offered and trims report tail when report is absent."""
    with_both = build_system_prompt(
        tool_names=["read", "read_image", "report"],
        workdir="/tmp/work",
        platform="linux",
    )
    assert "inspect it once with read_image before reporting" in with_both
    assert "via report `artifacts`" in with_both

    without_report = build_system_prompt(
        tool_names=["read", "read_image"],
        workdir="/tmp/work",
        platform="linux",
    )
    assert "inspect it once with read_image before reporting" in without_report
    assert "via report `artifacts`" not in without_report

    text_only = build_system_prompt(
        tool_names=["read", "report"],
        workdir="/tmp/work",
        platform="linux",
    )
    assert "read_image" not in text_only


# ---------------------------------------------------------------------------
# Frontend multi-window & deduplication contract (Node VM)
# ---------------------------------------------------------------------------


def test_chat_adapter_multi_window_and_task_media_deduplication() -> None:
    """Verify real appendReactChatBlocks on web, Electron Pet, Electron /chat, and /chat_full."""
    from tests.node_harness import run_node_script

    node_path = shutil.which("node")
    if not node_path:
        pytest.skip("node not found")

    helper = REPO_ROOT / "tests" / "helpers" / "flat-domain-source.cjs"
    script = f"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {{ flatDomainScript }} = require({str(helper)!r});
const source = flatDomainScript('static/app/app-chat-adapter.js', {{ preserveSource: true }});
function sourceBetween(startMarker, endMarker) {{
    const s = source.indexOf(startMarker);
    assert.notEqual(s, -1, 'missing ' + startMarker);
    const e = source.indexOf(endMarker, s + startMarker.length);
    assert.notEqual(e, -1, 'missing ' + endMarker);
    return source.slice(s, e);
}}

function makeEnv(opts) {{
    const appended = [];
    const updates = [];
    const host = opts.mountHost === false ? null : {{
        getState() {{ return {{ messages: appended.slice() }}; }},
        appendMessage(msg) {{ appended.push(msg); return true; }},
        updateMessage(id, patch) {{
            updates.push({{ id, patch }});
            const found = appended.find((m) => m && m.id === id);
            if (found && patch && patch.blocks) {{
                found.blocks = patch.blocks;
            }}
        }},
    }};
    const win = {{
        __NEKO_MULTI_WINDOW__: opts.multiWindow === true,
        location: {{ pathname: opts.pathname || '/' }},
    }};
    const ctx = vm.createContext({{
        window: win,
        console: {{ warn() {{}}, log() {{}} }},
        Date,
        Object,
        Array,
        String,
        host,
    }});
    const code = [
        'var _reactMessageSeq = 0;',
        'var _pendingHostMessages = [];',
        'function getHost() {{ return host; }}',
        'function getCurrentTimeString() {{ return "10:00:00"; }}',
        'function nextReactMessageId(p) {{ _reactMessageSeq += 1; return (p || "msg") + "-" + _reactMessageSeq; }}',
        'function appendReactHtmlCard() {{ return false; }}',
        'function _tryFlushPendingHostMessages() {{}}',
        'function _queuePendingHostMessage(m) {{ _pendingHostMessages.push(m); }}',
        'function appendHostMessageSafely(h, m) {{ return h.appendMessage(m); }}',
        sourceBetween('var STRUCTURED_BLOCK_TYPES', 'function createVirtualBubbleRef'),
        sourceBetween('function appendReactChatBlocks(', 'function topicHintMessageId('),
    ].join('\\n');
    vm.runInContext(code, ctx);
    return {{ ctx, appended, updates }};
}}

const taskPayload = {{
    request_id: 'task-media:comm-42:rep-1',
    metadata: {{ source: 'task_agent', source_name: 'Chart task' }},
    blocks: [{{ type: 'image', url: '/api/agent/media/artifact_token_123456', alt: 'Chart', width: 640, height: 360 }}],
}};
const refreshedTaskPayload = {{
    request_id: 'task-media:comm-42:rep-1',
    metadata: {{ source: 'task_agent', source_name: 'Chart task' }},
    blocks: [{{ type: 'image', url: '/api/agent/media/artifact_token_refreshed', alt: 'Chart', width: 640, height: 360 }}],
}};
const resumedTaskPayload = {{
    request_id: 'task-media:comm-42:rep-2',
    metadata: {{ source: 'task_agent', source_name: 'Chart task' }},
    blocks: [{{ type: 'image', url: '/api/agent/media/artifact_token_654321', alt: 'Final Chart', width: 640, height: 360 }}],
}};

// 1. Electron Pet window ('/') MUST skip chat_blocks so nothing duplicates off-screen.
const pet = makeEnv({{ multiWindow: true, pathname: '/' }});
pet.ctx.payload = taskPayload;
assert.equal(vm.runInContext('appendReactChatBlocks(payload)', pet.ctx), false);
assert.equal(pet.appended.length, 0);

// 2. Electron /chat (compact) and /chat_full (full) deduplicate retries of the same report,
//    refresh blocks in-place when re-delivered with newly minted URLs,
//    and allow a second report from a resumed commission to render cleanly.
for (const pathname of ['/chat', '/chat_full']) {{
    const env = makeEnv({{ multiWindow: true, pathname }});
    env.ctx.payload = taskPayload;
    env.ctx.refreshedPayload = refreshedTaskPayload;
    env.ctx.resumedPayload = resumedTaskPayload;
    assert.equal(vm.runInContext('appendReactChatBlocks(payload)', env.ctx), true);
    assert.equal(vm.runInContext('appendReactChatBlocks(refreshedPayload)', env.ctx), true);
    assert.equal(env.appended.length, 1, pathname + ' must deduplicate repeat task-media push');
    assert.equal(env.updates.length, 1, pathname + ' must refresh blocks in place on retry');
    assert.equal(env.appended[0].role, 'system');
    assert.equal(env.appended[0].id, 'task-media:comm-42:rep-1');
    assert.equal(env.appended[0].blocks[0].url, '/api/agent/media/artifact_token_refreshed');

    assert.equal(vm.runInContext('appendReactChatBlocks(resumedPayload)', env.ctx), true);
    assert.equal(env.appended.length, 2, pathname + ' must render distinct report from resumed commission');
    assert.equal(env.appended[1].id, 'task-media:comm-42:rep-2');
}}

// 3. Single-window web ('/') renders task-media once, deduplicates while queued, and refreshes queued blocks.
const webPending = makeEnv({{ multiWindow: false, pathname: '/', mountHost: false }});
webPending.ctx.payload = taskPayload;
webPending.ctx.refreshedPayload = refreshedTaskPayload;
assert.equal(vm.runInContext('appendReactChatBlocks(payload)', webPending.ctx), true);
assert.equal(vm.runInContext('appendReactChatBlocks(refreshedPayload)', webPending.ctx), true);
assert.equal(vm.runInContext('_pendingHostMessages.length', webPending.ctx), 1);
assert.equal(
    vm.runInContext('_pendingHostMessages[0].blocks[0].url', webPending.ctx),
    '/api/agent/media/artifact_token_refreshed'
);

// 4. Ordinary plugin chat_blocks keep unique message IDs on repeated identical request_id.
const webPlugin = makeEnv({{ multiWindow: false, pathname: '/' }});
webPlugin.ctx.pluginPayload = {{
    request_id: 'same-req',
    metadata: {{ source: 'plugin', source_name: 'Selfie' }},
    blocks: [{{ type: 'image', url: '/media/selfie-1' }}],
}};
assert.equal(vm.runInContext('appendReactChatBlocks(pluginPayload)', webPlugin.ctx), true);
assert.equal(vm.runInContext('appendReactChatBlocks(pluginPayload)', webPlugin.ctx), true);
assert.equal(webPlugin.appended.length, 2);
assert.notEqual(webPlugin.appended[0].id, webPlugin.appended[1].id);
"""
    result = run_node_script(node_path, script, cwd=REPO_ROOT, capture_output=True, check=False)
    assert result.returncode == 0, result.stderr or result.stdout


@pytest.mark.asyncio
async def test_character_runtime_media_revalidation_timeout_delivers_text_promptly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Main-server media revalidation enforces the shared timeout budget and still delivers text."""
    from app.main_server import character_runtime
    from config import nekopower_settings as np_settings
    from nekopower.host import media_artifacts as media_mod

    test_store = agent_media_router.AgentMediaStore()
    monkeypatch.setattr(agent_media_router, "get_agent_media_store", lambda: test_store)
    monkeypatch.setattr(np_settings, "TASK_AGENT_MEDIA_ARTIFACT_COLLECT_TIMEOUT_SECONDS", 0.05)

    good_img = tmp_path / "fast.png"
    good_bytes = _make_image_bytes("PNG", (24, 24), (20, 180, 90))
    good_img.write_bytes(good_bytes)
    good_sha = hashlib.sha256(good_bytes).hexdigest()

    class _FakeMgr:
        lanlan_name = "Neko"
        master_name = "Master"
        websocket = None

        def __init__(self) -> None:
            self.rendered_calls: list[dict[str, Any]] = []
            self.proactive_callbacks: list[dict[str, Any]] = []

        async def render_chat_blocks(
            self,
            blocks: list[dict[str, Any]],
            *,
            request_id: str | None = None,
            source: str = "plugin",
            source_name: str | None = None,
        ) -> bool:
            self.rendered_calls.append(
                {
                    "blocks": blocks,
                    "request_id": request_id,
                    "source": source,
                    "source_name": source_name,
                }
            )
            return True

        def submit_proactive_callback(self, cb: dict[str, Any], **kwargs: Any) -> None:
            self.proactive_callbacks.append(cb)

    # 1. All artifacts hang: text callback still arrives promptly without output_hint.
    async def _always_hang(entry: dict[str, Any], **kwargs: Any) -> Any:
        await until_cut_off()
        return None

    monkeypatch.setattr(media_mod, "aread_validated_media_artifact", _always_hang)
    mgr_hang = _FakeMgr()
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_hang if name == "Neko" else None)

    hang_event = {
        "event_type": "task_result",
        "channel": CHANNEL_TASK_AGENT,
        "lanlan_name": "Neko",
        "task_id": "comm-timeout-1",
        "report_id": "rep-timeout-1",
        "source_name": "Hung media",
        "delivery_mode": "proactive",
        "text": "Text report delivered despite stalled disk.",
        "summary": "Text report delivered despite stalled disk.",
        "detail": "Text report delivered despite stalled disk.",
        "output_hint": MEDIA_ARTIFACTS_OUTPUT_HINT,
        "media_artifacts": [
            {"path": str(tmp_path / "hung-1.png"), "filename": "hung-1.png", "sha256": "a" * 64},
            {"path": str(tmp_path / "hung-2.png"), "filename": "hung-2.png", "sha256": "b" * 64},
        ],
    }

    started = asyncio.get_running_loop().time()
    await character_runtime._handle_agent_event(hang_event)
    elapsed = asyncio.get_running_loop().time() - started

    assert elapsed < 1.5
    assert mgr_hang.rendered_calls == []
    assert len(mgr_hang.proactive_callbacks) == 1
    assert "output_hint" not in mgr_hang.proactive_callbacks[0]
    assert "stalled disk" in mgr_hang.proactive_callbacks[0]["summary"]

    # 2. First artifact validates quickly, second hangs: first image renders and text delivers within budget.
    orig_read = read_validated_media_artifact

    async def _first_ok_second_hang(entry: dict[str, Any], **kwargs: Any) -> Any:
        if entry.get("filename") == "fast.png":
            return orig_read(entry)
        await until_cut_off()
        return None

    monkeypatch.setattr(media_mod, "aread_validated_media_artifact", _first_ok_second_hang)
    mgr_partial = _FakeMgr()
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda name: mgr_partial if name == "Neko" else None)

    partial_event = {
        **hang_event,
        "task_id": "comm-timeout-2",
        "report_id": "rep-timeout-2",
        "media_artifacts": [
            {
                "path": str(good_img),
                "filename": "fast.png",
                "mime": "image/png",
                "alt": "Fast chart",
                "sha256": good_sha,
                "width": 24,
                "height": 24,
            },
            {"path": str(tmp_path / "hung-2.png"), "filename": "hung-2.png", "sha256": "b" * 64},
        ],
    }

    started_partial = asyncio.get_running_loop().time()
    await character_runtime._handle_agent_event(partial_event)
    elapsed_partial = asyncio.get_running_loop().time() - started_partial

    assert elapsed_partial < 1.5
    assert len(mgr_partial.rendered_calls) == 1
    assert len(mgr_partial.rendered_calls[0]["blocks"]) == 1
    assert mgr_partial.rendered_calls[0]["blocks"][0]["alt"] == "Fast chart"
    assert len(mgr_partial.proactive_callbacks) == 1
    assert mgr_partial.proactive_callbacks[0]["output_hint"] == MEDIA_ARTIFACTS_OUTPUT_HINT

    # 3. Task cancellation propagates rather than being swallowed as a validation error.
    async def _raise_cancelled(entry: dict[str, Any], **kwargs: Any) -> Any:
        raise asyncio.CancelledError()

    monkeypatch.setattr(media_mod, "aread_validated_media_artifact", _raise_cancelled)
    with pytest.raises(asyncio.CancelledError):
        await character_runtime._register_task_agent_media_chat_blocks(partial_event, mgr_partial)

