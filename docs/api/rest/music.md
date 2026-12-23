# Music API

**Prefix:** `/api/music`

Music search, playback, and lyric/media proxy endpoints. Routes are declared with full inline paths (the router itself has no prefix), all sharing the `/api/music` namespace.

The source defines exactly four `GET` routes: `/proxy`, `/domains`, `/search`, and `/play/netease/{song_id}`. This is a first-party playback service, not an unrestricted fetch proxy: `/proxy` accepts only HTTP(S) targets on the runtime music-source whitelist, revalidates every redirect, rejects non-audio content, and enforces the documented 50 MB limit. Do not expose the unauthenticated main-server port to untrusted clients.

## Proxy

### `GET /api/music/proxy`

Generic media proxy that works around CORS and Referer restrictions when fetching audio from music sources. Only hosts on the music-source domain whitelist are allowed; redirects are followed but each hop is re-validated against the whitelist.

**Query:** `url` — Remote media URL to proxy (must be http/https).

- The cache/stream decision is made from the upstream `Content-Length` header (probed without downloading the body).
- Sources reporting a `Content-Length` under 10MB are buffered and cached (TTL ~6 hours); the response carries `X-Cache: HIT` / `MISS`.
- Sources of 10MB and above — **or that omit/hide `Content-Length`** — are streamed (`X-Cache: STREAM`), so playback can begin while downloading.
- A 50MB hard size limit is enforced.

::: info
On failure the endpoint returns a JSON envelope `{ "success": false, "error": "..." }` with an appropriate status code (e.g. 400 invalid URL, 403 disallowed domain, 413 too large, 504 timeout).
:::

## Domains

### `GET /api/music/domains`

Return the domain list of all music sources so the frontend can register them in its dynamic whitelist (used to authorize proxy requests).

**Response:**

```json
{
  "success": true,
  "domains": ["..."]
}
```

## Search

### `GET /api/music/search`

Smart music dispatch route that searches across the configured music sources.

**Query:**

- `query` — Search keyword (max length 200).
- `limit` — Maximum number of results (1–50, default 10). At least 5 candidates are always returned so the frontend can do intelligent matching.

**Response:** On success, an envelope `{ "success": true, "data": [...] }` containing the matched tracks. On an empty keyword or an error, `{ "success": false, "data": [], "error": "...", "message": "..." }`.

## Playback

### `GET /api/music/play/netease/{song_id}`

NetEase Cloud Music smart-redirect route. Uses the backend `MUSIC_U` cookie to resolve the real high-quality / authenticated direct link, then issues a redirect (HTTP 307) to it for playback.

**Path parameter:** `song_id` — The NetEase song id (decimal digits only).

::: info
If `pyncm_async` is unavailable, no cookie is present, or resolution fails, the endpoint falls back to redirecting to the public `music.163.com` outer URL for the song. A non-numeric `song_id` returns `{ "success": false, "error": "invalid song_id" }` with status 400.
:::

## Music sway

### `GET /api/music/groove/stream`

Server-sent events (`event: groove`) with the beat of the music app that is currently playing on this machine; the pet page uses it to sway Live2D, VRM, MMD and PNGTuber models to the music. Only this app's own pages on the local machine may connect (other origins get 403).

**Query:** `include_self` — `true` while the built-in player is audible, so the desktop shell's own audio session also counts as music. Each connection gets the source picked for its own setting: a page without it never follows the shell.

**Event data:** `{ "mode": "music" | "game" | "idle" | "error", "app": "Spotify", "self": false, "energy": 0.8, "onset": 0.2, "punch": 0.4, "bpm": 128.0, "confidence": 0.95, "phase": 0.31 }` — `phase` is the position inside the current beat (0 = on the beat). `self` is `true` when the source is the desktop shell's own audio session, which carries the built-in player and also the character's voice. `error` means the audio meters failed; the server rebuilds them every few seconds while pages stay connected. On platforms other than Windows a single `{ "mode": "unsupported" }` is sent.

::: info
Windows exposes per-process peak levels while a page is connected. No audio is recorded. Dedicated players take precedence over browsers and video players. Chrome, Edge, Firefox, VLC and similar apps need a sustained beat. Audible supported games take precedence in `game` mode. Only irregular transients trigger motion there. Levels can suggest a climax or an impact, but cannot identify tabs or in-game events.
:::

The optional `reaction` has an `id`, a `kind` (`notes`, `climax` or `impact`) and a `level` from 1 to 3. Deduplicate by `id` across consecutive updates.

### `POST /api/music/groove/voice`

Local pages send a CSRF token and the current `character`, UI `language` and `group`. On background activity, `prepare` synthesizes missing phrases with the character's TTS and may consume voice quota. Each locale has 18 phrases. The app retains up to 108 clips under `cache/ambient_voice` in its data directory, keyed by voice, language and phrase.

Playback also requires `scene`. The `music` scene has 10 phrases across `notes`, `rise` and `climax`. The `game` scene has 8 generic interjections across `surprise` and `impact` that make no assumptions about game outcomes. A mismatched scene and group returns 422. Playback only returns cached WAV or Ogg audio. Visual reactions remain available when muted or waiting for audio.

### `POST /api/music/groove/context`

Local pages send a CSRF token, `character`, `language` and an `event` of `listening`, `stopped` or `played`. Listening transitions replace the previous listening state. Once audio starts playing, the page sends the voice response's `X-Ambient-Receipt` header as a single-use `receipt`. The server supplies the scene and selected line to the character through the passive `read` channel without prompting a reply.

While listening, the page refreshes the state every 8 seconds. The optional `includeSelf` selects the same stream as the player. The server may add an approximate tempo and feel inferred from volume peaks, accents and beat stability. It includes track information only after two consistent readings from the built-in player or a single recognizable player window. Browser captions also need a music site and playback marker. Ambiguous captions are omitted. No window titles or process IDs are sent over SSE.
