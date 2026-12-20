# Theme packages

A theme package is a ZIP archive that changes the look of the N.E.K.O chat interface. It contains only data: JSON files and images, no code. This page shows how to install one and how to make one.

[日本語](/ja/plugins/theme-packages) · [Русский](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/README_ru.md#пакеты-тем)

## Install and apply a theme package

1. Open the character's **Settings**, then **Appearance**, and click **Theme packages**. A separate window opens.
2. Under **Import a theme package**, click **Choose file**. Check the information and the color previews, then click **Install**.
3. Under **Installed themes**, choose the theme and click **Apply**. Installing alone changes nothing.

Only one theme package is active at a time. To go back to the built-in look, choose **Default theme** and click **Apply**.

**Enable additional glass and animation effects** switches on blur, moving light and a pulsing glow, if the theme uses them. It is off for every newly chosen theme.

## Smallest package

A ZIP with these two files is a complete theme. `manifest.json`:

```json
{
  "format_version": 2,
  "id": "sample-theme",
  "name": "Sample theme",
  "author": "Example artist",
  "version": "1.0.0",
  "description": "A light blue input box."
}
```

`assets/neko/ui/composer.json`:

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

It changes only the input box in light mode. Everything you leave out keeps the built-in look.

## Formats

N.E.K.O finds the format from the files in the archive, not from its name. The file name must end in `.zip` or `.neko-theme`.

| Format | Files |
| --- | --- |
| [Version 2](#version-2-resource-packs), use this for new themes | `manifest.json` with `"format_version": 2`, and files in `assets/neko/ui/`. No `theme.json`. |
| [Version 1](#version-1-zip) | `manifest.json` with `"format_version": 1`, and `theme.json`. No `assets/neko/ui/`. |
| [Workshop export](#importing-workshop-exports) | `theme.json` with `"schema_version": 1`, and images. No `manifest.json`. |

Older Workshop ZIPs have a `theme.json` with `schema`, `vars` and `dark_vars` and no manifest. Convert these to one of the formats above. Renaming the file does not help.

## Files and limits

Versions 1 and 2 may contain only these files:

| Path | Content |
| --- | --- |
| `manifest.json` | Name and version of the package, required |
| `theme.json` | Version 1 only, required there |
| `assets/neko/ui/<name>.json` | Version 2 only |
| `images/<file>` | PNG, JPEG, WebP or GIF |
| `README.txt` | Plain text, not shown |

::: warning One extra file makes the import fail
Any other file gives "This theme package is invalid.", for example `README.md`, `LICENSE`, a preview image outside `images/`, `.DS_Store` or the `__MACOSX` folder. On a Mac, zip on the command line with `zip -r theme.zip manifest.json assets images -x '*.DS_Store'`. Put the files at the top level of the ZIP, not in a folder.
:::

| Limit | Value |
| --- | --- |
| ZIP file | 8 MiB |
| All files unpacked | 24 MiB, 300 entries |
| One image | 4 MiB, 16 million pixels |
| One animated GIF, APNG or WebP | 120 frames, and 64 million pixels in total (width × height × frames) |
| One JSON file, or `README.txt` | 128 KiB. A Workshop `theme.json`: 8 KiB. |
| One value | 256 characters. Long gradients, shadows and font lists can reach it. |
| Image file name | Starts with a letter or digit, then letters, digits, `.`, `_`, `-`. At most 120 characters before the extension. |

Two file names that differ only in upper and lower case are refused. So are links, encrypted files, a ZIP packed with another method than the usual Deflate, and a key that appears twice in a JSON file.

### manifest.json

All fields are required. Write `""` if you have no author or description.

| Field | Rule |
| --- | --- |
| `format_version` | `1` or `2`. A higher number gives "This package was made for a newer version of N.E.K.O." |
| `id` | 1 to 64 characters: `a-z`, `0-9`, `.`, `_`, `-`. Starts with a letter or digit. |
| `name` | 1 to 120 characters |
| `version` | 1 to 64 characters |
| `author` | Up to 120 characters |
| `description` | Up to 1024 characters |

### Unknown and wrong values

An unknown field, an unknown token or an unknown `.json` file in `assets/neko/ui/` is skipped. The preview then says that some settings will be skipped, but not which. So check your spelling. File names there may only have lowercase letters, digits and `-`. Any other name makes the import fail, and so does a wrong value for a known field.

## Version 2 resource packs

Each file in `assets/neko/ui/` styles one part of the chat. It can have a `light` and a `dark` object. Each field takes a string, also for numbers: `"0.8"`, not `0.8`.

| File | Fields |
| --- | --- |
| `chat.json` | `background`, `panel_background`, `gradient`, `panel_gradient`, `shell_radius`, `panel_radius`, `corner_style`, `top_fade`, `opacity`, `blur`, `tint`, `shadow`, `image`, `image_fit`, `image_position`, `image_repeat`, `image_brightness`, `glow_color`, `glow_strength`, `glow_size` |
| `composer.json` | `background`, `text`, `border`, `placeholder`, `radius` |
| `send.json` | `background`, `text` (the color of the icon) |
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

`image` takes a path such as `images/chat.webp`, or `none`.

## Values

These rules hold for versions 1 and 2. The names are those of version 2.

| Kind | Accepted |
| --- | --- |
| Colors | Hex (`#rgb`, `#rgba`, `#rrggbb`, `#rrggbbaa`), `transparent`, and `rgb()`, `rgba()`, `hsl()`, `hsla()` with commas |
| Gradients: `gradient`, `panel_gradient`, `text_gradient` | `none`, or `linear-gradient()` with an optional angle from 0 to 360 in `deg` and two to eight colors, each with an optional percentage |
| Radius: `radius`, `shell_radius`, `panel_radius` | `0px` to `40px` |
| `border_width` | `0px` to `4px`. Bubbles use `1px` if you set only a border color. |
| `opacity`, `top_fade`, `image_brightness`, `glow_strength` | `0` to `1` |
| `blur`, `panel_blur` | `none`, or `blur(0px)` to `blur(24px)` |
| `shadow` | `none`, or up to four shadows. Each has two to four lengths in `px`, `rem` or `em` (at most 96px or 6rem), an optional color, and optional `inset`. |
| `family` | Names of installed fonts and generic names, separated by commas |
| `size` | `8px` to `32px`, or `0.5` to `2` with `rem` or `em` |
| `line_height` | `0.8` to `3` |
| `image_fit` | `cover`, `contain` |
| `image_position` | `center`, `top`, `bottom`, `left`, `right` |
| `image_repeat` | `no-repeat`, `repeat`, `repeat-x`, `repeat-y` |
| `corner_style` | `round`, or `continuous` where the browser supports it |
| `veil` | `0` removes the fill and blur of both kinds of chat bubble, `1` keeps them |
| `glow_size` | `0px` to `64px` |
| Other fields of `glass.json` | Colors for `panel_tint`, `highlight`, `rim` and `bubble_tint`. See the next table for the effects. `0` to `1` for the rest. |

What some of them do:

- `opacity` replaces the user's own chat opacity while the theme is active.
- `top_fade` is the fade at the top of the compact chat: `0` is off, `1` is the built-in strength.
- `glow_color` switches on a still glow at the edge of the chat. `glow_strength` and `glow_size` are optional.
- If a palette sets both the chat background and the text of the assistant bubble, the compact chat uses that text color too. Choose one that is readable on both.

These effects show only if the user enables additional effects:

| Field of `glass.json` | Accepted |
| --- | --- |
| `filter`, `bubble_filter` | `none`, or one each of `blur()` up to 24px and `saturate()`, `brightness()`, `contrast()` up to 400%, separated by spaces |
| `panel_blur` | `none`, or `blur()` up to 24px |
| `glow_pulse` | `0` to `1`. Needs `glow_color` in `chat.json`. Only in the full chat, not in the compact one. |
| `glow_period` | `2s` to `60s`, or the same in `ms` |
| `sweep`, `caustic`, `noise`, `specular`, `ambient` | `0` to `1` |

Moving effects stop if the user's system asks for less motion.

## Version 1 ZIP

`theme.json` has two objects, `vars` for light mode and `dark_vars` for dark mode. Both must be there, and both may be empty:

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

This example needs the file `images/chat.webp` in the ZIP. If an image is missing, the import fails.

### Supported tokens

The [values](#values) are the same as in version 2. Only images differ: write `url("images/<file>")`.

| Group | Tokens |
| --- | --- |
| Colors | `--nts-accent`, `--nts-chat-bg`, `--nts-chat-panel-bg`, `--nts-glass-tint`, `--nts-topbar-bg`, `--nts-topbar-text`, `--nts-chrome-surface`, `--nts-chrome-ink`, `--nts-ai-bubble-bg`, `--nts-ai-bubble-text`, `--nts-user-bubble-bg`, `--nts-user-bubble-text`, `--nts-tool-bubble-bg`, `--nts-tool-bubble-text`, `--nts-input-bg`, `--nts-input-text`, `--nts-input-border`, `--nts-input-placeholder`, `--nts-send-bg`, `--nts-send-text` |
| Gradients | `--nts-chat-gradient`, `--nts-chat-panel-gradient`, `--nts-ai-bubble-gradient`, `--nts-user-bubble-gradient` |
| Chat | `--nts-chat-opacity`, `--nts-chat-blur`, `--nts-chat-top-fade`, `--nts-corner-style`, `--nts-shadow` |
| Background image | `--nts-chat-bg-image`, `--nts-chat-bg-position`, `--nts-chat-bg-repeat`, `--nts-chat-bg-fit`, `--nts-chat-bg-image-brightness` |
| Radius | `--nts-shell-radius`, `--nts-chat-panel-radius`, `--nts-bubble-radius`, `--nts-radius` (input box) |
| Bubbles | `--nts-bubble-veil`, `--nts-ai-bubble-border`, `--nts-ai-bubble-border-width`, `--nts-user-bubble-border`, `--nts-user-bubble-border-width` |
| Font | `--nts-font-family`, `--nts-font-size`, `--nts-line-height` |
| Still glow | `--nts-panel-glow-color`, `--nts-panel-glow-strength`, `--nts-panel-glow-size` |
| Tools and content | `--nts-button-bg`, `--nts-button-text`, `--nts-button-hover-bg`, `--nts-code-bg`, `--nts-code-text`, `--nts-image-bg`, `--nts-status-bg`, `--nts-status-text`, `--nts-card-radius` |
| Panel and overlays | `--nts-panel-bg`, `--nts-panel-text`, `--nts-panel-text-sub`, `--nts-panel-border`, `--nts-panel-border-color`, `--nts-panel-border-width`, `--nts-popover-bg`, `--nts-popover-text`, `--nts-popover-border`, `--nts-popover-radius`, `--nts-modal-bg`, `--nts-modal-text`, `--nts-overlay-bg`, `--nts-modal-radius` |
| Message details | `--nts-rec-bg`, `--nts-rec-text`, `--nts-rec-border`, `--nts-rec-radius`, `--nts-chip-bg`, `--nts-chip-text`, `--nts-link`, `--nts-highlight`, `--nts-accent-bg`, `--nts-text-gradient`, `--nts-scrollbar-thumb`, `--nts-scrollbar-track` |
| Glass | `--nts-panel-glass-tint`, `--nts-glass-highlight`, `--nts-glass-rim`, `--nts-bubble-glass-tint`, `--nts-panel-corner-glow`, `--nts-panel-edge-gradient`, `--nts-panel-sheen`, `--nts-panel-inner-glow`, `--nts-glass-lens`, `--nts-glass-thickness`, `--nts-glass-dispersion` |
| Additional effects | `--nts-glass-filter`, `--nts-panel-glass-blur`, `--nts-bubble-glass-filter`, `--nts-panel-glow-pulse`, `--nts-panel-glow-speed`, `--nts-glass-sheen`, `--nts-glass-noise`, `--nts-glass-specular`, `--nts-ambient-glow`, `--nts-glass-caustic` |

`--nts-panel-gradient` is another name for `--nts-chat-panel-gradient`. If both appear, the longer name wins.

## Importing Workshop exports

The Workshop is N.E.K.O's theme editor, not the Steam Workshop. A `.neko-theme` file from it has `theme.json` and its images at the top level of the ZIP. `theme.json` needs `"schema_version": 1`, a `name`, and the objects `light` and `dark`. Every image in the ZIP must be used as a background, otherwise the import fails.

N.E.K.O takes over the colors, opacity, blur, background images, gradients, radii, shadow, input box, send button, top bar, bubble outlines and text, and fonts. It skips Workshop materials and separate bubble opacity. The preview says if something is skipped.

## Offer a theme from a plugin

A plugin cannot install or apply a theme. Its [own HTML page](./static-ui#register-a-static-page) can offer the ZIP as a download, if the panel has the permission `file:download`. The user then installs the file as described above.
