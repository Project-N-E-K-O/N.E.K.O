# Theme packages: data-only appearance distribution

This document describes the host-managed theme package system that replaced the
private appearance publish channel. Themes are **data**: a `.neko-theme` archive
carries palettes, a material preset and optional background images. The host
validates, stores, compiles and serves them; a plugin (or a marketplace, later)
only *hands over* package bytes. Nothing in a theme can execute code or name a
host CSS variable.

## Problem

Before this change, distributing an appearance meant one of two bad options:

1. **Loader injection** — the theme plugin rewrote host templates to load its
   own JS/CSS, which polled a plugin-owned API and wrote `<style>` tags into
   host pages. Themes were effectively code: any compromise of the theme
   pipeline was code execution inside the host page, and every update raced
   the host's own styles.
2. **The private appearance publish channel** — the plugin published a live
   snapshot over an RPC channel gated by an approval digest
   (`NEKO_THEME_STUDIO_APPROVED_PACKAGE_SHA256`), with a 10 s lease, a
   heartbeat timer, and an in-memory image store inside the plugin server.
   Correct, but the marketplace story was still "ship a code plugin and get
   the operator to pin its digest", and background images only lived as long
   as the plugin process.

Both options leaked host internals (variable names, injection points) and
made a theme unreviewable at a glance.

## Design

### The package

A `.neko-theme` file is a flat zip archive:

```
theme.json            (<= 8 KiB, UTF-8 JSON, strict schema)
<image>.jpg|png|webp|gif   (each <= 4 MiB, referenced by theme.json)
```

- At most 8 entries; at most 32 MiB total; no directories, no duplicate
  entries, no path components — every entry must be a flat file name.
- Every entry must be either `theme.json` or an image referenced by a
  palette; unreferenced entries are rejected.
- `theme.json` (strict, `extra="forbid"`):

```json
{
  "schema_version": 1,
  "name": "YUI · Ice Moon (material)",
  "light":  { "accent": "#6d5bd0", "surface": "#ffffff", "text": "#101a2a",
              "assistant_bubble": "#ffffff", "user_bubble": "#b9b0e8",
              "panel_opacity": 0.26, "blur_px": 22,
              "background_image": "yui.jpg" },
  "dark":   { ... },
  "material": { "preset": "liquid", "quality": "ultra" }
}
```

- Palette fields are the ten semantic fields the renderer already
  understands: five colors (`#rrggbb` / `#rrggbbaa`), two opacities (0..1),
  `blur_px` (0..24) and a `background_image` file name. `material` is either
  absent/null or `{preset, quality}` with `preset ∈ {clear, frosted, liquid,
  smoke, soft, prism}` and `quality ∈ {saver, balanced, high, ultra}`.
- **No host CSS variable names appear anywhere in the package.** The format
  is stable across host refactors by construction.

#### Gradients

Flat colours alone flatten the library. Of the studio's 102 built-in presets,
92 paint a window gradient, 94 a message-panel gradient and 74 each a bubble
gradient — the gradients, not the near-white base colours, are what makes one
preset recognisable from another. A palette therefore carries a `gradients`
object keyed by the host's semantic slots:

```json
"light": {
  "surface": "#fdf3e8", "accent": "#c96a32",
  "gradients": {
    "surface":          { "angle": 160, "stops": [["#fff8f0", 0], ["#fcebd8", 0.55], ["#f7ddc2", 1]] },
    "panel":            { "angle": 165, "stops": [["#fffbf5d1", 0], ["#f7dec7b8", 1]] },
    "assistant_bubble": { "angle": 135, "stops": [["#fffbf5f0", 0], ["#fffbf5b8", 1]] },
    "user_bubble":      { "angle": 135, "stops": [["#e28d58", 0], ["#be693d", 1]] }
  }
}
```

- Slots are `surface`, `panel`, `assistant_bubble`, `user_bubble`; an unknown
  slot rejects the package rather than being ignored.
- `angle` is an integer 0..360; `stops` is 2..6 `[color, offset]` pairs with
  offsets in 0..1 and non-decreasing. Colours use the same `#rrggbb(aa)` shape
  as the palette, so a translucent stop keeps its alpha (the studio's own
  bubble gradients fade 94% → 72%).
- Both sides enforce the same bounds: the packager drops a gradient it cannot
  parse rather than approximating it, and the host rejects the whole package on
  a malformed one. Four gradients on both sides add about 1.5 KiB to
  `theme.json`, well inside the 8 KiB cap.
- The host compiles the stops into its own `--neko-appearance-<slot>_gradient`
  values and announces each slot as a `data-neko-appearance` token. Under a
  material theme the same gradient is injected as `--neko-material-underlay`
  (one layer above the dye, below the highlights), so the glass wash still sits
  on top of the theme's own colour ramp.

#### Chrome and typography

A preset also states its geometry, elevation, outlines, control fills, scrollbar
and font — the parts that made one preset feel "sharp" and another "soft" even
when their palettes were close. A palette carries a `chrome` object:

```json
"light": {
  "chrome": {
    "radii":    { "window": 22, "panel": 26, "bubble": 18, "control": 14 },
    "shadow":   { "x": 0, "y": 14, "blur": 34, "spread": 0, "color": "#6b3e2029" },
    "borders":  { "panel": { "color": "#eed7bd", "width": 1 },
                  "assistant_bubble": { "color": "#eed7bd", "width": 1 },
                  "user_bubble": { "color": "#b85c2c8c", "width": 1.5 } },
    "surfaces": { "composer": { "bg": "#fffbf59e", "border": "#c96a3257", "text": "#3b2a1b" },
                  "button":   { "bg": "#fffbf58c", "text": "#3b2a1b" },
                  "send":     { "bg": "#c96a32", "text": "#101418" },
                  "topbar":   { "bg": "#fffbf5eb", "text": "#3b2a1b" } },
    "bubble_text": { "user": "#101418", "assistant": "#3b2a1b" },
    "scrollbar": { "track": "#fffbf54c", "thumb": "#c96a3273" },
    "font":      { "size": 14, "family": "Georgia, \"Songti SC\", serif" }
  }
}
```

- Every section and slot is a closed set: an unknown key rejects the package.
  `radii` is 0..40 px, `shadow` offsets 0..40 px and blur 0..80 px (no `inset`,
  one layer only), `borders.width` 0..4 px, `font.size` 11..20 px, and
  `font.family` must match `^[A-Za-z0-9 ,"'-]{1,120}$` so it can never close the
  declaration it is written into.
- The studio states lengths in px or rem; the packager converts rem at 16 px and
  clamps to the same bounds, so a preset that is already legal stays byte-equal.
- Outlines are painted as `inset` box-shadow, never `border`: a border changes
  the box model, and the chat window would shrink from 430×860 to 428×858 and
  re-wrap every message. The window's elevation and its rim share one
  `box-shadow` list for the same reason.
- The scrollbar rule needs `!important` because the host's own neutral dark-mode
  rule (`[data-theme="dark"] * { scrollbar-color: ... !important }`) would
  otherwise win.
- Under a material theme the glass layer keeps ownership of the window's
  background, elevation and inner rim; `chrome` still supplies radii, scrollbar
  and typography, which is what the presets actually differ in.
- A full `chrome` plus four gradients keeps `theme.json` at ~2.3 KiB worst case
  over the whole built-in library, against the 8 KiB cap.

### The host store (`app/main_server/theme_store.py`)

Themes live under `<data root>/themes/`:

```
themes/
  index.json                    {"active": "<package sha256>"}
  assets/<sha256>.<ext>         content-addressed images, shared across themes
  <package sha256>/theme.json   stored copy (image names replaced by ids)
  <package sha256>/snapshot.json  compiled snapshot, written LAST
```

- `theme_id` = sha256 of the whole package: importing the same bytes twice is
  idempotent (the second import only moves the active pointer).
- Every file is written atomically (`.tmp` + `os.replace`); `snapshot.json` is
  written last, so its presence marks a complete theme directory. A partially
  written directory is ignored and fully rewritten by the next import.
- Images are stored content-addressed and deduplicated: two themes that ship
  the same photo share one asset file.
- `reset` only clears the active pointer — stored themes survive and can be
  re-activated by importing their package again.

### Material compilation (`app/main_server/theme_material.py`)

The package carries only `(preset, quality)`. The host compiles the full
`--neko-material-*` variable table (52 published variables per mode) in
process — a stdlib-only port of the editor plugin's materials engine — and
clamps every value (pixel lengths ≤ 80, radii ≤ 40 with the spotlight radius
exception ≤ 600, values ≤ 400 characters). A theme can therefore ask for
"liquid glass, ultra" but cannot smuggle a 9 999 px blur or a `url(...)` into
the renderer. Dark mode derives its background tint automatically; palette
colors do not feed the material layer.

### Endpoints (`app/main_server/appearance_runtime.py`)

| Route | Auth | Behaviour |
| --- | --- | --- |
| `GET /api/appearance/theme.json` | loopback | compiled snapshot, `X-Neko-Appearance-Version: 1`, `ETag` (content sha256), 304 on `If-None-Match`, 204 when nothing is active |
| `GET /api/appearance/themes` | loopback | `[{id, name, active}]` |
| `POST /api/appearance/themes/import` | loopback + CSRF | multipart field `package`; validates, stores, activates |
| `POST /api/appearance/themes/reset` | loopback + CSRF | clears the active pointer, returns `200 {"success": true}` |
| `GET /api/appearance/bg/{image_id}` | loopback | serves a stored asset with `Cache-Control: private, max-age=31536000, immutable` and `X-Content-Type-Options: nosniff` |

Mutations use the shared local-mutation gate (`Origin` allow-list +
`AUTOSTART_CSRF_TOKEN`); reads are loopback-only. `image_id` must be a 64-hex
sha256 present in the assets index, and the resolved path is re-confined to
the assets directory before serving.

### The renderer (gradient-aware since 1.3.2)

`static/js/host-appearance.js` polls `theme.json` (3 s while the page is being
used, 15 s after 90 s without input and whenever no theme is published, paused
while hidden), validates fields client-side, and
writes `--neko-appearance-*` / `--neko-material-*` variables plus the
`data-neko-appearance` / `data-neko-material` attributes **only when they
change**. A 204 leaves the built-in palette untouched. The material CSS
(`static/css/neko-appearance-material.css`) draws blur only on the outer
surfaces — a deliberate performance decision documented in the cost section.
Both resources are loaded unconditionally by the templates; a host without
themes pays one 204 per poll interval and nothing else.

Structured gradients are compiled in the same pass: `gradientValues()` turns
each slot's `{angle, stops}` into a `linear-gradient(...)` string, written as
`--neko-appearance-<slot>_gradient` and announced as its own
`data-neko-appearance` token. `static/css/dark-mode.css` paints the window
gradient into the surface stack (under the tint wash, above the photo), the
panel gradient on `.message-list`, and each bubble gradient under its flat
bubble colour so translucent stops keep showing the page behind them. A
malformed slot is dropped client-side exactly where the host would have
rejected it, so a package that passes import always paints.

Each poll carries the `ETag` of the snapshot it already rendered, so an
unchanged theme answers **304 with an empty body** instead of re-sending the
~6–13 KiB snapshot; a theme switch still lands within one poll cycle (measured
2.6–3.1 s end-to-end, same as before). Requests without a validator always get
a full 200, so older renderers coexist with the same endpoint.

The poller also backs off on its own: once the page has gone 90 s without
pointer, key, wheel or touch input it drops to one request every 15 s, and the
retention window that keeps a rendered snapshot alive stretches from 10 s to
20 s in the same step so a slow poll cannot expire the theme it is serving. Any
input restores the 3 s cadence with an immediate request, which is also the
case that matters in practice -- a theme change starts with somebody clicking
the panel. Measured on an untouched page: 31 requests in the first two minutes
and 4 a minute afterwards, against a flat 20 a minute before.

### The plugin bridge (`PRIVATE_THEME_INSTALL`)

The editor plugin stays an editor: its *Apply* button exports a package from
the current studio state and hands it to the host:

1. The plugin writes the package into its own data directory and sends an RPC
   (`PRIVATE_THEME_INSTALL`) carrying **the file path (and an optional
   sha256), never the bytes** — the control plane frames at ~4 MiB and the
   package may be larger.
2. The host handler confines the path to the plugin's data roots, optionally
   verifies the sha256, and POSTs the bytes as multipart to Main's import
   endpoint over the internal HTTP client (shared `NEKO_INSTANCE_ID` ⇒
   matching CSRF token).
3. Main's response maps to the RPC reply; validation failures surface as
   short `reason` codes the panel can show verbatim.

No approval digest, no lease, no heartbeat, no in-memory image store. The
plugin process can restart freely; the appearance survives because the state
lives in the host.

The panel also *saves* packages: its per-theme 主题包 button compiles the
same projection in the browser's download manager (blob + `<a download>`).
The panel iframe sandbox only permits downloads when the panel manifest
declares `file:download` (see `HostedSurfaceFrame.vue`), so the plugin's
`plugin.toml` declares `permissions = ["state:read", "action:call",
"file:download"]` — without it the save is silently blocked.

## Security model

- **Themes are data.** Nothing in a package is executed, injected, or
  interpreted as CSS. The only "programs" involved are the host's own
  validator and compiler.
- **No host internals in the format.** Ten semantic field names and two
  enums; a host refactor cannot break a theme, and a theme cannot reach for
  host machinery it shouldn't.
- **Archive hardening.** Flat names only; traversal, directories, duplicate
  and unreferenced entries are rejected; zip bombs are capped by the 4 MiB
  per-image / 32 MiB per-package / 8-entry limits before any decompression
  loop matters.
- **Local trust boundary.** Mutations require loopback + CSRF; reads and
  assets are loopback-only; assets are served with `nosniff` and an immutable
  cache keyed by content hash.
- **The bridge is unprivileged.** The plugin only asks the host to read a
  file from the plugin's own data directory; it cannot point the host at
  arbitrary paths (path confinement + optional digest check on the host side).

## What this deliberately does not carry

Deep material tuning (custom dye colours, per-surface overrides), the
`--nts-glass-*` / `--nts-panel-inner-glow` / `--nts-panel-glow-*` families
(the host's material layer owns its own highlights, so carrying them would mean
two competing light rigs), text gradients (`background-clip: text`), the
settings-page-only palette (`modal`, `popover`, `card`, `rec`, `chip`, `status`,
`tool`, `code`), variables with no host paint surface (`--nts-chat-opacity`,
`--nts-bubble-veil`, `--nts-chat-top-fade`, `--nts-image-bg`), scheduled theme
switching, and live re-publishing while a theme editor is open. These all live in the editor plugin's own preview; only the
final, reviewable package crosses the boundary. Background images are static
files in the package (one per mode) rather than a mutable image-store API.

## Verification

End-to-end run against the real stack (Main + agent + plugin server + Edge):

- **Apply flow.** Studio *Apply* on a material theme: import `200`,
  `theme.json` 200 with both palettes and the host-compiled 52+52 material
  variables; browser shows `data-neko-appearance` (8 features),
  `data-neko-material="liquid"` + `quality="ultra"`, 52 inline
  `--neko-material-*` variables, `.chat-window` computed
  `backdrop-filter: blur(56.92px) saturate(2) …`, radius 24 px.
- **Background chain.** `GET /bg/{id}` returns the image bytes;
  `sha256(bytes) == image_id`; `.message-list` background references the URL;
  the image decodes at its native size.
- **Flat theme + reset.** Amber theme applies with exact palette colors and
  zero material attributes; `reset` returns `200 {"success": true}`,
  `theme.json` goes 204, and native styles are fully restored.
- **Idempotency.** Importing the same package bytes twice yields the same
  `theme_id` and does not grow the theme list. (The editor's exporter pins
  zip entry timestamps to the ZIP epoch so packages are byte-stable.)
- **Negative cases.** 17 malformed packages (non-zip, 8 MiB "zip bomb",
  32 MiB+1 oversized, directory/traversal/duplicate/unreferenced entries,
  invalid JSON/schema, missing/oversized/unsupported image) plus 3 auth
  failures and 4 asset 404s (including traversal) all fail with the intended
  4xx codes; no files are written and the active theme is unchanged.
- **Performance.** Material theme live: 60 fps, p99 16.8 ms, 0 long tasks;
  polling cadence measured at 3 s while the page is in use, 15 s after 90 s
  without input (4 requests a minute instead of 20), paused while hidden.
- **Gradients (1.3.2).** Applying `琥珀黄昏` (amber-dusk): `theme.json` 200
  carries four gradient slots; the page shows
  `--neko-appearance-surface_gradient: linear-gradient(160deg, #fff8f0 0%,
  #fcebd8 55%, #f7ddc2 100%)` and `.chat-window` computed `background-image`
  holds the 160° ramp; `.message-list` paints the 165° panel ramp; a user
  bubble paints `linear-gradient(135deg, #e28d58, #be693d)`. Under a material
  theme the same data arrives as `--neko-material-underlay` (one extra layer
  above the dye; `.chat-window` stack 29 → 30). Perceptual distance between
  presets roughly doubled: whole-window ΔE76 `coral-reef` vs `cyber-neon`
  3.56 → 7.64 (pixels above the 2.3 JND 53% → 79%), vs `bamboo-mist`
  2.98 → 5.05 (48% → 71%). Frame scheduling is unchanged at 60 fps /
  p99 16.8 ms / 0 long tasks / 0 long-task ms, and CPU stayed at 3.15% in the
  same aggregate gauge used for the earlier numbers.
- **Chrome and typography (1.3.3/1.3.4).** `amber-dusk` carries all seven
  `chrome` sections. `data-neko-appearance` gained 20 tokens
  (`radius_window` … `font_size`); `.chat-window` computes radius 22 px and
  `box-shadow: rgba(107,62,32,0.16) 0 14px 34px 0, rgb(238,215,189) 0 0 0 1px
  inset`; `.message-list` radius 26 px with `scrollbar-color:
  rgba(201,106,50,0.45) rgba(255,251,245,0.298)`; composer fill
  `rgba(255,251,245,0.62)` with border `rgba(201,106,50,0.34)`; send key
  `rgb(201,106,50)` on `rgb(16,20,24)`; tool button `rgba(255,251,245,0.55)`;
  topbar `rgba(255,251,245,0.92)`. Bubbles paint an inset rim at radius 18 px and
  take the authored text colors (`#101418` user / `#3b2a1b` assistant). The
  window stays exactly 430×860 before and after the outline applies. Under a
  material theme the glass layer keeps the window fill, elevation and inner rim
  (radius 24 px from the preset) while `chrome` still supplies radius, scrollbar
  and type. Whole-library projection check: 204/204 palettes carry radii/shadow/
  borders/surfaces/scrollbar, 200/204 carry the font block, worst-case
  `theme.json` 2265 B. Frames unchanged: 60 fps / p99 16.8 ms / 0 long tasks;
  CPU 3.42–3.57% in the same aggregate gauge.
- **Regression.** Studio panel renders with 0 console errors; chat
  send/reply works with appearance attributes intact; no
  `PRIVATE_APPEARANCE_PUBLISH` remains in code, logs, or the installed
  plugin tree.

## Cost

Measured on a 20-thread host, GPU 3D counter of the GPU process only (the
aggregate counter is noise), page visible, 20 × 1 s samples:

| State | CPU (all threads) | GPU 3D (median) |
| --- | --- | --- |
| flat palette theme | 2.65 – 2.76 % | 4 – 12 % |
| liquid/ultra material theme | 3.44 – 4.51 % | 33.9 – 34.5 % |

The material layer draws `backdrop-filter` only on the outer surfaces
(window, message list, composer shell, input shell, modals); per-message
bubbles and buttons no longer stack their own captures. Dropping the last
three inner surfaces was measured at ΔE76 ≈ 1.1 for ~0.4 pp GPU — not worth
it. `blur(0)` still creates a compositing layer; removing the variable
entirely is the only way to zero that cost.

## Rollout notes

- This **replaces** the private appearance publish channel: the
  `PRIVATE_APPEARANCE_PUBLISH` handler, the approval-digest gate
  (`config/appearance.py`) and the `private_appearance` template conditionals
  are deleted. `NEKO_THEME_STUDIO_APPROVED_PACKAGE_SHA256` /
  `NEKO_THEME_STUDIO_APPROVED_MARKET_ID` are obsolete and ignored.
- The snapshot served by `theme.json` keeps the same client contract
  (`X-Neko-Appearance-Version: 1`, same field names), so the renderer and
  CSS needed only minimal changes (background image URL prefix).
- Marketplace integration (Phase C) can reuse the import endpoint: a bridge
  route downloads a `.neko-theme` and POSTs it exactly like the plugin
  bridge does; no new host surface is required.
