# Read-Only Saved Chat History Browser

The redesigned Memory Browser (`/memory_browser`) exposes a read-only **Chat History** tab (`#memory-tab-history` / `#memory-panel-history`, deep-linkable via `/memory_browser?tab=history`) alongside **Our Imprint**, **How They See You**, and **Recent Chats**.

Users select a character from the Memory Browser sidebar or the History tab's own character selector (backed by `/api/chat-history/characters`, so configured or imported characters that have `time_indexed.db` without `recent.json` are still browsable read-only), then browse archived messages by calendar date, run literal case-insensitive text search, filter by speaker (`all` / `user` / `assistant`), toggle sort order (`desc` / `asc`) and timestamp visibility, and inspect nearby same-session context around any hit without losing their browsing position.

## Data Source and API

- `GET /api/chat-history/characters`: lists character names known to `characters.json`, recent memory files, or non-symlink `memory/<character>/time_indexed.db` directories in the runtime memory root.
- `GET /api/chat-history/messages`: accepts `character`, `day` (`YYYY-MM-DD`), `q` (max 200 chars), `role` (`all` / `user` / `assistant`), `cursor` (`0..(2^63 - 1)`, last scanned archive row ID), `limit` (`1..100`, default `30`), `order` (`asc` / `desc`), or `anchor` (`1..(2^63 - 1)`, message ID for same-session context). When `q` is non-empty, returned messages include Unicode code-point `matches` spans derived from the same `casefold()` comparison used for filtering so frontend `<mark>` highlighting stays consistent with backend search.
- Responses carry `Cache-Control: no-store` and require local or authorized instance browser access via `main_routers.local_access.validate_local_browser_request`.

Data is read strictly read-only (`?mode=ro`) from each character's existing `memory/<character>/time_indexed.db` (`time_indexed_original` table). The service never creates, migrates, or modifies any database, nor does it alter retention, trigger cloud sync, or record/replay audio.

## Safety and Performance Bounds

- **Path safety**: rejects empty names, `.` / `..`, path separators, NUL bytes, and symlinked character directories or database files.
- **Bounded scans**: each request scans at most 5,000 rows (with extracted visible text capped at 262,144 characters after JSON decoding so long or multimodal envelopes never get corrupted mid-JSON) under a 2-second SQLite progress-handler deadline (1.5-second busy timeout on read-only connections). Interruptions after progress return a partial page with `nextCursor` so pagination resumes without gaps; interruptions before progress raise `503 history_unavailable`. An existing database without a `time_indexed_original` table reports `available: false` (or `404` on `anchor`) cleanly.
- **Bounded context**: `anchor` queries stay inside `anchor ± 2000` primary-key IDs and walk outward from the anchor, collecting up to 10 visible messages before and 10 after within the same sitting (adjacent visible messages separated by at most `HABITUAL_PHRASE_SESSION_GAP_SECONDS` = 30 minutes, falling back to `session_id` only when timestamps are missing). Grouping by time gap rather than exact `session_id` matches how runtime memory persistence assigns a new UUID batch ID per turn.
- **Visibility filtering**: excludes scoped/group entries, `avatar-drop`, `theater_numeric_v2`, and `system` origin records; assistant turns pass through `memory.timeindex._assistant_text_from_stored_message` so hidden proactive notes never render or match search queries.
- **Frontend rendering**: builds all DOM nodes via `textContent` and `<mark>` elements (zero `innerHTML`), stores only `order` and `times` display preferences in `localStorage` (never queries or transcript content), cancels stale requests via `AbortController`, automatically continues empty 5,000-row scan batches while active, and restores scroll position and keyboard focus when returning from context view.
