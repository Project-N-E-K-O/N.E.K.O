"""Material drift GPU fix: the .chat-window dye drift runs on the compositor.

Animating ``background-position`` on the chat window repainted the entire window
(9 background layers + 14 box-shadow layers) at display refresh rate forever,
which pegged laptop GPUs (RTX 4060 fully loaded). The fix keeps the visuals and
moves the dye layer to a ``::after`` animated with ``transform: translateX()``
(compositor-only). These tests pin the contract:

* the backend emits the geometry (``--nts-mt-drift-x/-h/-shift``) and the
  compositor animation (``--nts-mt-anim-x``) alongside the legacy capsule
  variables, and turns them off together;
* the loader CSS keeps the ``::after`` + keyframes wiring and no longer
  animates ``.chat-window`` itself.

The compact capsule (54 px tall) keeps the old background-position mechanism:
its repaint area is negligible.
"""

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
    for vars in (light, dark):
        # Geometry: the two parts of --nts-mt-drift-size, split so the ::after
        # overlay (width drift-x, background-size 100% x drift-h) reproduces the
        # old layer-9 rendering exactly.
        assert vars["--nts-mt-drift-x"].endswith("%")
        assert vars["--nts-mt-drift-h"].endswith("%")
        assert vars["--nts-mt-drift-size"] == f"{vars['--nts-mt-drift-x']} {vars['--nts-mt-drift-h']}"
        # translateX by the overlay's own overflow lands on the old
        # background-position 0% 50% -> 100% 50% travel at the 50% keyframe.
        width = float(vars["--nts-mt-drift-x"].rstrip("%"))
        shift = float(vars["--nts-mt-drift-shift"].rstrip("%"))
        assert shift == pytest.approx(-(width - 100.0) / width * 100.0, abs=1e-6)
        assert shift < 0 or width == 100.0
        # The compositor animation mirrors the legacy one (duration/easing), only
        # the keyframes name differs.
        assert vars["--nts-mt-anim"].startswith("nts-mt-drift ")
        assert vars["--nts-mt-anim-x"].startswith("nts-mt-drift-x ")
        assert vars["--nts-mt-anim"].split(" ", 1)[1] == vars["--nts-mt-anim-x"].split(" ", 1)[1]
        assert vars["--nts-mt-anim-x"].endswith(" infinite")


@pytest.mark.unit
@pytest.mark.parametrize("quality", ["saver", "balanced", "high", "ultra"])
def test_quality_tiers_keep_both_drift_switches_consistent(quality):
    light, dark = _compile_default()
    for vars in (light, dark):
        ts_materials.apply_quality(vars, quality)
        # saver kills the drift; the other tiers keep it -- but in every case the
        # legacy and the compositor animation must agree, otherwise one surface
        # (capsule or window) keeps animating while the other stops.
        assert (vars["--nts-mt-anim"] == "none") == (vars["--nts-mt-anim-x"] == "none")


@pytest.mark.unit
@pytest.mark.parametrize("animation", [{"animation": False}, {"reducedMotion": True}])
def test_motion_switches_stop_both_drift_animations(animation):
    raw = ts_materials.default_materials()
    raw["enabled"] = True
    raw.setdefault("animation", {}).update(animation)
    clean, _warnings = ts_materials.normalize_materials(raw)
    light, dark = ts_materials.compile_materials(clean)
    for vars in (light, dark):
        assert vars["--nts-mt-anim"] == "none"
        assert vars["--nts-mt-anim-x"] == "none"
        # Static geometry still ships: the ::after renders a static dye layer.
        assert vars["--nts-mt-drift-x"].endswith("%")


@pytest.mark.unit
def test_loader_css_moves_window_drift_to_compositor_transform():
    css = _loader_material_css()
    # The compositor drift layer and its keyframes exist.
    assert ":root[data-nts-mt]:root:root:root:root:root body .chat-window::after {" in css
    assert "animation: var(--nts-mt-anim-x, none) !important;" in css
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
def test_loader_css_no_longer_animates_the_window_background_position():
    css = _loader_material_css()
    # The legacy background-position drift now targets only the 54px capsule.
    legacy = ":root[data-nts-mt] .compact-chat-surface-frame {\n  animation: var(--nts-mt-anim) !important;\n}"
    assert legacy in css
    gone = ":root[data-nts-mt] .chat-window {\n  animation: var(--nts-mt-anim) !important;\n}"
    assert gone not in css
    # And the window element no longer paints the dye layer in its own stack.
    window_override = css[
        css.index(":root[data-nts-mt]:root:root:root:root:root body .chat-window {") :
        css.index("}", css.index(":root[data-nts-mt]:root:root:root:root:root body .chat-window {"))
    ]
    assert "var(--nts-mt-dye)" not in window_override


@pytest.mark.unit
def test_loader_css_guards_the_compositor_drift_layer():
    css = _loader_material_css()
    # Compact chat: the outer window is transparent, the drift layer must die.
    assert '#react-chat-window-shell[data-chat-surface-mode="compact"] .chat-window::after {' in css
    assert css.count("content: none !important;") >= 2
    # No backdrop blur -> no containing block for the absolute overlay: kill it.
    assert "body .chat-window::after {\n    content: none !important;\n    animation: none !important;\n  }" in css
    # System reduced motion stops the transform animation too (mirrored head).
    assert ":root[data-nts-mt]:root:root:root:root:root body .chat-window::after { animation: none !important; }" in css
    # Hidden windows pause the drift like the FX animations.
    assert ":root[data-nts-paused]:root:root:root:root:root:root:root body .chat-window::after {" in css


def _loader_material_css():
    """Join the loader's MATERIAL_CSS array the way the browser receives it."""
    import re

    source = _LOADER_JS.read_text(encoding="utf-8")
    match = re.search(r"var MATERIAL_CSS = (\[[\s\S]*?\])\s*\.\s*join\('\\n'\)", source)
    assert match, "MATERIAL_CSS array not found in the loader script"
    # The JS array mixes string items with // line comments and /* ... */ block
    # comments (specificity rationale notes). Python's eval only wants the
    # strings. Strings are always single-line and start with a quote, comment
    # lines start with // or /* unquoted, so a small line state machine strips
    # exactly the comments and never the quoted '/* ---- */' banner strings.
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
    return "\n".join(eval("\n".join(kept)))
