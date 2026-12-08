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

Server-sent events (`event: groove`) with the beat of the music app that is currently playing on this machine; the pet page uses it to sway a Live2D model to the music. Only this app's own pages on the local machine may connect (other origins get 403).

**Query:** `include_self` — `true` while the built-in player is audible, so the desktop shell's own audio session also counts as music. Each connection gets the source picked for its own setting: a page without it never follows the shell.

**Event data:** `{ "mode": "music" | "idle" | "error", "app": "Spotify", "self": false, "energy": 0.8, "onset": 0.2, "punch": 0.4, "bpm": 128.0, "confidence": 0.95, "phase": 0.31 }` — `phase` is the position inside the current beat (0 = on the beat). `self` is `true` when the source is the desktop shell's own audio session, which carries the built-in player and also the character's voice. `error` means the audio meters failed; the server rebuilds them every few seconds while pages stay connected. On platforms other than Windows a single `{ "mode": "unsupported" }` is sent.

::: info
Only processes on the built-in list of desktop music players count (NetEase Cloud Music, QQ Music, KuGou, Kuwo, Spotify, Apple Music, foobar2000, …); browsers, video players and games never do. Nothing is recorded: the server reads the per-app peak meter that Windows exposes for each audio session, and only while at least one page is connected.
:::
