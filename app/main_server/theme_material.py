# -*- coding: utf-8 -*-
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

"""Host-side material compiler for ``.neko-theme`` packages.

Ported from the neko-theme-studio plugin's ``materials.py`` (pure
computation only, no plugin state). A package's ``material`` section carries
just a preset and a quality tier; this module expands them into the CSS
custom properties that the host styles consume, so the plugin never ships
compiled CSS and the channel between plugin and host stays pure data.

Deliberate differences from the plugin compiler:

* No user parameter overrides, no per-component overrides and no custom
  presets: package input is ``(preset, quality)`` only.
* The compiled output is filtered down to the variables the host CSS
  actually consumes (see ``PUBLISHED_VAR_NAMES``); everything else the
  plugin compiler emits is dropped.
* Host-side safety clamps are applied to the published values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

MATERIAL_VERSION = 1
QUALITY_MODES = ("saver", "balanced", "high", "ultra")
PRESET_IDS = ("clear", "frosted", "liquid", "smoke", "soft", "prism")

EASINGS = ("ease", "linear", "ease-in", "ease-out", "ease-in-out")
BLUR_LEVELS = {"low": 1, "medium": 2, "high": 3, "ultra": 4}
SECTIONS = ("global", "lighting", "refraction", "surface", "animation")

_KEYWORD_COLORS = {
    "transparent": (0, 0, 0, 0.0),
    "white": (255, 255, 255, 1.0),
    "black": (0, 0, 0, 1.0),
}
_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_RGB_RE = re.compile(
    r"^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*([0-9.]+)\s*)?\)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Param:
    key: str
    section: str
    kind: str
    default: Any
    minimum: float = 0.0
    maximum: float = 100.0
    choices: tuple[str, ...] = ()


_RAW_PARAMS: tuple[Param, ...] = (
    # global
    Param("opacity", "global", "number", 0.58, 0.0, 1.0),
    Param("tint", "global", "color", "#ffffff"),
    Param("tintStrength", "global", "number", 0.35, 0.0, 1.0),
    Param("blur", "global", "px", 22, 0.0, 60.0),
    Param("blurLevel", "global", "enum", "medium", 0.0, 100.0, ("low", "medium", "high", "ultra")),
    Param("saturation", "global", "percent", 165, 0.0, 300.0),
    Param("brightness", "global", "percent", 105, 0.0, 200.0),
    Param("dyePrimary", "global", "color", "#7dd3fc"),
    Param("dyeSecondary", "global", "color", "#a78bfa"),
    Param("dyeStrength", "global", "number", 0.28, 0.0, 1.0),
    Param("dyeWarmth", "global", "number", 0.0, -100.0, 100.0),
    Param("dyeAlpha", "global", "number", 0.45, 0.0, 1.0),
    Param("dyeGradient", "global", "number", 0.4, 0.0, 1.0),
    # lighting
    Param("edgeIntensity", "lighting", "number", 0.4, 0.0, 1.0),
    Param("edgeWidth", "lighting", "px", 1, 0.0, 8.0),
    Param("edgeAlpha", "lighting", "number", 0.35, 0.0, 1.0),
    Param("edgeColor", "lighting", "color", "#ffffff"),
    Param("edgeTop", "lighting", "number", 0.9, 0.0, 1.0),
    Param("edgeBottom", "lighting", "number", 0.2, 0.0, 1.0),
    Param("edgeLeft", "lighting", "number", 0.25, 0.0, 1.0),
    Param("edgeRight", "lighting", "number", 0.25, 0.0, 1.0),
    Param("edgeFade", "lighting", "percent", 70, 0.0, 100.0),
    Param("innerIntensity", "lighting", "number", 0.35, 0.0, 1.0),
    Param("innerAlpha", "lighting", "number", 0.3, 0.0, 1.0),
    Param("innerRange", "lighting", "percent", 55, 0.0, 100.0),
    Param("innerPos", "lighting", "percent", 30, 0.0, 100.0),
    Param("innerSoftness", "lighting", "percent", 60, 0.0, 100.0),
    Param("innerDouble", "lighting", "bool", False),
    Param("ambientIntensity", "lighting", "number", 0.25, 0.0, 1.0),
    Param("ambientColor", "lighting", "color", "#cfe8ff"),
    Param("ambientDirection", "lighting", "deg", 135, 0.0, 360.0),
    Param("ambientRange", "lighting", "percent", 60, 0.0, 100.0),
    Param("ambientBlur", "lighting", "px", 24, 0.0, 60.0),
    Param("ambientAlpha", "lighting", "number", 0.25, 0.0, 1.0),
    Param("dynamic", "lighting", "bool", True),
    Param("dynamicSpeed", "lighting", "number", 6.0, 0.5, 30.0),
    Param("dynamicIntensity", "lighting", "number", 0.3, 0.0, 1.0),
    Param("dynamicRange", "lighting", "percent", 45, 0.0, 100.0),
    Param("mouseFollow", "lighting", "number", 0.5, 0.0, 1.0),
    Param("mouseDelay", "lighting", "ms", 120, 0.0, 800.0),
    Param("dynamicReflect", "lighting", "bool", True),
    # refraction
    Param("refractStrength", "refraction", "number", 0.2, 0.0, 1.0),
    Param("refractRange", "refraction", "percent", 40, 0.0, 100.0),
    Param("refractEdge", "refraction", "px", 6, 0.0, 20.0),
    Param("refractBlur", "refraction", "px", 18, 0.0, 60.0),
    Param("refractAlpha", "refraction", "number", 0.3, 0.0, 1.0),
    Param("refractLocal", "refraction", "number", 0.5, 0.0, 1.0),
    Param("dispStrength", "refraction", "number", 0.12, 0.0, 1.0),
    Param("dispRange", "refraction", "percent", 30, 0.0, 100.0),
    Param("dispAlpha", "refraction", "number", 0.25, 0.0, 1.0),
    Param("dispShift", "refraction", "px", 4, 0.0, 30.0),
    Param("dispWidth", "refraction", "px", 2, 0.0, 10.0),
    Param("liquid", "refraction", "bool", True),
    Param("liquidAmp", "refraction", "px", 4, 0.0, 24.0),
    Param("liquidSpeed", "refraction", "number", 9, 2.0, 30.0),
    Param("liquidRange", "refraction", "percent", 50, 0.0, 100.0),
    Param("liquidSmooth", "refraction", "percent", 70, 0.0, 100.0),
    Param("liquidStrength", "refraction", "number", 0.35, 0.0, 1.0),
    # surface
    Param("noise", "surface", "bool", False),
    Param("noiseStrength", "surface", "number", 0.18, 0.0, 1.0),
    Param("noiseSize", "surface", "px", 3, 1.0, 24.0),
    Param("noiseAlpha", "surface", "number", 0.2, 0.0, 1.0),
    Param("noiseDensity", "surface", "percent", 50, 0.0, 100.0),
    Param("radius", "surface", "px", 20, 0.0, 40.0),
    Param("radiusCard", "surface", "px", 20, 0.0, 40.0),
    Param("radiusButton", "surface", "px", 13, 0.0, 40.0),
    Param("radiusDialog", "surface", "px", 24, 0.0, 40.0),
    Param("radiusInput", "surface", "px", 16, 0.0, 40.0),
    Param("borderWidth", "surface", "px", 1, 0.0, 8.0),
    Param("borderAlpha", "surface", "number", 0.42, 0.0, 1.0),
    Param("shadowStrength", "surface", "number", 0.35, 0.0, 1.0),
    Param("shadowSpread", "surface", "px", 0, 0.0, 40.0),
    Param("shadowDistance", "surface", "px", 8, 0.0, 40.0),
    Param("shadowBlur", "surface", "px", 24, 0.0, 60.0),
    Param("innerShadow", "surface", "bool", False),
    Param("innerShadowStrength", "surface", "number", 0.25, 0.0, 1.0),
    # animation
    Param("animation", "animation", "bool", True),
    Param("enterDuration", "animation", "ms", 260, 0.0, 2000.0),
    Param("exitDuration", "animation", "ms", 180, 0.0, 2000.0),
    Param("hoverDuration", "animation", "ms", 140, 0.0, 2000.0),
    Param("pressDuration", "animation", "ms", 90, 0.0, 2000.0),
    Param("expandDuration", "animation", "ms", 220, 0.0, 2000.0),
    Param("easing", "animation", "enum", "ease-out", 0.0, 100.0, EASINGS),
    Param("hover", "animation", "number", 0.4, 0.0, 1.0),
    Param("press", "animation", "number", 0.6, 0.0, 1.0),
    Param("spotlight", "animation", "bool", True),
    Param("spotRadius", "animation", "px", 240, 0.0, 600.0),
    Param("spotIntensity", "animation", "number", 0.35, 0.0, 1.0),
    Param("spotSpeed", "animation", "percent", 60, 0.0, 100.0),
    Param("reducedMotion", "animation", "bool", False),
)

PARAMS: tuple[Param, ...] = _RAW_PARAMS
PARAM_BY_KEY: dict[str, Param] = {param.key: param for param in PARAMS}
PARAMS_BY_SECTION: dict[str, tuple[Param, ...]] = {
    section: tuple(param for param in PARAMS if param.section == section) for section in SECTIONS
}


def _kebab(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "-", name).lower()


def var_name(param: Param) -> str:
    """Material param -> compiler variable name (opacity -> --nts-mt-opacity)."""
    return "--nts-mt-" + _kebab(param.key)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


# Three anchors: ease (slow start) -> ease-in-out (symmetric) -> linear (constant speed).
_EASE_LOW = (0.25, 0.1, 0.25, 1.0)
_EASE_MID = (0.42, 0.0, 0.58, 1.0)
_EASE_TOP = (0.0, 0.0, 1.0, 1.0)


def _ease_curve(smooth: float) -> str:
    """Map a 0-1 smoothness onto a continuous cubic-bezier."""
    t = _clamp(float(smooth), 0.0, 1.0)
    if t <= 0.5:
        one, two, part = _EASE_LOW, _EASE_MID, t / 0.5
    else:
        one, two, part = _EASE_MID, _EASE_TOP, (t - 0.5) / 0.5
    pts = [round(one[i] + (two[i] - one[i]) * part, 3) for i in range(4)]
    return "cubic-bezier(" + ", ".join(f"{v:g}" for v in pts) + ")"


def _parse_color(raw: Any) -> tuple[int, int, int, float] | None:
    """Parse #rgb / #rrggbb / rgb() / rgba() / a color keyword into an RGBA tuple."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    keyword = _KEYWORD_COLORS.get(text.lower())
    if keyword is not None:
        return keyword
    if _HEX_RE.match(text):
        body = text[1:]
        if len(body) in (3, 4):
            body = "".join(ch * 2 for ch in body)
        r, g, b = (int(body[i : i + 2], 16) for i in (0, 2, 4))
        alpha = int(body[6:8], 16) / 255 if len(body) == 8 else 1.0
        return r, g, b, alpha
    match = _RGB_RE.match(text)
    if match:
        r, g, b = (int(match.group(i)) for i in (1, 2, 3))
        if any(v > 255 for v in (r, g, b)):
            return None
        try:
            alpha = float(match.group(4)) if match.group(4) is not None else 1.0
        except ValueError:
            return None
        return r, g, b, _clamp(alpha, 0.0, 1.0)
    return None


def _rgba(rgb: tuple[int, int, int, float], alpha: float) -> str:
    r, g, b, base_alpha = rgb
    return f"rgba({r}, {g}, {b}, {round(_clamp(alpha * base_alpha, 0.0, 1.0), 3)})"


def _mix_rgb(one: tuple[int, int, int, float], two: tuple[int, int, int, float], ratio: float) -> tuple[int, int, int, float]:
    """Mix the RGB of ``one`` towards ``two`` by ``ratio`` (0-1); the alpha of ``one`` is kept."""
    t = _clamp(float(ratio), 0.0, 1.0)
    return (
        int(round(one[0] * (1.0 - t) + two[0] * t)),
        int(round(one[1] * (1.0 - t) + two[1] * t)),
        int(round(one[2] * (1.0 - t) + two[2] * t)),
        one[3],
    )


def _css_value(param: Param, value: Any) -> str:
    """Compile a param value into a CSS literal (without the variable name)."""
    kind = param.kind
    if kind == "bool":
        return "1" if value else "0"
    if kind == "enum":
        if param.key == "blurLevel":
            return str(BLUR_LEVELS.get(str(value), 2))
        return str(value)
    if kind == "number":
        return f"{round(float(value), 3):g}"
    if kind == "px":
        return f"{round(float(value), 2):g}px"
    if kind == "percent":
        return f"{round(float(value), 2):g}%"
    if kind == "deg":
        return f"{round(float(value), 2):g}deg"
    if kind == "ms":
        return f"{round(float(value), 0):g}ms"
    if kind == "color":
        rgb = _parse_color(value)
        if rgb is None:
            return "transparent"
        return f"rgba({rgb[0]}, {rgb[1]}, {rgb[2]}, {round(rgb[3], 3)})"
    return str(value)


def _section_defaults(section: str) -> dict[str, Any]:
    return {param.key: param.default for param in PARAMS_BY_SECTION[section]}


def _blank_params() -> dict[str, dict[str, Any]]:
    return {section: _section_defaults(section) for section in SECTIONS}


def _preset(**overrides: Any) -> dict[str, dict[str, Any]]:
    """Fill all five sections with defaults, then apply overrides."""
    params = _blank_params()
    for key, value in overrides.items():
        param = PARAM_BY_KEY.get(key)
        if param is None:
            continue
        params[param.section][key] = value
    return params


PRESETS: dict[str, dict[str, dict[str, Any]]] = {
    "clear": _preset(
        opacity=0.38, tintStrength=0.18, blur=12, blurLevel="low", saturation=120, brightness=108,
        dyeStrength=0.12, dyeAlpha=0.25, dyeGradient=0.2,
        edgeIntensity=0.3, edgeAlpha=0.22, edgeWidth=1, edgeTop=0.5, edgeBottom=0.12,
        innerIntensity=0.22, innerAlpha=0.16, ambientIntensity=0.12,
        refractStrength=0.08, dispStrength=0.03, liquidStrength=0.12,
        noise=False, borderAlpha=0.22, shadowStrength=0.18, shadowBlur=18,
        dynamic=True, dynamicIntensity=0.18, mouseFollow=0.35, spotlight=True, spotIntensity=0.22,
    ),
    "frosted": _preset(
        opacity=0.72, tintStrength=0.35, blur=18, blurLevel="medium", saturation=140, brightness=105,
        dyeStrength=0.28, dyeAlpha=0.45, dyeGradient=0.4,
        edgeIntensity=0.4, edgeAlpha=0.35, edgeWidth=1, edgeTop=0.6, edgeBottom=0.2,
        innerIntensity=0.35, innerAlpha=0.3, ambientIntensity=0.25,
        refractStrength=0.2, dispStrength=0.12, liquidStrength=0.35,
        noise=False, borderAlpha=0.35, shadowStrength=0.35, shadowBlur=24,
        dynamic=True, dynamicIntensity=0.3, mouseFollow=0.5, spotlight=True, spotIntensity=0.35,
    ),
    "liquid": _preset(
        # Apple Liquid Glass look: low opacity + highly saturated backdrop blur + a very strong
        # top specular line + visible inner glow and bottom refraction rim + large radii.
        opacity=0.34, tintStrength=0.5, blur=30, blurLevel="high", saturation=200, brightness=108,
        dyeStrength=0.55, dyeAlpha=0.5, dyeGradient=0.85,
        dyePrimary="#bfe8ff", dyeSecondary="#d8c8ff",
        edgeIntensity=0.9, edgeAlpha=0.62, edgeWidth=1, edgeTop=1.0, edgeBottom=0.22,
        edgeLeft=0.3, edgeRight=0.3, edgeFade=82,
        innerIntensity=0.6, innerAlpha=0.6, innerRange=62, innerPos=22, innerSoftness=78, innerDouble=True,
        ambientIntensity=0.45, ambientColor="#dfefff", ambientDirection=150,
        ambientRange=72, ambientBlur=34, ambientAlpha=0.4,
        dynamic=True, dynamicSpeed=4, dynamicIntensity=0.5, dynamicRange=60,
        mouseFollow=0.8, mouseDelay=90,
        refractStrength=0.55, refractRange=62, refractEdge=12, refractBlur=26,
        refractAlpha=0.5, refractLocal=0.75,
        dispStrength=0.22, dispRange=42, dispAlpha=0.32, dispShift=3, dispWidth=1.5,
        liquid=True, liquidAmp=9, liquidSpeed=5, liquidRange=78, liquidSmooth=85, liquidStrength=0.7,
        radius=26, radiusCard=24, radiusButton=16, radiusDialog=30, radiusInput=20,
        borderWidth=1, borderAlpha=0.55, shadowStrength=0.55, shadowSpread=2,
        shadowDistance=14, shadowBlur=44,
        innerShadow=True, innerShadowStrength=0.2,
        enterDuration=300, exitDuration=220, hoverDuration=160, pressDuration=110, expandDuration=260,
        hover=0.55, press=0.75, spotRadius=300, spotIntensity=0.5, spotSpeed=72,
    ),
    "smoke": _preset(
        opacity=0.68, tintStrength=0.55, blur=26, blurLevel="high", saturation=70, brightness=82,
        dyeStrength=0.22, dyeAlpha=0.35, dyeGradient=0.3,
        dyePrimary="#94a3b8", dyeSecondary="#64748b",
        edgeIntensity=0.2, edgeAlpha=0.18, edgeWidth=1, edgeTop=0.3, edgeBottom=0.1,
        innerIntensity=0.18, innerAlpha=0.14, ambientIntensity=0.12,
        refractStrength=0.1, dispStrength=0.02, liquidStrength=0.15,
        noise=True, noiseStrength=0.3, noiseAlpha=0.24, noiseSize=2, noiseDensity=65,
        borderAlpha=0.25, shadowStrength=0.42, shadowDistance=10, shadowBlur=30,
        dynamic=True, dynamicIntensity=0.16, dynamicSpeed=10, mouseFollow=0.3, spotlight=True,
    ),
    "soft": _preset(
        opacity=0.8, tintStrength=0.42, blur=16, blurLevel="medium", saturation=125, brightness=108,
        dyeStrength=0.2, dyeAlpha=0.3, dyeGradient=0.28,
        dyePrimary="#fbcfe8", dyeSecondary="#fde68a",
        edgeIntensity=0.28, edgeAlpha=0.24, edgeWidth=1,
        innerIntensity=0.45, innerAlpha=0.34, innerRange=75, innerSoftness=85, innerDouble=True,
        ambientIntensity=0.22, ambientAlpha=0.2,
        refractStrength=0.12, dispStrength=0.04, liquidStrength=0.2,
        noise=False, radius=18, radiusCard=18, radiusButton=12, radiusDialog=20, radiusInput=14,
        borderAlpha=0.3, shadowStrength=0.28, shadowBlur=26, shadowDistance=6,
        dynamic=True, dynamicIntensity=0.2, mouseFollow=0.4, spotIntensity=0.28,
    ),
    "prism": _preset(
        opacity=0.52, tintStrength=0.3, blur=20, blurLevel="ultra", saturation=200, brightness=104,
        dyeStrength=0.6, dyeAlpha=0.55, dyeGradient=0.8,
        dyePrimary="#f472b6", dyeSecondary="#38bdf8",
        edgeIntensity=0.8, edgeAlpha=0.6, edgeWidth=2, edgeTop=0.9, edgeBottom=0.4,
        edgeLeft=0.5, edgeRight=0.5,
        innerIntensity=0.55, innerAlpha=0.45, innerDouble=True,
        ambientIntensity=0.5, ambientAlpha=0.4, ambientBlur=30,
        refractStrength=0.6, refractRange=60, refractEdge=10, refractAlpha=0.5,
        dispStrength=0.55, dispRange=45, dispAlpha=0.45, dispShift=9, dispWidth=4,
        liquidStrength=0.4, liquidAmp=5, liquidSpeed=6,
        borderAlpha=0.5, shadowStrength=0.34, shadowBlur=32,
        dynamic=True, dynamicIntensity=0.5, dynamicSpeed=4, mouseFollow=0.8, spotlight=True, spotIntensity=0.5,
    ),
}


def resolve_section(materials: dict[str, Any], section: str, dark: bool) -> dict[str, Any]:
    """Return the **effective values** of a section in a given mode (keys missing in dark inherit from light)."""
    light = materials.get(section) or {}
    if not dark:
        return dict(light)
    out = dict(light)
    dark_section = (materials.get("dark") or {}).get(section) or {}
    out.update(dark_section)
    return out


def _scale_px(value: str, factor: float) -> str:
    """Scale a literal like '18px' by ``factor``; non-px values are returned unchanged."""
    if not isinstance(value, str) or not value.endswith("px"):
        return value
    try:
        number = float(value[:-2])
    except ValueError:
        return value
    return f"{round(number * factor, 2):g}px"


def _boost_alpha(value: str, factor: float) -> str:
    """Scale up the ``a`` of 'rgba(r, g, b, a)' by ``factor`` (clamped to 1)."""
    if not isinstance(value, str) or not value.startswith("rgba("):
        return value
    body = value[5:-1].split(",")
    if len(body) != 4:
        return value
    try:
        alpha = float(body[3])
    except ValueError:
        return value
    body[3] = f" {round(_clamp(alpha * factor, 0.0, 1.0), 3):g}"
    return "rgba(" + ",".join(body) + ")"


def apply_quality(target: dict[str, str], quality: str) -> None:
    """Apply a substantive downgrade/upgrade per quality tier.

    * saver: halve blur and turn off refraction dispersion / dynamic lighting / liquid
      deformation / noise / spotlight -- these dominate per-frame repaint and
      backdrop-filter cost, so scrolling gets noticeably smoother.
    * balanced: factory values, no extra processing.
    * high: ambient reflection and inner highlight one step stronger, finer shadows.
    * ultra: keep everything (refraction / dispersion / dynamic reflection run as the user set them).
    """
    if quality == "saver":
        for key in ("--nts-mt-blur", "--nts-mt-refract-blur", "--nts-mt-ambient-blur"):
            if key in target:
                target[key] = _scale_px(target[key], 0.5)
        if "--nts-mt-shadow-blur" in target:
            target["--nts-mt-shadow-blur"] = _scale_px(target["--nts-mt-shadow-blur"], 0.7)
        # Transparent + per-frame effects off: use fully transparent instead of "present but faint".
        for key in ("--nts-mt-disp",):
            target[key] = "rgba(0, 0, 0, 0)"
        for key in ("--nts-mt-dynamic", "--nts-mt-dynamic-reflect", "--nts-mt-liquid",
                    "--nts-mt-noise", "--nts-mt-spotlight"):
            target[key] = "0"
        # The infinitely looping liquid drift is the main cost saver mode must cut.
        target["--nts-mt-anim"] = "none"
        target["--nts-mt-anim-x"] = "none"
        target["--nts-mt-will-change"] = "auto"
        # The glass surface is painted from stacked background layers. Making variables transparent
        # only means "painted but invisible" -- saver must really paint fewer layers.
        for key in ("--nts-mt-inner-img", "--nts-mt-inner2", "--nts-mt-sheen-img", "--nts-mt-noise-img",
                    "--nts-mt-ambient-img", "--nts-mt-spot"):
            if key in target:
                target[key] = "none"
    elif quality == "high":
        # Stronger layered highlights, finer shadows.
        for key in ("--nts-mt-ambient", "--nts-mt-inner", "--nts-mt-edge"):
            if key in target:
                target[key] = _boost_alpha(target[key], 1.15)
        if "--nts-mt-shadow-blur" in target:
            target["--nts-mt-shadow-blur"] = _scale_px(target["--nts-mt-shadow-blur"], 0.85)
    elif quality == "ultra":
        # Ultra must differ visibly from balanced: more blur, wider dispersion and stronger highlights.
        for key in ("--nts-mt-ambient", "--nts-mt-inner", "--nts-mt-edge"):
            if key in target:
                target[key] = _boost_alpha(target[key], 1.3)
        for key in ("--nts-mt-blur", "--nts-mt-disp-blur", "--nts-mt-refract-blur"):
            if key in target:
                target[key] = _scale_px(target[key], 1.15)
        if "--nts-mt-shadow-blur" in target:
            target["--nts-mt-shadow-blur"] = _scale_px(target["--nts-mt-shadow-blur"], 1.15)


def compile_materials(materials: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """Materials -> --nts-mt-* variables (one set for light, one for dark).

    The output is **complete values** (colors already carry alpha, shadows are already
    assembled shorthands); the loader only concatenates strings and never recomputes
    numbers -- so the plugin preview and the app windows cannot drift apart.
    """
    light: dict[str, str] = {}
    dark: dict[str, str] = {}

    for section in SECTIONS:
        light_values = resolve_section(materials, section, dark=False)
        dark_values = resolve_section(materials, section, dark=True)
        for param in PARAMS_BY_SECTION[section]:
            light[var_name(param)] = _css_value(param, light_values.get(param.key, param.default))
            dark[var_name(param)] = _css_value(param, dark_values.get(param.key, param.default))

    for target, dark_mode in ((light, False), (dark, True)):
        values = resolve_section(materials, "global", dark_mode)
        tint = _parse_color(values.get("tint")) or (255, 255, 255, 1.0)
        if dark_mode:
            # In dark themes the glass base must be darkened: host dark-theme text is light, and if
            # the glass base is still white, higher opacity gives light text on white, which is
            # unreadable. Mix in dark gray rather than pure black -- the user's dye must still show.
            tint = _mix_rgb(tint, (16, 20, 28, 1.0), 0.62)
        opacity = float(values.get("opacity", 0.72))
        tint_strength = float(values.get("tintStrength", 0.35))
        target["--nts-mt-bg"] = _rgba(tint, opacity * tint_strength)

        dye_a = _parse_color(values.get("dyePrimary")) or (125, 211, 252, 1.0)
        dye_b = _parse_color(values.get("dyeSecondary")) or (167, 139, 250, 1.0)
        # Warmth modifies the dye itself: the background layer has no clean place for hue-rotate.
        warmth = _clamp(float(values.get("dyeWarmth", 0.0)), -100.0, 100.0) / 100.0
        if warmth > 0.0:
            dye_a = _mix_rgb(dye_a, (255, 150, 92, 1.0), warmth * 0.45)
            dye_b = _mix_rgb(dye_b, (255, 176, 120, 1.0), warmth * 0.35)
        elif warmth < 0.0:
            dye_a = _mix_rgb(dye_a, (96, 176, 255, 1.0), -warmth * 0.45)
            dye_b = _mix_rgb(dye_b, (140, 200, 255, 1.0), -warmth * 0.35)
        strength = float(values.get("dyeStrength", 0.28))
        alpha = float(values.get("dyeAlpha", 0.45))
        gradient = float(values.get("dyeGradient", 0.4))
        # Liquid strength also scales dye density: the stronger the liquid, the more visible the dye.
        liq_strength = _clamp(float(resolve_section(materials, "refraction", dark_mode).get("liquidStrength", 0.35)), 0.0, 1.0)
        liquid_gain = 0.55 + liq_strength * 0.9
        if strength <= 0.001 or alpha <= 0.001:
            target["--nts-mt-dye"] = "none"
        else:
            a1 = alpha * strength * liquid_gain
            a2 = alpha * strength * (1.0 - gradient * 0.55) * liquid_gain
            target["--nts-mt-dye"] = (
                f"linear-gradient(135deg, {_rgba(dye_a, a1)}, {_rgba(dye_b, a2)})"
            )

    for target, dark_mode in ((light, False), (dark, True)):
        values = resolve_section(materials, "lighting", dark_mode)
        edge = _parse_color(values.get("edgeColor")) or (255, 255, 255, 1.0)
        edge_alpha = float(values.get("edgeAlpha", 0.35)) * float(values.get("edgeIntensity", 0.4))
        target["--nts-mt-edge"] = _rgba(edge, edge_alpha)
        ambient = _parse_color(values.get("ambientColor")) or (207, 232, 255, 1.0)
        ambient_alpha = float(values.get("ambientAlpha", 0.25)) * float(values.get("ambientIntensity", 0.25))
        target["--nts-mt-ambient"] = _rgba(ambient, ambient_alpha)
        inner_alpha = float(values.get("innerAlpha", 0.3)) * float(values.get("innerIntensity", 0.35))
        target["--nts-mt-inner"] = _rgba(edge, inner_alpha)

    for target, dark_mode in ((light, False), (dark, True)):
        values = resolve_section(materials, "surface", dark_mode)
        strength = float(values.get("shadowStrength", 0.35))
        distance = float(values.get("shadowDistance", 8.0))
        blur = float(values.get("shadowBlur", 24.0))
        spread = float(values.get("shadowSpread", 0.0))
        if strength <= 0.001:
            # box-shadow is a comma-separated multi-layer declaration; a none in any layer
            # invalidates the whole thing, so "no shadow" must be a valid transparent layer.
            target["--nts-mt-shadow"] = "0 0 0 rgba(0, 0, 0, 0)"
        else:
            target["--nts-mt-shadow"] = (
                f"0 {round(distance, 2):g}px {round(blur, 2):g}px {round(spread, 2):g}px "
                f"rgba(0, 0, 0, {round(strength * 0.45, 3)})"
            )
        if not values.get("innerShadow"):
            target["--nts-mt-inset"] = "inset 0 0 0 rgba(0, 0, 0, 0)"
        else:
            inner = float(values.get("innerShadowStrength", 0.25))
            target["--nts-mt-inset"] = (
                f"inset 0 0 {round(blur * 0.6, 2):g}px rgba(0, 0, 0, {round(inner * 0.5, 3)})"
            )
        target["--nts-mt-border"] = _rgba((255, 255, 255, 1.0), float(values.get("borderAlpha", 0.35)))

    for target, dark_mode in ((light, False), (dark, True)):
        values = resolve_section(materials, "refraction", dark_mode)
        refract_alpha = float(values.get("refractAlpha", 0.3)) * float(values.get("refractStrength", 0.2))
        target["--nts-mt-refract-tint"] = _rgba((255, 255, 255, 1.0), refract_alpha)
        disp = float(values.get("dispStrength", 0.12)) * float(values.get("dispAlpha", 0.25))
        target["--nts-mt-disp"] = _rgba((140, 200, 255, 1.0), disp)
        target["--nts-mt-liquid-alpha"] = str(round(float(values.get("liquidStrength", 0.35)), 3))

    # Derived variables: CSS needs "precomputed" composite values so the stylesheet does no
    # color/duration math. Toggle params (noise, spotlight, dynamic reflection, reduced motion)
    # emit inert values when off, CSS needs no conditionals, and alpha=0 elements no longer burn
    # GPU by still being composited every frame.
    for target, dark_mode in ((light, False), (dark, True)):
        lig = resolve_section(materials, "lighting", dark_mode)
        edge_color = _parse_color(lig.get("edgeColor")) or (255, 255, 255, 1.0)
        edge_base = float(lig.get("edgeAlpha", 0.35)) * float(lig.get("edgeIntensity", 0.4))
        for side, side_key in (("t", "edgeTop"), ("b", "edgeBottom"), ("l", "edgeLeft"), ("r", "edgeRight")):
            target["--nts-mt-edge-" + side] = _rgba(edge_color, edge_base * float(lig.get(side_key, 0.25)))
        if lig.get("innerDouble"):
            # The second highlight sits in the opposite inner corner to convey double-layer glass.
            target["--nts-mt-inner2"] = (
                "radial-gradient(circle at 28% 24%, "
                + _rgba(edge_color, edge_base * 0.5)
                + " 0%, rgba(0, 0, 0, 0) 58%)"
            )
        else:
            target["--nts-mt-inner2"] = "none"
        liq = resolve_section(materials, "refraction", dark_mode)
        # dynamicReflect off = hide ambient reflection (more thorough than just stopping the animation).
        if not lig.get("dynamicReflect"):
            target["--nts-mt-ambient"] = "rgba(0, 0, 0, 0)"
        liquid_on = bool(liq.get("liquid"))
        dynamic_on = bool(lig.get("dynamic"))
        # Drift geometry, computed once here and reused by --nts-mt-drift-size below. The big
        # .chat-window surface no longer animates background-position (that repaints the whole
        # window at display refresh rate forever); its dye layer lives on a ::after that the
        # loader moves with a compositor-only transform, which needs the two components of
        # drift-size as separate values plus the equivalent translateX.
        dyn_range = _clamp(float(lig.get("dynamicRange", 45.0)), 0.0, 200.0)
        liq_range = _clamp(float(liq.get("liquidRange", 50.0)), 0.0, 200.0)
        drift_w = round(_clamp(100.0 + dyn_range, 100.0, 320.0), 1)
        drift_h = round(_clamp(100.0 + liq_range * 0.6, 100.0, 320.0), 1)
        target["--nts-mt-drift-x"] = f"{drift_w:g}%"
        target["--nts-mt-drift-h"] = f"{drift_h:g}%"
        # translateX of the overlay by its own overflow (drift_w - 100)% of the window width:
        # at the 50% keyframe the overlay's right edge lands exactly on the window's right edge.
        drift_shift = round(-(drift_w - 100.0) / drift_w * 100.0, 6) + 0.0
        target["--nts-mt-drift-shift"] = f"{drift_shift:.6f}%"
        target["--nts-mt-anim-x"] = "none"
        target["--nts-mt-will-change"] = "auto"
        if liquid_on or dynamic_on:
            # Duration of one drift cycle: 120 / speed. The old 30 / speed gave 5s cycles and the
            # glass surface looked wind-blown; Apple's "almost still flow" needs 20s or more.
            liquid_dur = _clamp(120.0 / max(0.5, float(liq.get("liquidSpeed", 9.0))), 10.0, 90.0)
            dynamic_dur = _clamp(120.0 / max(0.5, float(lig.get("dynamicSpeed", 6.0))), 10.0, 90.0)
            if liquid_on and dynamic_on:
                dur = min(liquid_dur, dynamic_dur)
            else:
                dur = liquid_dur if liquid_on else dynamic_dur
            smooth = _clamp(float(liq.get("liquidSmooth", 70.0)) / 100.0, 0.0, 1.0)
            # Smoothness is a continuous 0-100 slider and cannot have just three steps.
            ease = _ease_curve(smooth)
            target["--nts-mt-anim"] = f"nts-mt-drift {round(dur, 2):g}s {ease} infinite"
            # Same duration/easing, but the keyframes translate the ::after layer (compositor)
            # instead of repainting the window. The tiny compact capsule keeps --nts-mt-anim;
            # the big .chat-window consumes --nts-mt-anim-x.
            if target["--nts-mt-dye"] != "none" and drift_w > 100.0:
                target["--nts-mt-anim-x"] = f"nts-mt-drift-x {round(dur, 2):g}s {ease} infinite"
                target["--nts-mt-will-change"] = "transform"
        else:
            target["--nts-mt-anim"] = "none"

        surf = resolve_section(materials, "surface", dark_mode)
        if surf.get("noise"):
            noise_a = float(surf.get("noiseStrength", 0.18)) * float(surf.get("noiseAlpha", 0.2)) * 0.5
            density = _clamp(float(surf.get("noiseDensity", 50.0)) / 100.0, 0.0, 1.0)
            # Higher density means smaller gaps between grains at the same dot size.
            noise_gap = max(1.0, float(surf.get("noiseSize", 3.0)) * (1.6 - density))
            target["--nts-mt-noise-img"] = (
                "repeating-radial-gradient(circle at 50% 50%, "
                f"rgba(255, 255, 255, {round(noise_a, 3):g}) 0, rgba(0, 0, 0, 0) {round(noise_gap, 2):g}px)"
            )
        else:
            target["--nts-mt-noise-img"] = "none"

        anim = resolve_section(materials, "animation", dark_mode)
        if not anim.get("animation") or anim.get("reducedMotion"):
            for dur_key in ("enterDuration", "exitDuration", "hoverDuration", "pressDuration", "expandDuration"):
                target[var_name(PARAM_BY_KEY[dur_key])] = "0ms"
            # The panel's "disable animation / reduce motion" must also stop the drift animation,
            # not rely solely on the system-level prefers-reduced-motion.
            target["--nts-mt-anim"] = "none"
            target["--nts-mt-anim-x"] = "none"
            target["--nts-mt-will-change"] = "auto"
        if anim.get("spotlight"):
            spot_a = float(anim.get("spotIntensity", 0.35)) * 0.5
            # spotSpeed is a "spot radius multiplier" (faster = larger and softer), multiplied
            # onto the radius variable via calc, so spotRadius and spotSpeed both take effect.
            spot_speed = _clamp(float(anim.get("spotSpeed", 60.0)), 0.0, 100.0)
            spot_mult = round(0.55 + spot_speed / 100.0 * 0.85, 3)
            target["--nts-mt-spot"] = (
                "radial-gradient(circle calc(var(--nts-mt-spot-radius) * "
                + f"{spot_mult:g}"
                + ") at var(--nts-mt-mx, 50%) var(--nts-mt-my, 50%), "
                + f"rgba(255, 255, 255, {round(spot_a, 3):g}), rgba(0, 0, 0, 0) 70%)"
            )
        else:
            target["--nts-mt-spot"] = "none"

        # ---- v1.6.1 Liquid Glass optical layer ----
        # The Apple glass look is not "one outline" but five things stacked: a top specular line,
        # a soft glow band below it, a bottom rim darkened by refraction, a full-surface inner
        # glow, and slight edge dispersion.
        glb = resolve_section(materials, "global", dark_mode)
        refr = resolve_section(materials, "refraction", dark_mode)
        level_factor = {"low": 0.55, "medium": 1.0, "high": 1.65, "ultra": 2.35}.get(
            str(glb.get("blurLevel", "medium")), 1.0
        )
        base_blur = float(glb.get("blur", 18.0)) * level_factor
        target["--nts-mt-blur"] = f"{round(_clamp(base_blur, 0.0, 80.0), 2):g}px"
        edge_top = float(lig.get("edgeTop", 0.6))
        sheen = _clamp(edge_base * edge_top * 1.55, 0.0, 0.95)
        target["--nts-mt-sheen"] = _rgba((255, 255, 255, 1.0), sheen)
        fade = _clamp(float(lig.get("edgeFade", 70.0)) / 100.0, 0.0, 1.0)
        stop_a = 8.0 + fade * 34.0
        stop_b = min(100.0, stop_a + 18.0)
        if sheen <= 0.004:
            target["--nts-mt-sheen-img"] = "none"
        else:
            target["--nts-mt-sheen-img"] = (
                "linear-gradient(var(--nts-mt-light-angle, 162deg), "
                + _rgba((255, 255, 255, 1.0), round(sheen * 0.62, 3))
                + " 0%, "
                + _rgba((255, 255, 255, 1.0), round(sheen * 0.18, 3))
                + f" {round(stop_a, 1):g}%, rgba(0, 0, 0, 0) {round(stop_b, 1):g}%)"
            )
        edge_bottom = float(lig.get("edgeBottom", 0.2))
        heel = _clamp(0.10 + edge_base * (1.0 - edge_bottom) * 0.38, 0.0, 0.52)
        target["--nts-mt-heel"] = _rgba((4, 8, 16, 1.0), heel)
        inner_alpha = float(lig.get("innerAlpha", 0.3)) * float(lig.get("innerIntensity", 0.35))
        ipos = _clamp(float(lig.get("innerPos", 30.0)), 0.0, 100.0)
        irange = _clamp(float(lig.get("innerRange", 55.0)), 2.0, 200.0)
        isoft = _clamp(float(lig.get("innerSoftness", 60.0)), 0.0, 100.0)
        if inner_alpha <= 0.004:
            target["--nts-mt-inner-img"] = "none"
        else:
            target["--nts-mt-inner-img"] = (
                "radial-gradient(ellipse "
                + f"{round(irange * 1.25, 1):g}% {round(irange * 1.25, 1):g}% at 50% {round(ipos, 1):g}%, "
                + _rgba((255, 255, 255, 1.0), round(_clamp(inner_alpha * 0.95, 0.0, 0.9), 3))
                + f" 0%, rgba(0, 0, 0, 0) {round(_clamp(60.0 + isoft * 0.4, 0.0, 100.0), 1):g}%)"
            )
        amb_blur = _clamp(float(lig.get("ambientBlur", 24.0)), 0.0, 120.0)
        amb_a = float(lig.get("ambientAlpha", 0.25)) * float(lig.get("ambientIntensity", 0.25))
        dyn_on = bool(lig.get("dynamic"))
        dyn_int = _clamp(float(lig.get("dynamicIntensity", 0.3)), 0.0, 1.0) if dyn_on else 0.0
        amb_color = _parse_color(lig.get("ambientColor")) or (207, 232, 255, 1.0)
        amb_stop = _clamp(30.0 + amb_blur * 1.8, 30.0, 100.0)
        if not lig.get("dynamicReflect") or amb_a <= 0.004:
            target["--nts-mt-ambient-img"] = "none"
        else:
            target["--nts-mt-ambient-img"] = (
                f"linear-gradient({round(float(lig.get('ambientDirection', 135.0)), 1):g}deg, "
                + _rgba(amb_color, round(_clamp(amb_a * (0.75 + dyn_int * 0.9), 0.0, 0.95), 3))
                + f" 0%, rgba(0, 0, 0, 0) {round(amb_stop, 1):g}%)"
            )
        amb_range = _clamp(float(lig.get("ambientRange", 60.0)), 20.0, 200.0)
        target["--nts-mt-ambient-size"] = f"{round(_clamp(amb_range + amb_blur * 0.8, 20.0, 260.0), 1):g}%"
        # drift-x / drift-h above already carry the two components of this value (one source of truth).
        target["--nts-mt-drift-size"] = f"{drift_w:g}% {drift_h:g}%"
        r_edge = _clamp(float(refr.get("refractEdge", 6.0)), 0.0, 40.0)
        r_blur = _clamp(float(refr.get("refractBlur", 18.0)), 0.0, 80.0)
        r_range = _clamp(float(refr.get("refractRange", 40.0)), 0.0, 200.0)
        r_local = _clamp(float(refr.get("refractLocal", 0.5)), 0.0, 1.0)
        refract_a = float(refr.get("refractAlpha", 0.3)) * float(refr.get("refractStrength", 0.2))
        target["--nts-mt-lens"] = f"{round(max(1.5, r_edge * (0.6 + r_local * 0.9)), 2):g}px"
        target["--nts-mt-lens-blur"] = f"{round(max(1.0, r_blur * 0.9), 2):g}px"
        target["--nts-mt-lens-glow"] = _rgba((255, 255, 255, 1.0), round(_clamp(refract_a * 0.9, 0.0, 0.7), 3))
        target["--nts-mt-refract-size"] = f"{round(_clamp(100.0 + r_range * 0.5, 100.0, 260.0), 1):g}%"
        disp_rng = _clamp(float(refr.get("dispRange", 30.0)), 0.0, 200.0)
        target["--nts-mt-disp-blur"] = f"{round(max(0.5, float(refr.get('dispWidth', 2.0)) * (1.0 + disp_rng / 60.0)), 2):g}px"
        # v1.6.10 optical reinforcement: a pointer-following specular rim band + edge darkening +
        # two-way dispersion color split. The rim band is positioned by var(--nts-mt-mx/-my).
        rim_alpha = _clamp(edge_base * (0.35 + edge_top * 0.55), 0.0, 0.62)
        if rim_alpha <= 0.004:
            target["--nts-mt-rim-img"] = "none"
        else:
            target["--nts-mt-rim-img"] = (
                "radial-gradient(115% 105% at var(--nts-mt-mx, 50%) var(--nts-mt-my, 50%), "
                + "rgba(0, 0, 0, 0) 56%, "
                + _rgba((255, 255, 255, 1.0), round(rim_alpha, 3))
                + " 92%, rgba(0, 0, 0, 0) 100%)"
            )
        rim_shade = _clamp(0.08 + edge_base * (1.0 - edge_bottom) * 0.30, 0.0, 0.42)
        target["--nts-mt-rim-shade"] = _rgba((6, 10, 18, 1.0), round(rim_shade, 3))
        disp_strength = float(refr.get("dispStrength", 0.2))
        disp_alpha = _clamp(float(refr.get("dispAlpha", 0.25)), 0.0, 1.0)
        disp_a = _clamp(disp_strength * (0.35 + disp_alpha * 1.2), 0.0, 0.55)
        target["--nts-mt-disp-warm"] = _rgba((255, 126, 176, 1.0), round(disp_a, 3))
        target["--nts-mt-disp-cool"] = _rgba((126, 214, 255, 1.0), round(disp_a, 3))
        # Bottom refracted light line: thick glass bends light back at the bottom edge.
        under_a = _clamp(edge_base * (0.22 + edge_bottom * 0.5), 0.0, 0.34)
        target["--nts-mt-under-glow"] = _rgba((255, 255, 255, 1.0), round(under_a, 3))

    quality = materials.get("quality", "balanced")
    if quality not in QUALITY_MODES:
        quality = "balanced"
    apply_quality(light, quality)
    apply_quality(dark, quality)

    return light, dark


# ---------------------------------------------------------------------------
# Host publish layer: rename to --neko-material-*, keep only what the host CSS
# consumes, and clamp the values before they reach a stylesheet.
# ---------------------------------------------------------------------------

# Compiler names -> host names, applied to both names and values (longest first).
_MATERIAL_RENAMES = (
    ("--nts-mt-", "--neko-material-"),
    ("nts-mt-drift-x", "neko-material-drift-x"),
    ("nts-mt-drift", "neko-material-drift"),
    ("nts-mt-enter", "neko-material-enter"),
    ("nts-mt-expand", "neko-material-expand"),
)

# The variables static/css/neko-appearance-material.css actually consumes
# (grep-verified; --neko-material-spot-radius is referenced inside the compiled
# spot gradient itself, and the c-* component chains never come from a package).
PUBLISHED_VAR_NAMES = frozenset(
    "--neko-material-" + name
    for name in (
        "ambient-img", "ambient-size", "anim", "bg", "blur", "border", "border-width",
        "brightness", "disp-blur", "disp-cool", "disp-shift", "disp-warm", "drift-size",
        "dye", "easing", "edge-b", "edge-l", "edge-r", "edge-t", "edge-width",
        "enter-duration", "exit-duration", "expand-duration", "heel", "hover",
        "hover-duration", "inner-img", "inner2", "inset", "lens", "lens-blur",
        "lens-glow", "liquid-amp", "noise-img", "press", "press-duration", "radius",
        "radius-button", "radius-card", "radius-dialog", "radius-input", "refract-size",
        "refract-tint", "rim-img", "rim-shade", "saturation", "shadow", "sheen",
        "sheen-img", "spot", "spot-radius", "under-glow",
    )
)

_MATERIAL_NAME_RE = re.compile(r"^--neko-material-[a-z0-9-]{1,48}$")
_MATERIAL_MAX_VALUE_CHARS = 400
_MATERIAL_FORBIDDEN = (
    ";", "{", "}", "<", ">", "/*", "@import", "expression(", "url(",
    "image-set(", "javascript:", "env(", "attr(",
)

# Host clamps: radius-family px values cap at 40, every other px value at 80.
# --neko-material-spot-radius is a gradient radius (param range 0..600), not a
# blur or layout size: clamping it to 80 would visibly shrink the preset
# spotlight, so it is exempt from the generic px clamp.
_RADIUS_VAR_NAMES = frozenset(
    "--neko-material-" + name
    for name in ("radius", "radius-card", "radius-button", "radius-dialog", "radius-input")
)
_PX_LIMIT_DEFAULT = 80.0
_RADIUS_PX_LIMIT = 40.0


def _px_limit_for(name: str) -> float | None:
    if name in _RADIUS_VAR_NAMES:
        return _RADIUS_PX_LIMIT
    if name == "--neko-material-spot-radius":
        return None
    return _PX_LIMIT_DEFAULT


def _clamp_px_tokens(value: str, name: str) -> str:
    """Clamp every ``Npx`` token in ``value`` to the per-name host limit."""
    limit = _px_limit_for(name)
    if limit is None:
        return value
    tokens = value.split(" ")
    for index, token in enumerate(tokens):
        if not token.endswith("px") or token == "px":
            continue
        try:
            number = float(token[:-2])
        except ValueError:
            continue
        clamped = round(_clamp(number, 0.0, limit), 2)
        if clamped != number:
            tokens[index] = f"{clamped:g}px"
    return " ".join(tokens)


def _rename_text(text: str) -> str:
    for old, new in _MATERIAL_RENAMES:
        text = text.replace(old, new)
    return text


def _publish(compiled: dict[str, str]) -> dict[str, str]:
    """One compiled mode -> published --neko-material-* variables."""
    published: dict[str, str] = {}
    for raw_name, raw_value in compiled.items():
        name = _rename_text(raw_name)
        if name not in PUBLISHED_VAR_NAMES:
            continue
        value = _rename_text(raw_value)
        if not isinstance(value, str) or not value:
            continue
        if len(value) > _MATERIAL_MAX_VALUE_CHARS:
            continue
        if not _MATERIAL_NAME_RE.match(name):
            continue
        lowered = value.lower()
        if any(forbidden in lowered for forbidden in _MATERIAL_FORBIDDEN):
            continue
        published[name] = _clamp_px_tokens(value, name)
    return published


def build_material(preset: str, quality: str) -> dict[str, Any]:
    """Expand ``(preset, quality)`` into the snapshot material section.

    The result mirrors what the old private channel carried: a ``light`` and a
    ``dark`` variable map plus the preset/quality labels the loader writes to
    ``data-neko-material-*`` attributes.
    """
    if preset not in PRESETS:
        raise ValueError(f"unknown material preset: {preset!r}")
    if quality not in QUALITY_MODES:
        raise ValueError(f"unknown material quality: {quality!r}")
    materials: dict[str, Any] = dict(PRESETS[preset])
    materials["quality"] = quality
    light, dark = compile_materials(materials)
    return {
        "light": _publish(light),
        "dark": _publish(dark),
        "preset": preset,
        "quality": quality,
    }
