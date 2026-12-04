# Theme packages

A theme package is a ZIP archive that customizes the N.E.K.O. chat interface.

[日本語](/ja/plugins/theme-packages) · [Русский](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/README_ru.md#пакеты-тем)

## Open and apply a theme package

1. In the local N.E.K.O. window, open the pet's **Settings** menu and select **Theme packages**. The menu opens a separate theme package window.
2. Under **Import a theme package**, select **Choose file**. Review the package information and any light and dark color previews, then select **Install**.
3. Under **Installed themes**, select the installed theme and click **Apply**. Installing a package adds it to the list. Applying it changes the chat interface.

Only one theme package can be active at a time. To restore the built-in appearance, select **Default theme** and click **Apply**.

## Supported import formats

The file picker accepts `.zip` and `.neko-theme` ZIP archives up to **8 MiB**. N.E.K.O. identifies the format from the files inside the archive.

| Format | Required contents |
| --- | --- |
| [N.E.K.O. v2 resource pack](#version-2-resource-packs) | A root `manifest.json` with `"format_version": 2`. Add component files under `assets/neko/ui/` for the overrides you want. Omit `theme.json`. |
| [N.E.K.O. v1 ZIP](#version-1-zip) | A root `manifest.json` with `"format_version": 1` and a root `theme.json` with `vars` and `dark_vars` objects. |
| [Workshop `.neko-theme` export](#importing-workshop-exports) | A root `theme.json` with `"schema_version": 1`, a name, and `light` and `dark` palette objects. Place referenced images at the ZIP root. This format has no `manifest.json`. |

Convert older Workshop share ZIPs that contain `schema`, `vars` and `dark_vars` without a manifest before importing them. Changing the file extension leaves the archive in its original format.

## Importing Workshop exports

N.E.K.O. validates the archive and referenced images, then uses the same installation and application steps as for its own ZIP packs. The import maps palette colors, opacity, blur, background images, all four gradient slots, chat and control radii, shadow, composer, send and top bar colors, bubble outlines and text, and typography. The preview reports settings it will skip, including Workshop material profiles, independent bubble opacity, and unsupported chrome properties.

## Version 2 resource packs

Use the manifest shown below with `"format_version": 2`. Put each override in a JSON file under `assets/neko/ui/`. The file name identifies a stable UI resource. Include only the resources and fields you want to change. A missing light or dark field uses the host's default for that mode.

For example, `assets/neko/ui/composer.json` can customize only the light input area.

```json
{
  "light": {
    "background": "#edf5ff",
    "text": "#152d44",
    "border": "#7aa4ca",
    "placeholder": "#556b80"
  }
}
```

| File under `assets/neko/ui/` | Fields in each mode |
| --- | --- |
| `chat.json` | `background`, `panel_background`, `gradient`, `panel_gradient`, `shell_radius`, `panel_radius`, `corner_style`, `top_fade`, `opacity`, `blur`, `tint`, `shadow`, `image`, `image_fit`, `image_position`, `image_repeat`, `image_brightness`, `glow_color`, `glow_strength`, `glow_size` |
| `composer.json` | `background`, `text`, `border`, `placeholder`, `radius` |
| `send.json` | `background`, `text` |
| `topbar.json` | `background`, `text` |
| `chrome.json` | `accent`, `surface`, `text` |
| `bubbles.json` | `radius`, `veil` |
| `assistant-bubble.json`, `user-bubble.json` | `background`, `text`, `gradient`, `border`, `border_width` |
| `tool-bubble.json` | `background`, `text` |
| `typography.json` | `family`, `size`, `line_height` |
| `tool-button.json` | `background`, `text`, `hover` |
| `code.json`, `status.json`, `chip.json` | `background`, `text` |
| `attachment.json` | `background`, `radius` |
| `panel.json` | `background`, `text`, `muted_text`, `separator`, `border`, `border_width` |
| `popover.json`, `recommendation.json` | `background`, `text`, `border`, `radius` |
| `dialog.json` | `background`, `text`, `overlay`, `radius` |
| `message.json` | `link`, `highlight`, `text_gradient`, `accent_background` |
| `scrollbar.json` | `thumb`, `track` |
| `glass.json` | `panel_tint`, `highlight`, `rim`, `bubble_tint`, `corner_glow`, `edge_gradient`, `sheen`, `inner_glow`, `lens`, `thickness`, `dispersion`, `filter`, `panel_blur`, `bubble_filter`, `glow_pulse`, `glow_period`, `sweep`, `noise`, `specular`, `ambient`, `caustic` |

Each property takes a JSON string. Colors, sizes, effects and other values use the same validation as the equivalent v1 values below. The `image` field takes a plain path such as `images/chat.webp` or the value `none`. The ZIP may also include `images/` and `README.txt`. Version 2 omits `theme.json`. The preview reports ignored settings when it encounters an unknown resource or field. Invalid values for known fields fail validation.

A complete worked example lives in the repository: [`assets/themes/liquid-glass-lens/`](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/assets/themes/liquid-glass-lens) packages every resource with a deterministic build script and a browser material preview. See [Liquid Glass · Lens theme](/design/liquid-glass-lens-theme) for the design notes. On machines with WebGL2, selected package fields also drive the Lens-inspired real-refraction renderer in the full chat window — but only while a glass theme package like this one is active **and** its **Enable additional glass and animation effects** toggle is on: the theme stylesheet emits `--nts-glass-lens` (the theme's glass opt-in) alongside the backend-generated `--nts-theme-effects` marker (the toggle state), and the renderer mounts only while both resolve to "glass theme present + effects on", so the stock look never changes on its own and turning the toggle off returns the window to the stock rendering path. The settings page also offers a **Liquid glass (WebGL refraction)** switch. Its state is persisted by the backend theme-package store and synchronized through `GET/PUT /api/theme-packages/webgl` plus the `webgl` event on `/api/theme-packages/changes` SSE; `neko.liquidGlass.webgl` in localStorage and the `neko:liquid-glass` BroadcastChannel remain local preference/immediate-notification channels. This lets the GPU tier be turned off per device without changing the theme. The CSS layers described here remain the automatic fallback either way, and the jelly press physics still work without WebGL2.

The WebGL tier consumes `glass.lens` as Lens refraction, `glass.dispersion`, `glass.panel_tint` with bubble/chat tint fallbacks, `glass.highlight`, `chat.glow_color` (with `glass.rim` as the emission fallback), and the chat background/gradient/image fields including image fit, position, repeat, and brightness. Lens material fog is the fixed faithful default `.24`; a custom renderer host may provide `--nts-glass-fog` explicitly, but v2 packages do not emit it. `glass.thickness` and CSS `glass.filter` / `chat.blur` remain CSS-fallback parameters and do not replace Lens refraction or fog in the WebGL shader. CSS-only effects such as filter color adjustments, independent panel/bubble blur, sweep, caustic, noise, ambient/specular intensities, and glow pulse are not mapped one-for-one. Missing material fields use the scene's documented fallbacks, and transparent material colors mean no override.

The user can apply a theme with **Enable additional glass and animation effects** checked. A different package starts with the box unchecked. This enables the glass filters, panel glow animation, and lighting effects for that selection. The full-size panel glow uses `chat.glow_color` and a positive `glass.glow_pulse` from 0 to 1. `glass.glow_period` accepts 2–60 seconds in `s` or `ms`. Sweep and caustics share one animated layer per chat surface. Continuous animation and pointer tracking honor the system's reduced-motion preference. The host suspends glass filters while the full chat message list scrolls.

`glass.filter` and `glass.bubble_filter` accept `none` or one each of `blur()` (0–24px), `saturate()`, `brightness()`, and `contrast()` (0–400%), with functions separated by spaces. `glass.panel_blur` accepts `none` or `blur()` (0–24px). Lighting intensities accept values from 0 to 1.

The static glass intensities accept values from 0 to 1. `chat.corner_style` accepts `round` and `continuous` in renderers that support CSS `corner-shape`. `chat.top_fade` controls the compact history fade from 0 (off) to 1 (native strength). `chat.image_brightness` ranges from 0 (darkest) to 1 (original) when a background image is present. Setting `bubbles.veil` to `"0"` clears the fill and blur of user and assistant bubbles. `"1"` retains their configured or native paint.

## Version 1 ZIP

Place the following files at the ZIP root.

| Path | Contents |
| --- | --- |
| `manifest.json` | Package identity and metadata |
| `theme.json` | The share format's `vars` (light) and `dark_vars` (dark) objects |
| `images/<filename>` | Optional packaged background images |
| `README.txt` | Optional plain text |

```json
{
  "format_version": 1,
  "id": "sample-theme",
  "name": "Sample theme",
  "author": "Example artist",
  "version": "1.0.0",
  "description": "A light and dark palette."
}
```

```json
{
  "vars": {
    "--nts-accent": "#386fe9",
    "--nts-chat-bg": "#f5f7ff",
    "--nts-chat-bg-image": "url(\"images/chat.webp\")"
  },
  "dark_vars": {
    "--nts-accent": "#8db6ff",
    "--nts-chat-bg": "#171d29"
  }
}
```

Use UTF-8 JSON with unique keys. The package ID is 1–64 characters using lowercase ASCII letters, digits, periods, underscores, and hyphens. It must start with a letter or digit. Both palettes may be empty and inherit the host's defaults independently. The preview warns when either palette includes unknown keys or the package contains a workshop material configuration that the host will skip. The host rejects malformed values for supported keys. If the manifest declares a newer format, the user needs a host version that supports it.

### Supported tokens

| Group | Version 1 tokens |
| --- | --- |
| Colors | `--nts-accent`, `--nts-chat-bg`, `--nts-chat-panel-bg`, `--nts-glass-tint`, `--nts-topbar-bg`, `--nts-topbar-text`, `--nts-chrome-surface`, `--nts-chrome-ink`, `--nts-ai-bubble-bg`, `--nts-ai-bubble-text`, `--nts-user-bubble-bg`, `--nts-user-bubble-text`, `--nts-tool-bubble-bg`, `--nts-tool-bubble-text`, `--nts-input-bg`, `--nts-input-text`, `--nts-input-border`, `--nts-input-placeholder` |
| Gradients | `--nts-chat-gradient`, `--nts-chat-panel-gradient`, `--nts-ai-bubble-gradient`, `--nts-user-bubble-gradient` |
| Chat effects | `--nts-chat-opacity` (0–1), `--nts-chat-blur` (`none` or `blur(0px)` to `blur(24px)`), `--nts-bubble-radius` (0–40px) |
| Chat controls | `--nts-send-bg`, `--nts-send-text` (send icon color), `--nts-shell-radius`, `--nts-chat-panel-radius`, `--nts-radius` (composer radius), each radius 0–40px |
| Bubble outlines | `--nts-ai-bubble-border`, `--nts-user-bubble-border` (colors), `--nts-ai-bubble-border-width`, `--nts-user-bubble-border-width` (0–4px, defaults to 1px with a border color) |
| Chat typography | `--nts-font-family` (local font names and generic fallbacks), `--nts-font-size` (8–32px or 0.5–2rem/em), `--nts-line-height` (0.8–3) |
| Chat surface shadow | `--nts-shadow` (`none` or up to four shadow layers with 2–4 lengths in px, rem or em, an optional color and optional `inset`) |
| Static chat edge glow | `--nts-panel-glow-color` enables the glow. `--nts-panel-glow-strength` (0–1) and `--nts-panel-glow-size` (0–64px) are optional. |
| Background | `--nts-chat-bg-image`, `--nts-chat-bg-position`, `--nts-chat-bg-repeat`, `--nts-chat-bg-fit` |
| Tools and content | `--nts-button-bg`, `--nts-button-text`, `--nts-button-hover-bg`, `--nts-code-bg`, `--nts-code-text`, `--nts-image-bg`, `--nts-status-bg`, `--nts-status-text`, `--nts-card-radius` |
| Panel and overlays | `--nts-panel-bg`, `--nts-panel-text`, `--nts-panel-text-sub`, `--nts-panel-border`, `--nts-panel-border-color`, `--nts-panel-border-width` (0–4px), `--nts-popover-bg`, `--nts-popover-text`, `--nts-popover-border`, `--nts-popover-radius`, `--nts-modal-bg`, `--nts-modal-text`, `--nts-overlay-bg`, `--nts-modal-radius` |
| Message details | `--nts-rec-bg`, `--nts-rec-text`, `--nts-rec-border`, `--nts-rec-radius`, `--nts-chip-bg`, `--nts-chip-text`, `--nts-link`, `--nts-highlight`, `--nts-accent-bg`, `--nts-text-gradient`, `--nts-scrollbar-thumb`, `--nts-scrollbar-track` |
| Glass | `--nts-panel-glass-tint`, `--nts-glass-highlight`, `--nts-glass-rim`, `--nts-bubble-glass-tint`, `--nts-panel-corner-glow`, `--nts-panel-edge-gradient`, `--nts-panel-sheen`, `--nts-panel-inner-glow`, `--nts-glass-lens`, `--nts-glass-thickness`, `--nts-glass-dispersion` |
| Additional glass and animation effects | `--nts-glass-filter`, `--nts-panel-glass-blur`, `--nts-bubble-glass-filter`, `--nts-panel-glow-pulse`, `--nts-panel-glow-speed`, `--nts-glass-sheen`, `--nts-glass-noise`, `--nts-glass-specular`, `--nts-ambient-glow`, `--nts-glass-caustic` |

Colors accept hex, `transparent`, and comma separated `rgb()`, `rgba()`, `hsl()`, or `hsla()`. Linear gradients can have an angle in degrees and two to eight color stops with optional percentages. Background image values use `none` or a reference to a packaged image. Fit accepts `cover` and `contain`. Position accepts `center`, `top`, `bottom`, `left`, and `right`. Repeat accepts `no-repeat`, `repeat`, `repeat-x`, and `repeat-y`.

`--nts-panel-gradient` is an alias for `--nts-chat-panel-gradient`. If both appear in the same palette, the canonical field takes precedence. Panel and bubble outlines use inset shadows and leave the layout dimensions unchanged.

When a palette includes both `--nts-chat-bg` and `--nts-ai-bubble-text`, the compact chat preview uses that text color. Choose a foreground that is legible against both the chat surface and the assistant bubble.

When set, `--nts-chat-opacity` controls the active palette's chat fills, including native fills used by the top bar and the compact capsule. Without the token, native fills use the user's chat opacity setting.

The ZIP may be at most 8 MiB, contain at most 300 entries, and contain at most 24 MiB of uncompressed data. Each image may be at most 4 MiB and 16 million pixels. Supported images are PNG, JPEG, WebP, and GIF. Filenames use ASCII letters, digits, periods, underscores, and hyphens. JavaScript, stylesheets, external image URLs, and links inside ZIP files are rejected.

Each animated GIF, APNG, or WebP background is limited to 120 frames and 64 million canvas pixels in total. The total is the canvas width × canvas height × frame count, including every frame.

The host records the SHA-256 of the exact ZIP bytes. Exporters can download the ZIP from a [hosted static panel](/plugins/hosted-ui). The user applies the package from the **Theme packages** window.
