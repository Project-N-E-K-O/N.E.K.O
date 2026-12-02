# Theme packages

Theme Studio can export a ZIP file for the host's **Theme packages** settings. The user selects the file, reviews its metadata and light and dark colors, installs the package, and chooses whether to apply it. Only one package is active at a time. The **Default theme** option restores the host's own values.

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

Use UTF-8 JSON with unique keys. The package ID is 1–64 characters using lowercase ASCII letters, digits, periods, underscores, and hyphens. It must start with a letter or digit. Both palettes may be empty and inherit the host's defaults independently. The host ignores unknown palette keys and rejects malformed values for supported keys. If the manifest declares a newer format, the user needs a host version that supports it.

### Supported tokens

| Group | Version 1 tokens |
| --- | --- |
| Colors | `--nts-accent`, `--nts-chat-bg`, `--nts-glass-tint`, `--nts-topbar-bg`, `--nts-topbar-text`, `--nts-chrome-surface`, `--nts-chrome-ink`, `--nts-ai-bubble-bg`, `--nts-ai-bubble-text`, `--nts-user-bubble-bg`, `--nts-user-bubble-text`, `--nts-tool-bubble-bg`, `--nts-tool-bubble-text` |
| Bubble gradients | `--nts-ai-bubble-gradient`, `--nts-user-bubble-gradient` |
| Chat effects | `--nts-chat-opacity` (0–1), `--nts-chat-blur` (`none` or `blur(0px)` to `blur(24px)`), `--nts-bubble-radius` (0–32px) |
| Background | `--nts-chat-bg-image`, `--nts-chat-bg-position`, `--nts-chat-bg-repeat`, `--nts-chat-bg-fit` |

Colors accept hex, `transparent`, and comma separated `rgb()`, `rgba()`, `hsl()`, or `hsla()`. Linear gradients can have an angle in degrees and two to eight color stops with optional percentages. Background image values use `none` or a reference to a packaged image. Fit accepts `cover` and `contain`. Position accepts `center`, `top`, `bottom`, `left`, and `right`. Repeat accepts `no-repeat`, `repeat`, `repeat-x`, and `repeat-y`.

When a palette includes both `--nts-chat-bg` and `--nts-ai-bubble-text`, the compact chat preview uses that text color. Choose a foreground that is legible against both the chat surface and the assistant bubble.

When set, `--nts-chat-opacity` controls the active palette's chat fills, including native fills used by the top bar and the compact capsule. Without the token, native fills use the user's chat opacity setting.

The ZIP may be at most 8 MiB, contain at most 300 entries, and contain at most 24 MiB of uncompressed data. Each image may be at most 4 MiB and 16 million pixels. Supported images are PNG, JPEG, WebP, and GIF. Filenames use ASCII letters, digits, periods, underscores, and hyphens. JavaScript, stylesheets, external image URLs, and links inside ZIP files are rejected.

The host records the SHA-256 of the exact ZIP bytes. Exporters can download the ZIP from a [hosted static panel](./hosted-ui.md). Applying a package is a user action in host settings.
