"""Material drift GPU & cascade fix: compositor window drift + typed-property capsule drift.

Animating ``background-position`` on the chat window repainted the entire window
(9 background layers + 14 box-shadow layers) at display refresh rate forever,
which pegged laptop GPUs (RTX 4060 fully loaded). Worse, author ``!important`` on
``background-position`` inside ``@layer nts-theme.materials`` outranked CSS
``@keyframes`` values, freezing ``nts-mt-drift`` at ``0% 50%`` in Chromium.

The combined fix:

* moves the large ``.chat-window`` dye layer onto a ``::after`` overlay animated
  with compositor-only ``transform: translateX()`` (explicit ``position: relative``
  + ``isolation: isolate`` on non-compact ``.chat-window`` and dynamic
  ``--nts-mt-will-change`` so static/saver/reduced-motion states do not pin a GPU
  texture);
* registers ``@property --nts-mt-drift-pos`` and ``--nts-mt-drift-rim`` so
  ``@keyframes nts-mt-drift`` animates the 54 px compact capsule and ``@supports``
  fallback without dropping ``!important`` on ``background-position`` inside the
  material cascade layer.
"""

import ast
import re
from pathlib import Path

import pytest

from theme_studio import materials as ts_materials

_LOADER_JS = Path(__file__).resolve().parents[2] / "static" / "theme-studio" / "loader" / "neko-theme-studio.js"


def _compile_default():
    raw = ts_materials.default_materials()
    raw["enabled"] = True
    clean, _warnings = ts_materials.normalize_materials(raw)
    return ts_materials.compile_materials(clean)


@pytest.mark.unit
def test_default_materials_emit_compositor_drift_vars():
    light, dark = _compile_default()
    for compiled in (light, dark):
        # Geometry: the two parts of --nts-mt-drift-size, split so the ::after
        # overlay (width drift-x, background-size 100% x drift-h) reproduces the
        # old layer-9 travel exactly.
        assert compiled["--nts-mt-drift-x"].endswith("%")
        assert compiled["--nts-mt-drift-h"].endswith("%")
        assert compiled["--nts-mt-drift-size"] == f"{compiled['--nts-mt-drift-x']} {compiled['--nts-mt-drift-h']}"
        # translateX by the overlay's own overflow lands on the old
        # background-position 0% 50% -> 100% 50% travel at the 50% keyframe.
        width = float(compiled["--nts-mt-drift-x"].rstrip("%"))
        shift = float(compiled["--nts-mt-drift-shift"].rstrip("%"))
        assert shift == pytest.approx(-(width - 100.0) / width * 100.0, abs=1e-6)
        assert shift < 0 or width == 100.0
        # The compositor animation mirrors the legacy one (duration/easing), only
        # the keyframes name differs, and will-change promotes the layer only while animating.
        assert compiled["--nts-mt-anim"].startswith("nts-mt-drift ")
        assert compiled["--nts-mt-anim-x"].startswith("nts-mt-drift-x ")
        assert compiled["--nts-mt-anim"].split(" ", 1)[1] == compiled["--nts-mt-anim-x"].split(" ", 1)[1]
        assert compiled["--nts-mt-anim-x"].endswith(" infinite")
        assert compiled["--nts-mt-will-change"] == "transform"


@pytest.mark.unit
@pytest.mark.parametrize("quality", ["saver", "balanced", "high", "ultra"])
def test_quality_tiers_keep_both_drift_switches_consistent(quality):
    light, dark = _compile_default()
    for compiled in (light, dark):
        ts_materials.apply_quality(compiled, quality)
        # saver kills the drift and drops will-change; the other tiers keep them
        # in lockstep so capsule and window animations always agree.
        assert (compiled["--nts-mt-anim"] == "none") == (compiled["--nts-mt-anim-x"] == "none")
        expected_will_change = "auto" if compiled["--nts-mt-anim-x"] == "none" else "transform"
        assert compiled["--nts-mt-will-change"] == expected_will_change


@pytest.mark.unit
@pytest.mark.parametrize("animation", [{"animation": False}, {"reducedMotion": True}])
def test_motion_switches_stop_both_drift_animations(animation):
    raw = ts_materials.default_materials()
    raw["enabled"] = True
    raw.setdefault("animation", {}).update(animation)
    clean, _warnings = ts_materials.normalize_materials(raw)
    light, dark = ts_materials.compile_materials(clean)
    for compiled in (light, dark):
        assert compiled["--nts-mt-anim"] == "none"
        assert compiled["--nts-mt-anim-x"] == "none"
        assert compiled["--nts-mt-will-change"] == "auto"
        # Static geometry still ships: the ::after renders a static dye layer.
        assert compiled["--nts-mt-drift-x"].endswith("%")


@pytest.mark.unit
@pytest.mark.parametrize("section,key", [("global", "dyeStrength"), ("global", "dyeAlpha"), ("lighting", "dynamicRange")])
def test_invisible_or_stationary_window_dye_releases_its_layer(section, key):
    raw = ts_materials.default_materials()
    raw["enabled"] = True
    raw["dark"] = {section: {key: 0}}
    clean, _warnings = ts_materials.normalize_materials(raw)
    light, dark = ts_materials.compile_materials(clean)
    assert light["--nts-mt-anim-x"].startswith("nts-mt-drift-x ")
    assert dark["--nts-mt-anim-x"] == "none"
    assert dark["--nts-mt-will-change"] == "auto"
    # The capsule's separate animation can still move the rim highlight.
    assert dark["--nts-mt-anim"].startswith("nts-mt-drift ")


@pytest.mark.unit
def test_static_drift_when_liquid_and_dynamic_both_off():
    raw = ts_materials.default_materials()
    raw["enabled"] = True
    raw.setdefault("refraction", {})["liquid"] = False
    raw.setdefault("lighting", {})["dynamic"] = False
    clean, _warnings = ts_materials.normalize_materials(raw)
    light, dark = ts_materials.compile_materials(clean)
    for compiled in (light, dark):
        assert compiled["--nts-mt-anim"] == "none"
        assert compiled["--nts-mt-anim-x"] == "none"
        assert compiled["--nts-mt-will-change"] == "auto"


@pytest.mark.unit
def test_loader_material_css_braces_are_balanced():
    css = _loader_material_css()
    depth = 0
    for idx, ch in enumerate(css):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            assert depth >= 0, f"unmatched closing brace at char offset {idx}"
    assert depth == 0, f"{depth} unclosed opening brace(s) in MATERIAL_CSS"


@pytest.mark.unit
def test_loader_css_moves_window_drift_to_compositor_transform():
    css = _loader_material_css()
    # Non-compact .chat-window establishes an explicit local containing block + stacking context.
    assert ":root[data-nts-mt]:root:root:root:root:root body .chat-window:not(.chat-surface-mode-compact) {" in css
    assert "position: relative !important;" in css
    assert "isolation: isolate !important;" in css
    # The compositor drift layer and its keyframes exist with dynamic will-change.
    assert ":root[data-nts-mt]:root:root:root:root:root body .chat-window::after {" in css
    assert "animation: var(--nts-mt-anim-x, none) !important;" in css
    assert "will-change: var(--nts-mt-will-change, auto) !important;" in css
    assert "will-change: transform !important;" not in css
    assert "@keyframes nts-mt-drift-x {" in css
    assert "transform: translateX(var(--nts-mt-drift-shift, -31.03%));" in css
    # The overlay is clipped by the window (oversized, pointer-transparent,
    # behind the content), sized from the backend geometry variables.
    assert "width: var(--nts-mt-drift-x, 145%) !important;" in css
    assert "background-size: 100% var(--nts-mt-drift-h, 130%) !important;" in css
    assert "background-image: var(--nts-mt-dye) !important;" in css
    assert "z-index: -1 !important;" in css
    assert "pointer-events: none !important;" in css


@pytest.mark.unit
def test_loader_css_capsule_and_fallback_drift_use_typed_custom_properties():
    css = _loader_material_css()
    # Top-level @property registrations let keyframes animate inside !important background-position.
    pos_idx = css.index('@property --nts-mt-drift-pos { syntax: "<percentage>"; inherits: false; initial-value: 0%; }')
    rim_idx = css.index('@property --nts-mt-drift-rim { syntax: "<percentage>"; inherits: false; initial-value: 0%; }')
    layer_idx = css.index("@layer nts-theme.materials {")
    assert pos_idx < layer_idx and rim_idx < layer_idx
    assert "@keyframes nts-mt-drift {\n  0%, 100% { --nts-mt-drift-pos: 0%; --nts-mt-drift-rim: 0%; }\n  50%      { --nts-mt-drift-pos: 100%; --nts-mt-drift-rim: 3%; }\n}" in css
    # Both the 10-layer base surfaces rule and the 9-layer @supports fallback consume --nts-mt-drift-pos.
    assert (
        "background-position: 0 0, 0 0, var(--nts-mt-drift-rim, 0%) var(--nts-mt-drift-rim, 0%), "
        "0 0, center, 0 0, 0 0, 0 0, var(--nts-mt-drift-pos, 0%) 50%, 0 0 !important;"
    ) in css
    assert (
        "background-position: 0 0, 0 0, 0 0, 0 0, 0 0, var(--nts-mt-drift-pos, 0%) 50%, 0 0, 0 0, 0 0 !important;"
    ) in css


@pytest.mark.unit
def test_loader_css_preserves_role_bubble_backgrounds_and_gradients():
    css = _loader_material_css()
    assert "--nts-mt-bg-c: var(--nts-mt-c-bg-bubble, var(--nts-user-bubble-bg, var(--nts-mt-bg)));" in css
    assert "--nts-mt-role-grad: var(--nts-user-bubble-gradient, none);" in css
    assert "--nts-mt-bg-c: var(--nts-mt-c-bg-bubble, var(--nts-ai-bubble-bg, var(--nts-mt-bg)));" in css
    assert "--nts-mt-role-grad: var(--nts-ai-bubble-gradient, none);" in css
    assert "--nts-mt-bg-c: var(--nts-mt-c-bg-bubble, var(--nts-tool-bubble-bg, var(--nts-mt-bg)));" in css
    # Base surfaces layer the role gradient at the bottom (layer 10) beneath all 9 translucent material layers.
    assert "    var(--nts-mt-dye),\n    var(--nts-mt-role-grad, none) !important;" in css
    assert "    var(--nts-mt-refract-size) var(--nts-mt-refract-size), var(--nts-mt-drift-size), auto !important;" in css
    # No-blur fallback keeps the role gradient beneath optical/dye layers and above the two bg-c solidifying fills.
    fallback = css.split("@supports not ((-webkit-backdrop-filter:", 1)[1].split("@media (prefers-reduced-motion", 1)[0]
    assert "var(--nts-mt-dye),\n      var(--nts-mt-role-grad, none),\n      linear-gradient(var(--nts-mt-bg-c), var(--nts-mt-bg-c))," in fallback
    assert "background-size: auto, auto, auto, auto, auto, var(--nts-mt-drift-size), auto, auto, auto !important;" in fallback


@pytest.mark.unit
def test_loader_css_no_longer_animates_the_window_background_position():
    css = _loader_material_css()
    # The legacy capsule drift targets only .compact-chat-surface-frame.
    legacy = ":root[data-nts-mt] .compact-chat-surface-frame {\n  animation: var(--nts-mt-anim) !important;\n}"
    assert legacy in css
    gone = ":root[data-nts-mt] .chat-window {\n  animation: var(--nts-mt-anim) !important;\n}"
    assert gone not in css
    # And the window element no longer paints the dye layer in its own stack.
    marker = ":root[data-nts-mt]:root:root:root:root:root body .chat-window {"
    start = css.index(marker)
    window_override = css[start : css.index("}", start)]
    assert "var(--nts-mt-dye)" not in window_override


@pytest.mark.unit
def test_loader_css_guards_the_compositor_drift_layer():
    css = _loader_material_css()
    # Compact chat: both web shell and standalone compact-class hosts kill the overlay.
    assert '#react-chat-window-shell[data-chat-surface-mode="compact"] .chat-window::after,' in css
    assert ".chat-window.chat-surface-mode-compact::after {\n  content: none !important;" in css
    # No backdrop blur keeps the regular window's dye visible as a static overlay.
    fallback = css.split("@supports not ((-webkit-backdrop-filter:", 1)[1].split("@media (prefers-reduced-motion", 1)[0]
    assert (
        "body .chat-window::after {\n    animation: none !important;\n    will-change: auto !important;\n  }"
    ) in fallback
    assert "content: none" not in fallback
    # System reduced motion stops the transform animation and resets will-change (mirrored head).
    assert (
        ":root[data-nts-mt]:root:root:root:root:root body .chat-window::after "
        "{ animation: none !important; will-change: auto !important; }"
    ) in css
    # Hidden windows pause the drift like the FX animations.
    assert ":root[data-nts-paused]:root:root:root:root:root:root:root body .chat-window::after {" in css


def _loader_material_css():
    """Join the loader's MATERIAL_CSS array the way the browser receives it."""
    source = _LOADER_JS.read_text(encoding="utf-8")
    match = re.search(r"var MATERIAL_CSS = (\[[\s\S]*?\])\s*\.\s*join\('\\n'\)", source)
    assert match, "MATERIAL_CSS array not found in the loader script"
    # The JS array mixes string items with // line comments and /* ... */ block
    # comments (specificity rationale notes). ast.literal_eval only accepts pure
    # literals. Strings are always single-line and start with a quote, comment
    # lines start with // or /* unquoted, so a small line state machine strips
    # only the comments and never quoted '/* ---- */' banner strings.
    kept = []
    in_block = False
    for line in match.group(1).split("\n"):
        stripped = line.strip()
        if in_block:
            if "*/" in stripped:
                in_block = False
            continue
        if stripped.startswith("//"):
            continue
        if stripped.startswith("/*"):
            if "*/" not in stripped:
                in_block = True
            continue
        kept.append(line)
    parts = ast.literal_eval("\n".join(kept))
    assert isinstance(parts, list) and all(isinstance(item, str) for item in parts)
    return "\n".join(parts)
