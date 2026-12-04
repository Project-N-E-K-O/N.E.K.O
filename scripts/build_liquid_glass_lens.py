#!/usr/bin/env python3
"""Deterministically pack the Liquid Glass Lens theme package.

Usage (from the repo root or this directory):

    python3 scripts/build_liquid_glass_lens.py [output.zip]
    python3 scripts/build_liquid_glass_lens.py --preview

Writes assets/themes/liquid-glass-lens.zip by default and prints its sha256.
The ZIP is byte-for-byte reproducible: fixed entry order (manifest first, then
sorted assets), fixed timestamps, and fixed compression level.

--preview rebuilds the source ZIP, then regenerates preview.html next to this
script: a standalone material preview embedding the rendered stylesheet
(effects on) plus a representative snapshot of the app's glass composite
formulas. The snapshot is not generated from styles.css; verify it when those
rules change.
"""
from __future__ import annotations

import hashlib
import sys
import zipfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "assets" / "themes" / "liquid-glass-lens"
_DEFAULT_OUTPUT = SRC.parent / "liquid-glass-lens.zip"
_FIXED_DATE = (2026, 1, 1, 0, 0, 0)

_PREVIEW_COMPOSITES = """\
/* ==== glass composites: theme-var-driven snapshot of styles.css rules (verify when styles change) ==== */
:root {
  --chat-theme-edge-glow: inset 0 0 var(--nts-panel-glow-size, 24px)
    color-mix(in srgb, var(--nts-panel-glow-color)
      calc(100% * var(--nts-panel-glow-strength, 1) * var(--neko-chat-opacity-factor, 1)), transparent);
  --chat-theme-panel-edge: inset 0 0 16px color-mix(in srgb, var(--nts-panel-glow-color, white)
    calc(36% * var(--nts-panel-edge-gradient, 0)), transparent);
  --chat-theme-panel-inner: inset 0 -4px 10px rgb(0 0 0 / calc(0.24 * var(--nts-panel-inner-glow, 0)));
  --chat-theme-glass-lens: inset 0 0 5px 1px rgb(255 255 255 / calc(0.42 * var(--nts-glass-lens, 0)));
  --chat-theme-glass-thickness:
    inset 0 1px 0 rgb(255 255 255 / calc(0.55 * var(--nts-glass-thickness, 0))),
    inset 0 -1px 0 rgb(0 0 0 / calc(0.38 * var(--nts-glass-thickness, 0)));
  --chat-theme-glass-dispersion:
    inset 1px 1px 0 rgb(255 180 115 / calc(0.48 * var(--nts-glass-dispersion, 0))),
    inset -1px -1px 0 rgb(120 181 255 / calc(0.48 * var(--nts-glass-dispersion, 0)));
  --chat-theme-panel-decoration: var(--chat-theme-panel-depth), var(--chat-theme-panel-shadow,
    var(--chat-theme-edge-glow, inset 0 0 transparent));
  --chat-theme-panel-shadow: var(--chat-theme-panel-outline, inset 0 0 transparent),
    var(--chat-theme-edge-glow, inset 0 0 transparent);
  --chat-theme-panel-sheen: linear-gradient(135deg,
    rgb(255 255 255 / calc(0.45 * var(--nts-panel-sheen))) 0, transparent 46%);
  --chat-theme-panel-corner-color: color-mix(in srgb, var(--nts-panel-glow-color, white)
    calc(45% * var(--nts-panel-corner-glow)), transparent);
  --chat-theme-panel-corners:
    radial-gradient(ellipse at top left, var(--chat-theme-panel-corner-color), transparent 42%),
    radial-gradient(ellipse at top right, var(--chat-theme-panel-corner-color), transparent 42%),
    radial-gradient(ellipse at bottom left, var(--chat-theme-panel-corner-color), transparent 42%),
    radial-gradient(ellipse at bottom right, var(--chat-theme-panel-corner-color), transparent 42%);
  --chat-theme-panel-tint: linear-gradient(var(--nts-panel-glass-tint), var(--nts-panel-glass-tint));
  --chat-theme-bubble-tint: linear-gradient(var(--nts-bubble-glass-tint), var(--nts-bubble-glass-tint));
  --chat-theme-glass-caustic: radial-gradient(ellipse at center,
    rgb(255 255 255 / calc(0.30 * var(--nts-glass-caustic))), transparent 62%);
  --chat-theme-glass-sweep: linear-gradient(115deg,
    transparent 38%, rgb(255 255 255 / calc(0.55 * var(--nts-glass-sheen))) 50%, transparent 62%);
}
"""

_PREVIEW_SCAFFOLD = """\
/* ==== preview scaffold: representative app composite + element paint paths ==== */
* { box-sizing: border-box; margin: 0; }
html { font-family: var(--neko-ui-font, system-ui, "Segoe UI", sans-serif); }
body { min-height: 100vh; }
.stage {
  position: relative; min-height: 100vh; overflow: hidden;
  display: grid; place-items: center; padding: 56px 24px;
  background: var(--stage-bg);
}
.blob { position: absolute; border-radius: 50%; filter: blur(70px); opacity: .9; }
.caption { position: fixed; top: 14px; left: 16px; z-index: 9; display: flex; gap: 10px; align-items: center;
  font-size: 12px; color: #6b7079; }
html[data-theme="dark"] .caption { color: #93a9c2; }
.toggle { cursor: pointer; border: 1px solid rgba(127,140,160,.4); background: rgba(255,255,255,.5);
  border-radius: 999px; padding: 4px 12px; font-size: 12px; color: #22252b; }
html[data-theme="dark"] .toggle { background: rgba(255,255,255,.12); color: #e8f1fa; }

.chat-window { position: relative; width: 480px; height: 660px; border-radius: 27px;
  box-shadow: var(--nts-shadow, none); }

/* ---- .chat-body paint path (styles.css:1006) ---- */
.chat-body {
  position: absolute; inset: 0; border-radius: 27px; overflow: hidden;
  --chat-theme-body-fill: color-mix(in srgb, var(--nts-chat-bg) calc(100% * var(--neko-chat-opacity-factor, 1)), transparent);
  --chat-theme-tint: linear-gradient(var(--nts-glass-tint, transparent), var(--nts-glass-tint, transparent));
  background-color: var(--chat-theme-body-fill);
  background-image: var(--chat-theme-tint, none), var(--nts-chat-gradient, none);
  background-repeat: no-repeat, no-repeat;
  backdrop-filter: var(--nts-glass-filter, var(--nts-chat-blur, none));
  --chat-theme-pointer-x: 50%; --chat-theme-pointer-y: 0%;
}
/* ---- glass overlay (styles.css:.chat-body::before) ---- */
.chat-body::before {
  content: ""; position: absolute; inset: 0; border-radius: inherit; pointer-events: none;
  --chat-theme-ambient-light: radial-gradient(ellipse at var(--chat-theme-pointer-x, 50%) var(--chat-theme-pointer-y, 0%),
    rgb(255 255 255 / calc(0.22 * var(--nts-ambient-glow, 0))), transparent 65%);
  --chat-theme-specular-light: radial-gradient(ellipse at var(--chat-theme-pointer-x, 28%) var(--chat-theme-pointer-y, 14%),
    rgb(255 255 255 / var(--nts-glass-specular, 0)), transparent 48%);
  --chat-theme-glass-images: var(--chat-theme-glass-caustic, none), var(--chat-theme-glass-sweep, none),
    var(--chat-theme-ambient-light, none), var(--chat-theme-specular-light, none),
    var(--chat-theme-noise-image, none);
  background-image: var(--chat-theme-glass-images);
  background-size: 170% 180%, 220% 100%, auto, auto, 80px 80px;
  background-position: center; background-repeat: no-repeat, no-repeat, no-repeat, no-repeat, repeat;
  animation: var(--chat-theme-glass-motion, none) 13s ease-in-out infinite alternate;
}
@keyframes neko-package-glass {
  from { background-position: 20% 75%, 100% 50%, center, center, center; }
  to { background-position: 80% 25%, 0% 50%, center, center, center; }
}

/* ---- .message-list paint path (styles.css:1077) ---- */
.message-list {
  position: absolute; inset: 20px 16px 92px; overflow: auto; padding: 18px 16px;
  display: flex; flex-direction: column; gap: 14px;
  border-radius: var(--nts-chat-panel-radius, 0);
  corner-shape: var(--chat-theme-corner-shape, round);
  background-color: color-mix(in srgb, var(--nts-chat-panel-bg, transparent)
    calc(100% * var(--neko-chat-opacity-factor, 1)), transparent);
  background-image: var(--chat-theme-panel-corners, none), var(--chat-theme-panel-sheen, none),
    var(--chat-theme-panel-tint, none), var(--nts-chat-panel-gradient, none);
  box-shadow: var(--chat-theme-panel-decoration, var(--chat-theme-panel-shadow, var(--chat-theme-edge-glow, none)));
  backdrop-filter: var(--nts-panel-glass-blur, none);
}

/* ---- bubbles (styles.css:1294) ---- */
.message-bubble {
  max-width: 78%; padding: 10px 13px; font-size: 14px; line-height: 1.55;
  border-radius: var(--nts-bubble-radius, 8px 16px 16px 16px);
  box-shadow: inset 0 0 0 var(--chat-theme-bubble-border-width, 1px) var(--chat-theme-bubble-border, transparent),
    0 5px 14px rgba(53, 72, 104, 0.05);
}
.message-bubble-assistant {
  --chat-theme-bubble-border: var(--nts-ai-bubble-border, var(--nts-glass-rim));
  --chat-theme-bubble-border-width: var(--nts-ai-bubble-border-width);
  background: var(--chat-theme-bubble-veil,
    var(--chat-theme-bubble-tint, none), var(--nts-ai-bubble-gradient, none), var(--nts-ai-bubble-bg, #fff));
  color: var(--nts-ai-bubble-text, #273042);
  backdrop-filter: var(--chat-theme-bubble-filter, var(--nts-bubble-glass-filter, none));
  align-self: flex-start;
}
.message-bubble-user {
  --chat-theme-bubble-border: var(--nts-user-bubble-border, var(--nts-glass-rim));
  --chat-theme-bubble-border-width: var(--nts-user-bubble-border-width);
  border-radius: var(--nts-bubble-radius, 16px 8px 16px 16px);
  background: var(--chat-theme-bubble-veil,
    var(--chat-theme-bubble-tint, none), var(--nts-user-bubble-gradient, none), var(--nts-user-bubble-bg, #b9d6ff));
  color: var(--nts-user-bubble-text, #142033);
  backdrop-filter: var(--chat-theme-bubble-filter, var(--nts-bubble-glass-filter, none));
  align-self: flex-end;
}
.message-bubble-tool { background: var(--nts-tool-bubble-bg); color: var(--nts-tool-bubble-text);
  align-self: flex-start; font-size: 12.5px; }
.meta { font-size: 11px; opacity: .7; margin-bottom: 3px; }
code { background: var(--nts-code-bg); color: var(--nts-code-text); padding: 1px 5px; border-radius: 6px;
  font-size: 12.5px; }
a { color: var(--nts-link); }
.status { background: var(--nts-status-bg); color: var(--nts-status-text); font-size: 12px;
  padding: 4px 10px; border-radius: 999px; align-self: flex-start; }

/* ---- composer ---- */
.composer { position: absolute; left: 16px; right: 16px; bottom: 16px; height: 64px;
  display: flex; align-items: center; gap: 10px; padding: 0 10px 0 16px;
  border-radius: var(--nts-radius, 16px); corner-shape: var(--chat-theme-corner-shape, round);
  background: color-mix(in srgb, var(--nts-input-bg) calc(100% * var(--neko-chat-opacity-factor, 1)), transparent);
  border: 1px solid color-mix(in srgb, var(--nts-input-border) calc(100% * var(--neko-chat-opacity-factor, 1)), transparent);
  color: var(--nts-input-text); font-size: 13px;
  box-shadow: inset 0 1px 0 var(--nts-glass-highlight, transparent); }
.composer .ph { color: var(--nts-input-placeholder); }
.send { margin-left: auto; width: 44px; height: 44px; border-radius: 50%; border: none;
  background: var(--nts-send-bg); color: var(--nts-send-text); font-size: 18px; cursor: pointer;
  box-shadow: 0 6px 14px -6px color-mix(in srgb, var(--nts-send-bg) 60%, transparent); }
"""

_PREVIEW_BODY = """\
<div class="caption">
  <button class="toggle" id="toggle" type="button">Day / Ocean 切换</button>
  <span>Liquid Glass · Lens — effects on（高级玻璃动效开启）</span>
</div>
<div class="stage" id="stage">
  <div class="blob" style="width:340px;height:340px;left:-80px;top:-60px;background:var(--blob-1)"></div>
  <div class="blob" style="width:300px;height:300px;right:-70px;top:120px;background:var(--blob-2)"></div>
  <div class="blob" style="width:280px;height:280px;left:30%;bottom:-90px;background:var(--blob-3)"></div>
  <div class="chat-window">
    <div class="chat-body" id="chatBody">
      <div class="message-list">
        <div class="message-bubble message-bubble-tool">▍已接入 <b>Liquid Glass · Lens</b> 主题包 · v1.0.0</div>
        <div class="message-bubble message-bubble-assistant">
          <div class="meta">N.E.K.O</div>
          镜深、厚度、色散与滤镜均由主题包字段驱动；这里展示的是当前配方的 CSS 材质预览。
          边缘是<b>窄而有方向</b>的反光，中心保持通透；指针移动时高光会跟着你走 ✧
        </div>
        <div class="message-bubble message-bubble-user">
          <div class="meta">你</div>
          效果关掉（不勾选高级效果）会变成什么样？
        </div>
        <div class="message-bubble message-bubble-assistant">
          <div class="meta">N.E.K.O</div>
          仍然是一块磨砂厚玻璃：<code>blur(14px)</code> 常驻 + 镜深、边缘厚度与色散不受开关限制，只是扫掠/焦散/噪点这些动效层收起来了。
        </div>
        <div class="status">● 连接正常 · 玻璃呼吸中</div>
        <div class="message-bubble message-bubble-user">
          <div class="meta">你</div>
          这就是当前预览的效果吗？<a href="#">看看参数表</a>
        </div>
      </div>
      <div class="composer"><span class="ph">给 N.E.K.O 说点什么…</span><button class="send" type="button">➤</button></div>
    </div>
  </div>
</div>
<script>
  const root = document.documentElement;
  document.getElementById("toggle").addEventListener("click", () => {
    root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
  });
  const body = document.getElementById("chatBody");
  body.addEventListener("pointermove", (event) => {
    const rect = body.getBoundingClientRect();
    body.style.setProperty("--chat-theme-pointer-x", ((event.clientX - rect.left) / rect.width * 100).toFixed(1) + "%");
    body.style.setProperty("--chat-theme-pointer-y", ((event.clientY - rect.top) / rect.height * 100).toFixed(1) + "%");
  });
</script>
"""

_PREVIEW_STAGE_VARS = """\
:root { --stage-bg: #cfdeed; --blob-1: #b5d8ff; --blob-2: #ffd9b8; --blob-3: #e7c4a0; }
:root[data-theme="dark"] { --stage-bg: #193f64; --blob-1: #245694; --blob-2: #42346e; --blob-3: #2f6ea8; }
"""


def entries() -> list[tuple[str, Path]]:
    manifest = SRC / "manifest.json"
    if not manifest.is_file():
        raise SystemExit("manifest.json not found next to build.py")
    files = [
        (f"assets/neko/ui/{path.name}", path)
        for path in sorted((SRC / "assets" / "neko" / "ui").glob("*.json"))
    ]
    if not files:
        raise SystemExit("no assets/neko/ui/*.json resources found")
    return [("manifest.json", manifest), *files]


def build(output: Path) -> str:
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for name, path in entries():
            info = zipfile.ZipInfo(name, date_time=_FIXED_DATE)
            # Keep the archive byte-identical across Linux, macOS and Windows.
            # ZipInfo otherwise derives this field from the host platform.
            info.create_system = 3
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, path.read_bytes())
    return hashlib.sha256(output.read_bytes()).hexdigest()


def build_preview() -> None:
    sys.path.insert(0, str(SRC.parents[2]))
    from services.theme_packages import parse_package  # noqa: PLC0415

    # Never render a stale archive: the preview must reflect the checked-in
    # manifest and resources even when those files changed without a rebuild.
    digest = build(_DEFAULT_OUTPUT)
    data = _DEFAULT_OUTPUT.read_bytes()
    css = parse_package(data).stylesheet(True)
    html = (
        "<!doctype html>\n<html lang=\"zh-CN\" data-theme=\"light\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        "<title>Liquid Glass · Lens — 材质预览</title>\n<style>\n"
        + _PREVIEW_STAGE_VARS
        + "\n/* ==== rendered theme stylesheet (services.theme_packages.stylesheet(effects=True)) ==== */\n"
        + css
        + "\n"
        + _PREVIEW_COMPOSITES
        + "\n"
        + _PREVIEW_SCAFFOLD
        + "</style>\n</head>\n<body>\n"
        + _PREVIEW_BODY
        + "</body>\n</html>\n"
    )
    (SRC / "preview.html").write_text(html, encoding="utf-8")
    print(f"preview written: {SRC / 'preview.html'}")
    print(f"source zip sha256={digest}")


def main() -> None:
    if "--preview" in sys.argv[1:]:
        build_preview()
        return
    output = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else _DEFAULT_OUTPUT
    digest = build(output)
    print(f"{output} sha256={digest}")


if __name__ == "__main__":
    main()
