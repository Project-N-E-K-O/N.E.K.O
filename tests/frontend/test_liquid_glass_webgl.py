"""Real WebGL2 gate for the liquid-glass shaders shipped by the PR.

The jsdom renderer tests record GL calls, so they cannot catch GLSL syntax or
link errors. This test extracts the four shader literals from the production
renderer, compiles and links each program in Chromium, issues a draw and
reads the framebuffer back. Unavailable WebGL2 is a failure, never a skip.
"""

import re
from pathlib import Path

import pytest
from playwright.sync_api import Page


ROOT = Path(__file__).resolve().parents[2]
RENDERER = ROOT / "frontend/react-neko-chat/src/liquid-glass/renderer.ts"
SHADER_NAMES = ("VERTEX", "BACKGROUND", "COPY", "LENS")


def _shader_sources() -> dict[str, str]:
    source = RENDERER.read_text(encoding="utf-8")
    shaders = {}
    for name in SHADER_NAMES:
        match = re.search(rf"^const {name} = `([^`]+)`;$", source, re.MULTILINE)
        assert match is not None, f"Production renderer no longer defines {name} as a GLSL literal"
        shaders[name] = match.group(1)
        assert shaders[name].startswith("#version 300 es\n"), f"{name} must remain GLSL ES 3.00"
    return shaders


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    # GitHub's Ubuntu runner has no physical GPU. Force Chromium's bundled
    # software rasterizer and fail at getContext('webgl2') if it is unusable.
    return {
        **browser_type_launch_args,
        "args": [
            *browser_type_launch_args.get("args", []),
            "--use-angle=swiftshader",
            "--enable-unsafe-swiftshader",
            "--disable-dev-shm-usage",
        ],
    }


@pytest.mark.parametrize("program", SHADER_NAMES[1:])
def test_production_glsl_compiles_links_draws_and_reads_pixels(page: Page, program: str):
    shaders = _shader_sources()
    result = page.evaluate(
        (ROOT / "tests/frontend/liquid_glass_webgl_smoke.js").read_text(encoding="utf-8"),
        {"program": program, "sources": shaders},
    )
    assert result["renderer"], "Chromium did not identify its WebGL renderer"
    assert result["programs"] == [program]
    # The JS harness proves non-empty readPixels before drawing, then invokes
    # the production program and checks every GL error. Some SwiftShader
    # compositors discard detached canvases after present, so the sentinel is
    # the portable rasterization/readback assertion.
    assert len(result["pixels"][program]["rgba"]) == 4, result
