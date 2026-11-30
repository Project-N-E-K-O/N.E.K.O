"""Advanced material settings -- versioned schema, presets, validation and CSS variable compilation.

Design (sits alongside the variable layer of ``THEME_CONTRACT.md``; does not replace it):

* Materials are the ``materials`` subtree of ``theme.json``: version / enabled / preset /
  quality / global / lighting / refraction / surface / animation / dark /
  components / custom_presets.
* The backend does only three things: **normalize** (fill missing fields with defaults,
  drop unknown ones), **validate** (clamp types/ranges and return warnings), and
  **compile** (turn material params into --nts-mt-* variables, one set each for
  light and dark, returned to the loader with get_theme).
* The loader writes the compiled result straight into a <style>; the MATERIAL_CSS
  constant consumes those variables. So with enabled=false the loader writes no
  variables and sets no data-nts-mt attribute, and the whole material CSS stays
  inert -- "materials off = zero effect" is guaranteed by construction, not by
  fallback values.

Params are split into five sections (the panel's 10 nav entries are these five plus
overview / components / performance / presets / advanced).
"""

from __future__ import annotations

import copy
import functools
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from collections.abc import Iterable

MATERIAL_VERSION = 1

QUALITY_MODES = ("saver", "balanced", "high", "ultra")

# Compiled-output version: must be bumped whenever a derived variable is added / renamed. The mirror in
# theme.json uses it to detect staleness -- looking only at loader_version / css_sha8, a compiler upgrade
# with an unchanged loader would never recompute the mirror (hit in 0.15.12).
# 1.6.22: added --nts-mt-drift-x / -h / -shift / --nts-mt-anim-x (compositor-side window drift).
# 1.6.23: added --nts-mt-will-change so static / saver / reduced-motion surfaces avoid pinning a compositor layer.
# 1.6.24: skip the window compositor animation when the dye gradient is absent.
COMPILE_VERSION = "1.6.24"
QUALITY_LABELS = {
    "saver": "Power saver",
    "balanced": "Balanced",
    "high": "High",
    "ultra": "Ultra",
}

PRESET_IDS = ("clear", "frosted", "liquid", "smoke", "soft", "prism", "custom")
# Keep custom_presets bounded so exported theme JSON always stays well below
# service.IMPORT_MAX_CHARS (262144 chars) and round-trips through import_theme /
# import_theme_archive (50 max-length custom presets + full palette is ~166 KB).
CUSTOM_PRESETS_MAX = 50
PRESET_LABELS = {
    "clear": "Clear Glass",
    "frosted": "Frosted Glass",
    "liquid": "Liquid Glass (Apple)",
    "smoke": "Smoke Glass",
    "soft": "Soft Glass",
    "prism": "Prism Glass",
    "custom": "Custom",
}

SECTIONS = ("global", "lighting", "refraction", "surface", "animation")
SECTION_LABELS = {
    "global": "Base material",
    "lighting": "Lighting & reflections",
    "refraction": "Refraction & liquid",
    "surface": "Surface details",
    "animation": "Animation & interaction",
}

COMPONENTS = (
    "chat",
    "bubble",
    "input",
    "sidebar",
    "topbar",
    "settings",
    "dialog",
    "button",
    "plugin",
    "menu",
)
COMPONENT_LABELS = {
    "chat": "Main chat panel",
    "bubble": "Chat bubbles",
    "input": "Input box",
    "sidebar": "Message area",
    "topbar": "Top toolbar",
    "settings": "Settings panel",
    "dialog": "Dialogs",
    "button": "Buttons",
    "plugin": "Plugin cards",
    "menu": "Dropdown menus",
}

#: Params a component may override on its own (no variables are emitted while it inherits the global ones).
COMPONENT_PARAMS = ("opacity", "blur", "radius", "borderWidth", "shadowStrength")

EASINGS = ("ease", "linear", "ease-in", "ease-out", "ease-in-out")

BLUR_LEVELS = {"low": 1, "medium": 2, "high": 3, "ultra": 4}


@dataclass(frozen=True)
class Param:
    """Full definition of one material param (shared by backend validation, the compiler and the panel form)."""

    key: str
    section: str
    kind: str  # number | px | percent | deg | ms | color | bool | enum
    default: Any
    minimum: float = 0.0
    maximum: float = 100.0
    choices: tuple[str, ...] = ()
    label: str = ""


_RAW_PARAMS: tuple[Param, ...] = (
    # ---------------------------------------------------------------- base material
    Param("opacity", "global", "number", 0.58, 0.0, 1.0, label="Glass opacity (lower = clearer)"),
    Param("tint", "global", "color", "#ffffff", label="Glass base color"),
    Param("tintStrength", "global", "number", 0.35, 0.0, 1.0, label="Background tint strength"),
    Param("blur", "global", "px", 22.0, 0.0, 60.0, label="Blur radius"),
    Param("blurLevel", "global", "enum", "medium", choices=("low", "medium", "high", "ultra"), label="Blur level"),
    Param("saturation", "global", "percent", 165.0, 0.0, 300.0, label="Background saturation"),
    Param("brightness", "global", "percent", 105.0, 0.0, 200.0, label="Background brightness"),
    Param("dyePrimary", "global", "color", "#7dd3fc", label="Primary tint color"),
    Param("dyeSecondary", "global", "color", "#a78bfa", label="Secondary tint color"),
    Param("dyeStrength", "global", "number", 0.28, 0.0, 1.0, label="Color intensity"),
    Param("dyeWarmth", "global", "number", 0.0, -100.0, 100.0, label="Warm / cool shift"),
    Param("dyeAlpha", "global", "number", 0.45, 0.0, 1.0, label="Color opacity"),
    Param("dyeGradient", "global", "number", 0.4, 0.0, 1.0, label="Gradient tint strength"),
    # ---------------------------------------------------------------- edge light
    Param("edgeIntensity", "lighting", "number", 0.4, 0.0, 1.0, label="Edge light intensity"),
    Param("edgeWidth", "lighting", "px", 1.0, 0.0, 8.0, label="Edge light width"),
    Param("edgeAlpha", "lighting", "number", 0.35, 0.0, 1.0, label="Edge light opacity"),
    Param("edgeColor", "lighting", "color", "#ffffff", label="Edge light color"),
    Param("edgeTop", "lighting", "number", 0.9, 0.0, 1.0, label="Top highlight (specular line)"),
    Param("edgeBottom", "lighting", "number", 0.2, 0.0, 1.0, label="Bottom reflection"),
    Param("edgeLeft", "lighting", "number", 0.25, 0.0, 1.0, label="Left edge brightness"),
    Param("edgeRight", "lighting", "number", 0.25, 0.0, 1.0, label="Right edge brightness"),
    Param("edgeFade", "lighting", "percent", 70.0, 0.0, 100.0, label="Edge fade"),
    # ---------------------------------------------------------------- inner highlight
    Param("innerIntensity", "lighting", "number", 0.35, 0.0, 1.0, label="Inner highlight intensity"),
    Param("innerAlpha", "lighting", "number", 0.3, 0.0, 1.0, label="Inner highlight opacity"),
    Param("innerRange", "lighting", "percent", 55.0, 0.0, 100.0, label="Inner highlight range"),
    Param("innerPos", "lighting", "percent", 30.0, 0.0, 100.0, label="Inner highlight position"),
    Param("innerSoftness", "lighting", "percent", 60.0, 0.0, 100.0, label="Inner highlight softness"),
    Param("innerDouble", "lighting", "bool", False, label="Double inner highlight"),
    # ---------------------------------------------------------------- ambient reflection
    Param("ambientIntensity", "lighting", "number", 0.25, 0.0, 1.0, label="Ambient reflection intensity"),
    Param("ambientColor", "lighting", "color", "#cfe8ff", label="Ambient reflection color"),
    Param("ambientDirection", "lighting", "deg", 135.0, 0.0, 360.0, label="Ambient reflection direction"),
    Param("ambientRange", "lighting", "percent", 60.0, 0.0, 100.0, label="Ambient reflection range"),
    Param("ambientBlur", "lighting", "px", 24.0, 0.0, 60.0, label="Ambient reflection blur"),
    Param("ambientAlpha", "lighting", "number", 0.25, 0.0, 1.0, label="Ambient reflection opacity"),
    # ---------------------------------------------------------------- dynamic lighting
    Param("dynamic", "lighting", "bool", True, label="Dynamic lighting"),
    Param("dynamicSpeed", "lighting", "number", 6.0, 0.5, 30.0, label="Dynamic lighting speed"),
    Param("dynamicIntensity", "lighting", "number", 0.3, 0.0, 1.0, label="Dynamic lighting intensity"),
    Param("dynamicRange", "lighting", "percent", 45.0, 0.0, 100.0, label="Dynamic lighting range"),
    Param("mouseFollow", "lighting", "number", 0.5, 0.0, 1.0, label="Mouse follow strength"),
    Param("mouseDelay", "lighting", "ms", 120.0, 0.0, 800.0, label="Mouse follow delay"),
    Param("dynamicReflect", "lighting", "bool", True, label="Dynamic reflection"),
    # ---------------------------------------------------------------- refraction
    Param("refractStrength", "refraction", "number", 0.2, 0.0, 1.0, label="Refraction strength"),
    Param("refractRange", "refraction", "percent", 40.0, 0.0, 100.0, label="Refraction range"),
    Param("refractEdge", "refraction", "px", 6.0, 0.0, 20.0, label="Refraction edge"),
    Param("refractBlur", "refraction", "px", 18.0, 0.0, 60.0, label="Refraction blur"),
    Param("refractAlpha", "refraction", "number", 0.3, 0.0, 1.0, label="Refraction opacity"),
    Param("refractLocal", "refraction", "number", 0.5, 0.0, 1.0, label="Local refraction strength"),
    # ---------------------------------------------------------------- dispersion
    Param("dispStrength", "refraction", "number", 0.12, 0.0, 1.0, label="Dispersion strength"),
    Param("dispRange", "refraction", "percent", 30.0, 0.0, 100.0, label="Dispersion range"),
    Param("dispAlpha", "refraction", "number", 0.25, 0.0, 1.0, label="Dispersion opacity"),
    Param("dispShift", "refraction", "px", 4.0, 0.0, 30.0, label="Dispersion color shift"),
    Param("dispWidth", "refraction", "px", 2.0, 0.0, 10.0, label="Dispersion edge width"),
    # ---------------------------------------------------------------- liquid motion
    Param("liquid", "refraction", "bool", True, label="Liquid motion"),
    Param("liquidAmp", "refraction", "px", 4.0, 0.0, 24.0, label="Deformation amplitude"),
    Param("liquidSpeed", "refraction", "number", 9.0, 2.0, 30.0, label="Deformation speed"),
    Param("liquidRange", "refraction", "percent", 50.0, 0.0, 100.0, label="Wave range"),
    Param("liquidSmooth", "refraction", "percent", 70.0, 0.0, 100.0, label="Smoothness"),
    Param("liquidStrength", "refraction", "number", 0.35, 0.0, 1.0, label="Liquid strength"),
    # ---------------------------------------------------------------- texture
    Param("noise", "surface", "bool", False, label="Noise texture"),
    Param("noiseStrength", "surface", "number", 0.18, 0.0, 1.0, label="Noise strength"),
    Param("noiseSize", "surface", "px", 3.0, 1.0, 24.0, label="Noise size"),
    Param("noiseAlpha", "surface", "number", 0.2, 0.0, 1.0, label="Noise opacity"),
    Param("noiseDensity", "surface", "percent", 50.0, 0.0, 100.0, label="Noise density"),
    # ---------------------------------------------------------------- corner radius
    Param("radius", "surface", "px", 20.0, 0.0, 40.0, label="Global corner radius"),
    Param("radiusCard", "surface", "px", 20.0, 0.0, 40.0, label="Card corner radius"),
    Param("radiusButton", "surface", "px", 13.0, 0.0, 40.0, label="Button corner radius"),
    Param("radiusDialog", "surface", "px", 24.0, 0.0, 40.0, label="Dialog corner radius"),
    Param("radiusInput", "surface", "px", 16.0, 0.0, 40.0, label="Input corner radius"),
    Param("borderWidth", "surface", "px", 1.0, 0.0, 8.0, label="Border width"),
    Param("borderAlpha", "surface", "number", 0.42, 0.0, 1.0, label="Border opacity"),
    # ---------------------------------------------------------------- shadow
    Param("shadowStrength", "surface", "number", 0.35, 0.0, 1.0, label="Drop shadow strength"),
    Param("shadowSpread", "surface", "px", 0.0, 0.0, 40.0, label="Drop shadow spread"),
    Param("shadowDistance", "surface", "px", 8.0, 0.0, 40.0, label="Drop shadow distance"),
    Param("shadowBlur", "surface", "px", 24.0, 0.0, 60.0, label="Drop shadow blur"),
    Param("innerShadow", "surface", "bool", False, label="Inner shadow"),
    Param("innerShadowStrength", "surface", "number", 0.25, 0.0, 1.0, label="Inner shadow strength"),
    # ---------------------------------------------------------------- animation
    Param("animation", "animation", "bool", True, label="Animations"),
    Param("enterDuration", "animation", "ms", 260.0, 0.0, 2000.0, label="Enter animation duration"),
    Param("exitDuration", "animation", "ms", 180.0, 0.0, 2000.0, label="Exit animation duration"),
    Param("hoverDuration", "animation", "ms", 140.0, 0.0, 2000.0, label="Hover animation duration"),
    Param("pressDuration", "animation", "ms", 90.0, 0.0, 2000.0, label="Click animation duration"),
    Param("expandDuration", "animation", "ms", 220.0, 0.0, 2000.0, label="Expand / collapse duration"),
    Param("easing", "animation", "enum", "ease-out", choices=EASINGS, label="Easing curve"),
    Param("hover", "animation", "number", 0.4, 0.0, 1.0, label="Hover highlight"),
    Param("press", "animation", "number", 0.6, 0.0, 1.0, label="Press-down effect"),
    # ---------------------------------------------------------------- mouse interaction
    Param("spotlight", "animation", "bool", True, label="Mouse spotlight"),
    Param("spotRadius", "animation", "px", 240.0, 0.0, 600.0, label="Spotlight radius"),
    Param("spotIntensity", "animation", "number", 0.35, 0.0, 1.0, label="Spotlight intensity"),
    Param("spotSpeed", "animation", "percent", 60.0, 0.0, 100.0, label="Follow speed"),
    Param("reducedMotion", "animation", "bool", False, label="Reduce motion"),
)

PARAMS: tuple[Param, ...] = _RAW_PARAMS
PARAM_BY_KEY: dict[str, Param] = {p.key: p for p in PARAMS}
PARAMS_BY_SECTION: dict[str, tuple[Param, ...]] = {
    section: tuple(p for p in PARAMS if p.section == section) for section in SECTIONS
}


# ---------------------------------------------------------------- fallback labels
# UI localization lives in static/locales/*.json under themeStudio.materials.*.
# These helpers return English fallbacks for non-panel callers and tests.


def param_label(param: Param) -> str:
    """English fallback label of a material param."""
    return param.label or param.key


def section_label(section: str) -> str:
    """English fallback title of a param section."""
    return SECTION_LABELS.get(section, section)


def component_label(comp: str) -> str:
    """English fallback label of a component."""
    return COMPONENT_LABELS.get(comp, comp)


def quality_label(quality: str) -> str:
    """English fallback label of a quality tier."""
    return QUALITY_LABELS.get(quality, quality)


def preset_label(preset_id: str) -> str:
    """English fallback label of a built-in preset (custom preset names are returned unchanged)."""
    return PRESET_LABELS.get(preset_id, preset_id)


@functools.lru_cache(maxsize=1)
def _locale_reserved_preset_names() -> frozenset[str]:
    """Read built-in preset display labels from ``static/locales/*.json``.

    Frontend locale bundles are the single source of truth for localized UI
    names; reading them here lets the backend reject collisions against built-in
    preset names in *all* shipped languages without maintaining a duplicate
    multilingual table in Python.
    """
    locales_dir = Path(__file__).resolve().parent.parent / "static" / "locales"
    if not locales_dir.is_dir():
        return frozenset()
    found: set[str] = set()
    for path in sorted(locales_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - unreadable optional locale file must not break saving
            continue
        presets = (
            data.get("themeStudio", {})
            .get("materials", {})
            .get("preset", {})
            if isinstance(data, dict)
            else {}
        )
        if not isinstance(presets, dict):
            continue
        for preset_id in PRESET_LABELS:
            label = presets.get(preset_id)
            if isinstance(label, str) and label.strip():
                found.add(label.strip().casefold())
    return frozenset(found)


def is_reserved_preset_name(
    name: Any,
    *,
    extra_reserved: Iterable[Any] | None = None,
) -> bool:
    """Whether ``name`` collides with a built-in preset id or reserved display label.

    normalize_materials drops custom presets named like a built-in id, and a
    custom preset named like a built-in label in any shipped locale would be
    indistinguishable from it after switching UI languages, so such names must
    be refused before saving. The panel may also pass localized labels via
    ``extra_reserved``.
    """
    folded = str(name or "").strip().casefold()
    if not folded:
        return False
    reserved = (
        {item.strip().casefold() for item in PRESET_IDS}
        | {item.strip().casefold() for item in PRESET_LABELS.values()}
        | _locale_reserved_preset_names()
    )
    if extra_reserved is not None:
        for item in extra_reserved:
            if isinstance(item, str) and item.strip():
                reserved.add(item.strip().casefold())
    return folded in reserved


_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_RGB_RE = re.compile(
    r"^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})"
    r"(?:\s*,\s*([0-9.]+)\s*)?\)$",
    re.IGNORECASE,
)
#: Color keywords accepted by validation; _parse_color resolves exactly these, so a
#: keyword that validates always compiles to the color it names.
_KEYWORD_COLORS: dict[str, tuple[int, int, int, float]] = {
    "transparent": (0, 0, 0, 0.0),
    "white": (255, 255, 255, 1.0),
    "black": (0, 0, 0, 1.0),
}


def _kebab(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "-", name).lower()


def var_name(param: Param) -> str:
    """Material param -> CSS variable name (opacity -> --nts-mt-opacity)."""
    return "--nts-mt-" + _kebab(param.key)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


# Three anchors: ease (slow start) -> ease-in-out (symmetric) -> linear (constant speed).
_EASE_LOW = (0.25, 0.1, 0.25, 1.0)
_EASE_MID = (0.42, 0.0, 0.58, 1.0)
_EASE_TOP = (0.0, 0.0, 1.0, 1.0)


def _ease_curve(smooth: float) -> str:
    """Map a 0-1 smoothness onto a continuous cubic-bezier.

    0 is closest to ease, 0.5 is the symmetric ease-in-out, 1 is linear.
    Returns a string usable directly in the animation shorthand, with no extra variables.
    """
    t = _clamp(float(smooth), 0.0, 1.0)
    if t <= 0.5:
        one, two, part = _EASE_LOW, _EASE_MID, t / 0.5
    else:
        one, two, part = _EASE_MID, _EASE_TOP, (t - 0.5) / 0.5
    pts = [round(one[i] + (two[i] - one[i]) * part, 3) for i in range(4)]
    return "cubic-bezier(" + ", ".join(f"{v:g}" for v in pts) + ")"


def _coerce_bool(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered in ("true", "1", "on", "yes"):
            return True
        if lowered in ("false", "0", "off", "no"):
            return False
    return None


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
            # "rgba(1, 2, 3, 1.2.3)" passes the regex but is not a number: reject this
            # one color so only its own field falls back, instead of raising out of
            # normalize_materials and losing the whole materials tree.
            return None
        return r, g, b, _clamp(alpha, 0.0, 1.0)
    return None


def _rgba(rgb: tuple[int, int, int, float], alpha: float) -> str:
    r, g, b, base_alpha = rgb
    return f"rgba({r}, {g}, {b}, {round(_clamp(alpha * base_alpha, 0.0, 1.0), 3)})"


def _mix_rgb(one: tuple[int, int, int, float], two: tuple[int, int, int, float], ratio: float) -> tuple[int, int, int, float]:
    """Mix the RGB of ``one`` towards ``two`` by ``ratio`` (0-1); the alpha of ``one`` is kept.

    Used for dye warmth and the dark-mode tint: a translucent input color must
    stay translucent after mixing.
    """
    t = _clamp(float(ratio), 0.0, 1.0)
    return (
        int(round(one[0] * (1.0 - t) + two[0] * t)),
        int(round(one[1] * (1.0 - t) + two[1] * t)),
        int(round(one[2] * (1.0 - t) + two[2] * t)),
        one[3],
    )


def _coerce_param(param: Param, value: Any) -> tuple[bool, Any]:
    """Single param value -> (is_valid, normalized_value)."""
    if param.kind == "bool":
        coerced = _coerce_bool(value)
        return (coerced is not None, coerced)
    if param.kind == "enum":
        text = str(value).strip().lower()
        return (text in param.choices, text)
    if param.kind == "color":
        text = str(value).strip()
        # The compiler parses with the same function, so whatever validates here also compiles.
        if _parse_color(text) is not None:
            return (True, text)
        return (False, None)
    if isinstance(value, bool) or value is None:
        return (False, None)
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        # OverflowError: a huge integer in a hand-edited theme.json; it must fall
        # back to the default like any bad value, not fail every palette read.
        return (False, None)
    if number != number or number in (float("inf"), float("-inf")):
        return (False, None)
    return (True, round(_clamp(number, param.minimum, param.maximum), 4))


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
    return {p.key: p.default for p in PARAMS_BY_SECTION[section]}


def _blank_params() -> dict[str, dict[str, Any]]:
    return {section: _section_defaults(section) for section in SECTIONS}


def _clean_section(raw: Any, section: str, warnings: list[str], prefix: str) -> dict[str, Any]:
    """One section of params -> valid values; invalid values fall back to the param default with a warning."""
    out = _section_defaults(section)
    if not isinstance(raw, dict):
        return out
    for param in PARAMS_BY_SECTION[section]:
        if param.key not in raw:
            continue
        ok, value = _coerce_param(param, raw[param.key])
        if not ok:
            warnings.append(f"{prefix}.{param.key}: 非法值 {raw[param.key]!r}，已回退默认")
            continue
        if param.kind in ("number", "px", "percent", "deg", "ms") and float(value) != float(raw[param.key]):
            warnings.append(
                f"{prefix}.{param.key}: {raw[param.key]!r} 超出范围 "
                f"[{param.minimum:g}, {param.maximum:g}]，已钳制为 {value:g}"
            )
        out[param.key] = value
    return out


def _preset(**overrides: Any) -> dict[str, dict[str, Any]]:
    """Fill all five sections with defaults, then apply overrides -- so every preset is a **complete** config, not just one changed color."""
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
        # top specular line + visible inner glow and bottom refraction rim + large radii. Each item
        # maps to a derived variable in the v1.6.1 optical layer, so dragging these sliders in the
        # panel really changes the app windows.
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


def default_materials() -> dict[str, Any]:
    """Factory materials: **disabled**, with the full param set pre-filled (editable as soon as the panel opens)."""
    blank = _blank_params()
    return {
        "version": MATERIAL_VERSION,
        "enabled": False,
        "preset": "custom",
        "quality": "balanced",
        "lock": False,
        "global": blank["global"],
        "lighting": blank["lighting"],
        "refraction": blank["refraction"],
        "surface": blank["surface"],
        "animation": blank["animation"],
        "dark": {},
        "components": {},
        "custom_presets": {},
    }


def normalize_materials(raw: Any) -> tuple[dict[str, Any], list[str]]:
    """Materials from any source -> valid structure; bad values fall back to defaults, with human-readable warnings returned."""
    base = default_materials()
    warnings: list[str] = []
    if not isinstance(raw, dict):
        return base, warnings

    clean: dict[str, Any] = copy.deepcopy(base)

    enabled = _coerce_bool(raw.get("enabled", base["enabled"]))
    clean["enabled"] = bool(enabled) if enabled is not None else base["enabled"]

    # Built-in preset names are case-insensitive (all lowercase); custom preset names match the user's
    # original text -- only built-in normalization happens here; non-matches are kept as-is and
    # re-checked once custom_presets has been parsed.
    preset_raw = str(raw.get("preset", "custom")).strip()
    preset_key = preset_raw.lower()
    clean["preset"] = preset_key if preset_key in PRESET_IDS else preset_raw

    quality = str(raw.get("quality", "balanced")).strip().lower()
    clean["quality"] = quality if quality in QUALITY_MODES else "balanced"

    # The opposite of "follow theme switches": with lock=True, applying a theme does not replace the
    # materials (the user's own tuned set must be kept).
    lock = _coerce_bool(raw.get("lock", base.get("lock", False)))
    clean["lock"] = bool(lock) if lock is not None else False

    for section in SECTIONS:
        clean[section] = _clean_section(raw.get(section), section, warnings, section)

    # Light/dark differences: keep only keys the user gave explicitly; missing / invalid keys inherit the light value.
    dark_raw = raw.get("dark")
    if isinstance(dark_raw, dict):
        dark_clean: dict[str, Any] = {}
        for section in SECTIONS:
            payload = dark_raw.get(section)
            if not isinstance(payload, dict):
                continue
            explicit: dict[str, Any] = {}
            for key, value in payload.items():
                param = PARAM_BY_KEY.get(key)
                if param is None or param.section != section:
                    continue
                ok, coerced = _coerce_param(param, value)
                if not ok:
                    warnings.append(f"dark.{section}.{key}: 非法值 {value!r}，继承亮色")
                    continue
                explicit[key] = coerced
            if explicit:
                dark_clean[section] = explicit
        clean["dark"] = dark_clean

    components_raw = raw.get("components")
    if isinstance(components_raw, dict):
        components: dict[str, Any] = {}
        for comp, payload in components_raw.items():
            name = str(comp)
            if name not in COMPONENTS or not isinstance(payload, dict):
                continue
            mode = str(payload.get("mode", "inherit")).strip().lower()
            if mode not in ("inherit", "preset", "custom"):
                mode = "inherit"
            entry: dict[str, Any] = {"mode": mode}
            preset_name = str(payload.get("preset", "")).strip().lower()
            if preset_name in PRESETS:
                entry["preset"] = preset_name
            for key in COMPONENT_PARAMS:
                if key not in payload:
                    continue
                ok, coerced = _coerce_param(PARAM_BY_KEY[key], payload[key])
                if not ok:
                    warnings.append(f"components.{name}.{key}: 非法值 {payload[key]!r}，已忽略")
                    continue
                entry[key] = coerced
            has_overrides = any(key in entry for key in COMPONENT_PARAMS)
            if mode == "preset" and "preset" not in entry:
                # Older panels could save unsupported preset IDs. Keep any explicit
                # overrides, which the compiler already applied without the preset.
                if not has_overrides:
                    continue
                entry["mode"] = "custom"
            elif mode == "custom" and not has_overrides:
                entry["mode"] = "inherit"
            components[name] = entry
        clean["components"] = components

    custom = raw.get("custom_presets")
    if isinstance(custom, dict):
        kept: dict[str, Any] = {}
        dropped_overflow = 0
        for name, payload in custom.items():
            title = str(name).strip()[:40]
            if not title or not isinstance(payload, dict):
                continue
            if title.lower() in PRESET_IDS:
                warnings.append(
                    "custom_presets: %r 与内置预设同名，已忽略（内置预设不能被自定义覆盖）" % title
                )
                continue
            if title not in kept and len(kept) >= CUSTOM_PRESETS_MAX:
                dropped_overflow += 1
                continue
            kept[title] = {
                section: _clean_section(payload.get(section), section, [], title) for section in SECTIONS
            }
        if dropped_overflow:
            warnings.append(
                f"custom_presets: 超过上限 {CUSTOM_PRESETS_MAX} 个，已忽略多余的 {dropped_overflow} 个预设"
            )
        clean["custom_presets"] = kept

    # A custom preset name only counts if it really exists in custom_presets: otherwise (including
    # free text left over from older versions) fall back to custom -- theme.json must not keep a
    # label pointing at nothing.
    if clean["preset"] not in PRESET_IDS and clean["preset"] not in clean["custom_presets"]:
        clean["preset"] = "custom"

    return clean, warnings


def valid_custom_preset_names(raw_custom: Any) -> set[str]:
    """Return all unique, valid, non-reserved custom preset titles in ``raw_custom``."""
    names: set[str] = set()
    if not isinstance(raw_custom, dict):
        return names
    for name, payload in raw_custom.items():
        title = str(name).strip()[:40]
        if not title or not isinstance(payload, dict) or title.lower() in PRESET_IDS:
            continue
        names.add(title)
    return names


def merge_custom_presets(
    base_presets: Any,
    incoming_presets: Any,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Merge ``incoming_presets`` into ``base_presets`` by name while enforcing ``CUSTOM_PRESETS_MAX``."""
    merged: dict[str, Any] = {}
    dropped_overflow = 0
    for source in (base_presets, incoming_presets):
        if not isinstance(source, dict):
            continue
        for name, payload in source.items():
            if not isinstance(name, str) or not isinstance(payload, dict):
                continue
            if name not in merged and len(merged) >= CUSTOM_PRESETS_MAX:
                dropped_overflow += 1
                continue
            merged[name] = payload
    if dropped_overflow and warnings is not None:
        warnings.append(
            f"custom_presets: 超过上限 {CUSTOM_PRESETS_MAX} 个，已忽略多余的 {dropped_overflow} 个预设"
        )
    return merged


def apply_materials(current: dict[str, Any], patch: Any) -> tuple[dict[str, Any], list[str]]:
    """Merge one incremental "apply materials" patch into the existing materials.

    Semantics:

    * preset points at a built-in preset and the patch carries no explicit params ->
      lay down the whole preset as the base (preset switch).
    * Params explicitly given in the patch win; params not given keep their current values.
    * enabled / quality / preset are overwritten directly.
    """
    base = copy.deepcopy(current) if isinstance(current, dict) else default_materials()
    if not isinstance(patch, dict):
        return base, ["materials: 补丁必须是对象"]

    warnings: list[str] = []

    preset = patch.get("preset")
    if isinstance(preset, str):
        key = preset.strip().lower()
        if key in PRESETS:
            # Switching presets = replacing the whole param set (not just changing one color).
            for section in SECTIONS:
                base[section] = copy.deepcopy(PRESETS[key][section])
            base["dark"] = {}
            base["preset"] = key
        elif key == "custom":
            base["preset"] = "custom"
        elif key in (base.get("custom_presets") or {}):
            for section in SECTIONS:
                source = (base["custom_presets"][key] or {}).get(section)
                if isinstance(source, dict):
                    base[section].update(copy.deepcopy(source))
            base["preset"] = key
        else:
            warnings.append(f"preset: 未知预设 {preset!r}，已保持 custom")

    if "enabled" in patch:
        coerced = _coerce_bool(patch.get("enabled"))
        if coerced is None:
            warnings.append(f"enabled: 无法解析为布尔值 {patch.get('enabled')!r}")
        else:
            base["enabled"] = coerced

    if "quality" in patch:
        quality = str(patch.get("quality", "")).strip().lower()
        if quality in QUALITY_MODES:
            base["quality"] = quality
        else:
            warnings.append(f"quality: 未知画质档位 {patch.get('quality')!r}")

    if "lock" in patch:
        coerced_lock = _coerce_bool(patch.get("lock"))
        if coerced_lock is None:
            warnings.append(f"lock: 无法解析为布尔值 {patch.get('lock')!r}")
        else:
            base["lock"] = coerced_lock

    for section in SECTIONS:
        payload = patch.get(section)
        if not isinstance(payload, dict):
            continue
        for key, value in payload.items():
            param = PARAM_BY_KEY.get(key)
            if param is None or param.section != section:
                continue
            ok, coerced = _coerce_param(param, value)
            if not ok:
                warnings.append(f"{section}.{key}: 非法值 {value!r}，已忽略")
                continue
            base[section][key] = coerced

    dark_patch = patch.get("dark")
    if isinstance(dark_patch, dict):
        dark = base.setdefault("dark", {})
        for section in SECTIONS:
            payload = dark_patch.get(section)
            if not isinstance(payload, dict):
                continue
            bucket = dark.setdefault(section, {})
            for key, value in payload.items():
                param = PARAM_BY_KEY.get(key)
                if param is None or param.section != section:
                    continue
                ok, coerced = _coerce_param(param, value)
                if not ok:
                    warnings.append(f"dark.{section}.{key}: 非法值 {value!r}，已忽略")
                    continue
                bucket[key] = coerced

    components_patch = patch.get("components")
    if isinstance(components_patch, dict):
        merged = dict(base.get("components") or {})
        cleaned, component_warnings = normalize_materials({"components": components_patch})
        warnings.extend(component_warnings)
        for comp, entry in (cleaned.get("components") or {}).items():
            merged[comp] = entry
        base["components"] = merged

    custom_patch = patch.get("custom_presets")
    if isinstance(custom_patch, dict):
        stored, custom_warnings = normalize_materials({"custom_presets": custom_patch})
        warnings.extend(custom_warnings)
        base["custom_presets"] = merge_custom_presets(
            base.get("custom_presets"),
            stored.get("custom_presets"),
            warnings,
        )
        if base.get("preset") not in PRESET_IDS and base.get("preset") not in base["custom_presets"]:
            base["preset"] = "custom"

    base["version"] = MATERIAL_VERSION
    return base, warnings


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


def _scale_unit(value: str, factor: float) -> str:
    """Scale a 0-1 multiplier like '0.35' by ``factor`` and clamp to [0, 1]."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    return f"{round(_clamp(number * factor, 0.0, 1.0), 3):g}"


def _scale_shadow_blur(value: str, factor: float) -> str:
    """Scale the blur radius inside a box-shadow shorthand by ``factor``.

    Component-level shadows are always `0 <distance>px <blur>px <spread>px rgba(...)`; blur is the 3rd length.
    The saver/ultra tiers scale the global `--nts-mt-shadow-blur`, so component custom shadows must follow --
    otherwise once a user sets a per-component shadow, switching quality tiers only changes the global one.
    """
    if not isinstance(value, str) or value == "none":
        return value
    tokens = value.split()
    lengths = 0
    for index, token in enumerate(tokens):
        if token.startswith(("rgba(", "rgb(", "#")):
            return value
        lengths += 1
        if lengths == 3:
            tokens[index] = _scale_px(token, factor)
            return " ".join(tokens)
    return value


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
    """Apply a **substantive** downgrade/upgrade per quality tier (not just a label change).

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
        # Component-level blur must drop too, otherwise "saver" has no effect on customized components.
        for key in list(target.keys()):
            if key.startswith("--nts-mt-c-blur-"):
                target[key] = _scale_px(target[key], 0.5)
        if "--nts-mt-shadow-blur" in target:
            target["--nts-mt-shadow-blur"] = _scale_px(target["--nts-mt-shadow-blur"], 0.7)
        # Same for component custom shadows: they are shorthands with no blur variable to change, so scale the whole value.
        for key in list(target.keys()):
            if key.startswith("--nts-mt-c-shadow-"):
                target[key] = _scale_shadow_blur(target[key], 0.7)
        # Transparent + per-frame effects off: use fully transparent instead of "present but faint" to avoid leftover edges.
        for key in ("--nts-mt-disp",):
            target[key] = "rgba(0, 0, 0, 0)"
        for key in ("--nts-mt-dynamic", "--nts-mt-dynamic-reflect", "--nts-mt-liquid",
                    "--nts-mt-noise", "--nts-mt-spotlight"):
            target[key] = "0"
        # The infinitely looping liquid drift is the main cost saver mode must cut: setting liquid to 0
        # above only makes the gradient static, but if --nts-mt-anim is still infinite the browser keeps
        # repainting every frame -- turning it off would be pointless. The compositor-side drift
        # (--nts-mt-anim-x) dies with it.
        target["--nts-mt-anim"] = "none"
        target["--nts-mt-anim-x"] = "none"
        target["--nts-mt-will-change"] = "auto"
        # The glass surface is painted from 7 stacked background layers. Making variables transparent only
        # means "painted but invisible" -- the layers are still composited; saver must really paint fewer
        # layers -- purely decorative gradient layers are set to none, keeping only the base tint and dye
        # (the look degrades from "liquid glass" to "flat frosted fill", the price saver mode should pay).
        for key in ("--nts-mt-inner-img", "--nts-mt-inner2", "--nts-mt-sheen-img", "--nts-mt-noise-img",
                    "--nts-mt-ambient-img", "--nts-mt-spot"):
            if key in target:
                target[key] = "none"
    elif quality == "high":
        # Stronger layered highlights, finer shadows (slightly less blur so the glass layering reads more clearly).
        for key in ("--nts-mt-ambient", "--nts-mt-inner", "--nts-mt-edge"):
            if key in target:
                target[key] = _boost_alpha(target[key], 1.15)
        if "--nts-mt-shadow-blur" in target:
            target["--nts-mt-shadow-blur"] = _scale_px(target["--nts-mt-shadow-blur"], 0.85)
    elif quality == "ultra":
        # Ultra must differ visibly from balanced: otherwise two of the four quality tiers are the same
        # thing and switching does nothing. More blur, wider dispersion and stronger highlights are the
        # reason to pick it.
        for key in ("--nts-mt-ambient", "--nts-mt-inner", "--nts-mt-edge"):
            if key in target:
                target[key] = _boost_alpha(target[key], 1.3)
        for key in ("--nts-mt-blur", "--nts-mt-disp-blur", "--nts-mt-refract-blur"):
            if key in target:
                target[key] = _scale_px(target[key], 1.15)
        # Raise component-level blur too, otherwise built-in components keep the balanced-tier thickness.
        for key in list(target.keys()):
            if key.startswith("--nts-mt-c-blur-"):
                target[key] = _scale_px(target[key], 1.15)
        if "--nts-mt-shadow-blur" in target:
            target["--nts-mt-shadow-blur"] = _scale_px(target["--nts-mt-shadow-blur"], 1.15)
        for key in list(target.keys()):
            if key.startswith("--nts-mt-c-shadow-"):
                target[key] = _scale_shadow_blur(target[key], 1.15)


def compile_materials(materials: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """Materials -> --nts-mt-* variables (one set for light, one for dark).

    The output is **complete values** (colors already carry alpha, shadows are already
    assembled shorthands); the loader and the panel preview only concatenate strings and
    never recompute numbers -- so preview and app windows cannot drift apart from
    "each side computing it separately".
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
            # In dark themes the glass base must be darkened: host dark-theme text is light, and if the glass
            # base is still white (tint defaults to white), higher opacity gives light text on white, which is
            # unreadable. Mix in dark gray rather than pure black -- the user's dye must still show through.
            tint = _mix_rgb(tint, (16, 20, 28, 1.0), 0.62)
        opacity = float(values.get("opacity", 0.72))
        tint_strength = float(values.get("tintStrength", 0.35))
        target["--nts-mt-bg"] = _rgba(tint, opacity * tint_strength)

        dye_a = _parse_color(values.get("dyePrimary")) or (125, 211, 252, 1.0)
        dye_b = _parse_color(values.get("dyeSecondary")) or (167, 139, 250, 1.0)
        # Warmth modifies the dye itself: the background layer has no clean place for hue-rotate (it would
        # also shift text color), and the old --nts-mt-dye-warmth had no consumer, so the slider was dead.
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
        # Liquid strength also scales dye density: the stronger the liquid, the more visible the flowing dye.
        # The old --nts-mt-liquid-alpha was just a number that no rule consumed.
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
            # box-shadow is a comma-separated multi-layer declaration; a none in any layer invalidates the
            # whole thing, so "no shadow" must be a valid fully transparent layer, not none.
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

    # Derived variables (v2): CSS needs "precomputed" composite values so the stylesheet does no color/duration math.
    # This way toggle params (noise, spotlight, dynamic reflection, reduced motion) emit inert values when off,
    # CSS needs no conditionals, and alpha=0 elements no longer burn GPU by still being composited every frame.
    for target, dark_mode in ((light, False), (dark, True)):
        lig = resolve_section(materials, "lighting", dark_mode)
        edge_color = _parse_color(lig.get("edgeColor")) or (255, 255, 255, 1.0)
        edge_base = float(lig.get("edgeAlpha", 0.35)) * float(lig.get("edgeIntensity", 0.4))
        for side, side_key in (("t", "edgeTop"), ("b", "edgeBottom"), ("l", "edgeLeft"), ("r", "edgeRight")):
            target["--nts-mt-edge-" + side] = _rgba(edge_color, edge_base * float(lig.get(side_key, 0.25)))
        if lig.get("innerDouble"):
            # The second highlight sits in the opposite inner corner to convey double-layer glass thickness.
            # The old value was a bare rgba, which cannot be painted as a background-image layer at all.
            target["--nts-mt-inner2"] = (
                "radial-gradient(circle at 28% 24%, "
                + _rgba(edge_color, edge_base * 0.5)
                + " 0%, rgba(0, 0, 0, 0) 58%)"
            )
        else:
            target["--nts-mt-inner2"] = "none"
        liq = resolve_section(materials, "refraction", dark_mode)
        # dynamicReflect off = hide ambient reflection (ambient layer fully transparent), more thorough than just stopping the animation
        if not lig.get("dynamicReflect"):
            target["--nts-mt-ambient"] = "rgba(0, 0, 0, 0)"
        liquid_on = bool(liq.get("liquid"))
        dynamic_on = bool(lig.get("dynamic"))
        # Drift geometry, computed once here and reused by --nts-mt-drift-size below. The big
        # .chat-window surface no longer animates background-position (that repaints the whole
        # window at display refresh rate forever and pegged laptop GPUs); its dye layer now lives
        # on a ::after that the loader moves with a compositor-only transform. The transform needs
        # the two components of drift-size as separate values, plus the equivalent translateX.
        dyn_range = _clamp(float(lig.get("dynamicRange", 45.0)), 0.0, 200.0)
        liq_range = _clamp(float(liq.get("liquidRange", 50.0)), 0.0, 200.0)
        drift_w = round(_clamp(100.0 + dyn_range, 100.0, 320.0), 1)
        drift_h = round(_clamp(100.0 + liq_range * 0.6, 100.0, 320.0), 1)
        target["--nts-mt-drift-x"] = f"{drift_w:g}%"
        target["--nts-mt-drift-h"] = f"{drift_h:g}%"
        # translateX of the overlay by its own overflow (drift_w - 100)% of the window width:
        # at the 50% keyframe the overlay's right edge lands exactly on the window's right edge,
        # which is where the old background-position 0% 50% -> 100% 50% travel ended.
        drift_shift = round(-(drift_w - 100.0) / drift_w * 100.0, 6) + 0.0
        target["--nts-mt-drift-shift"] = f"{drift_shift:.6f}%"
        target["--nts-mt-anim-x"] = "none"
        target["--nts-mt-will-change"] = "auto"
        if liquid_on or dynamic_on:
            # Duration of one drift cycle: 120 / speed. The old 30 / speed gave 5s cycles and the glass
            # surface looked wind-blown; Apple's "almost still flow" needs 20s or more.
            liquid_dur = _clamp(120.0 / max(0.5, float(liq.get("liquidSpeed", 9.0))), 10.0, 90.0)
            dynamic_dur = _clamp(120.0 / max(0.5, float(lig.get("dynamicSpeed", 6.0))), 10.0, 90.0)
            if liquid_on and dynamic_on:
                dur = min(liquid_dur, dynamic_dur)
            else:
                dur = liquid_dur if liquid_on else dynamic_dur
            smooth = _clamp(float(liq.get("liquidSmooth", 70.0)) / 100.0, 0.0, 1.0)
            # Smoothness is a continuous 0-100 slider and cannot have just three steps: if 70 and 83 look identical, the slider is useless.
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
            # Higher density means smaller gaps between grains at the same dot size -- visually "denser".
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
            # The panel's "disable animation / reduce motion" must also stop the infinitely looping drift
            # animation, not rely solely on the system-level prefers-reduced-motion.
            target["--nts-mt-anim"] = "none"
            target["--nts-mt-anim-x"] = "none"
            target["--nts-mt-will-change"] = "auto"
        if anim.get("spotlight"):
            spot_a = float(anim.get("spotIntensity", 0.35)) * 0.5
            # spotSpeed used to be a dead param: it was only written to theme.json and no rule consumed it.
            # Here it becomes a "spot radius multiplier" (faster = larger and softer), multiplied onto the
            # radius variable via calc, so spotRadius and spotSpeed both take effect.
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
        # The Apple glass look is not "one outline" but five things stacked: a top specular line, a soft
        # glow band below it, a bottom rim darkened by refraction, a full-surface inner glow, and slight
        # edge dispersion. This block also wires up the 15 params that v1.6.0 "computed but no CSS
        # consumed" -- dragging those sliders used to only change theme.json with no visible effect,
        # a clear fake feature.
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
        # v1.6.10 optical reinforcement: a pointer-following specular rim band + edge darkening + two-way
        # dispersion color split. The rim band is positioned by var(--nts-mt-mx/-my) -- the loader writes
        # those two variables on pointer move, so the highlight travels along the glass edge instead of
        # being pinned to a fixed angle.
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
        # dispAlpha used to go only into --nts-mt-disp, which nothing consumed, so the dispersion alpha slider was dead.
        disp_a = _clamp(disp_strength * (0.35 + disp_alpha * 1.2), 0.0, 0.55)
        target["--nts-mt-disp-warm"] = _rgba((255, 126, 176, 1.0), round(disp_a, 3))
        target["--nts-mt-disp-cool"] = _rgba((126, 214, 255, 1.0), round(disp_a, 3))
        # Bottom refracted light line: thick glass bends light back at the bottom edge. box-shadow only, no layout impact.
        under_a = _clamp(edge_base * (0.22 + edge_bottom * 0.5), 0.0, 0.34)
        target["--nts-mt-under-glow"] = _rgba((255, 255, 255, 1.0), round(under_a, 3))

    # Component-level overrides: only components with mode=preset/custom emit their own variables;
    # other components inherit the globals in CSS via var(--nts-mt-c-<prop>-<comp>, var(--nts-mt-<prop>)).
    # Always prefixed with c- to avoid clashing with global params (radiusButton / radiusInput / radiusDialog).
    for comp, entry in (materials.get("components") or {}).items():
        if comp not in COMPONENTS or not isinstance(entry, dict):
            continue
        mode = entry.get("mode", "inherit")
        if mode == "inherit":
            continue
        style: dict[str, Any] = {}
        if mode == "preset" and entry.get("preset") in PRESETS:
            preset = PRESETS[entry["preset"]]
            style = {
                "opacity": preset["global"]["opacity"],
                "blur": preset["global"]["blur"],
                "radius": preset["surface"]["radius"],
                "borderWidth": preset["surface"]["borderWidth"],
                "shadowStrength": preset["surface"]["shadowStrength"],
            }
        for key in COMPONENT_PARAMS:
            if key in entry:
                style[key] = entry[key]
        for target, dark_mode in ((light, False), (dark, True)):
            glob = resolve_section(materials, "global", dark_mode)
            surf = resolve_section(materials, "surface", dark_mode)
            if "opacity" in style:
                tint = _parse_color(glob.get("tint")) or (255, 255, 255, 1.0)
                if dark_mode:
                    # Same darkened base as the global --nts-mt-bg in dark mode, otherwise a
                    # component with its own opacity turns back into white glass under light text.
                    tint = _mix_rgb(tint, (16, 20, 28, 1.0), 0.62)
                tint_strength = float(glob.get("tintStrength", 0.35))
                comp_opacity = _clamp(float(style["opacity"]), 0.0, 1.0)
                target[f"--nts-mt-c-bg-{comp}"] = _rgba(tint, comp_opacity * tint_strength)
            if "shadowStrength" in style:
                comp_strength = _clamp(float(style["shadowStrength"]), 0.0, 1.0)
                if comp_strength <= 0.001:
                    # Same as --nts-mt-shadow: none must not appear in a multi-layer box-shadow.
                    target[f"--nts-mt-c-shadow-{comp}"] = "0 0 0 rgba(0, 0, 0, 0)"
                else:
                    distance = float(surf.get("shadowDistance", 8.0))
                    blur = float(surf.get("shadowBlur", 24.0))
                    spread = float(surf.get("shadowSpread", 0.0))
                    target[f"--nts-mt-c-shadow-{comp}"] = (
                        f"0 {round(distance, 2):g}px {round(blur, 2):g}px {round(spread, 2):g}px "
                        f"rgba(0, 0, 0, {round(comp_strength * 0.45, 3)})"
                    )
            for key, value in style.items():
                if key in ("opacity", "shadowStrength"):
                    continue
                target[f"--nts-mt-c-{_kebab(key)}-{comp}"] = _css_value(PARAM_BY_KEY[key], value)

    quality = materials.get("quality", "balanced")
    if quality not in QUALITY_MODES:
        quality = "balanced"
    apply_quality(light, quality)
    apply_quality(dark, quality)

    return light, dark


def material_attributes(materials: dict[str, Any]) -> dict[str, str]:
    """Material attributes the loader sets on <html> (CSS uses them for performance downgrades / on-off gating)."""
    quality = materials.get("quality", "balanced")
    if quality not in QUALITY_MODES:
        quality = "balanced"
    return {
        "data-nts-mt": "1",
        "data-nts-mt-quality": quality,
        "data-nts-mt-preset": str(materials.get("preset", "custom")),
    }
