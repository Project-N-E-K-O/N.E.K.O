# Watch together

## Role-local playback context

With `NEKO_ROLE_RUNTIME=1` the role composition root installs viewing after
the expression registry. With the switch off the built-in scene still writes
its usual history and skips the role lookup.

Explicit questions can use the two facts below in ordinary text turns and
in separate transcripts that supply a reader for the current text request
(`on_role_advice`). The role prepares facts for a transcript on the next
event-loop turn. An early read returns no fact. The request proceeds without
waiting or starting another inference. Native voice observations without a reader
cannot look up either fact or trigger a playback action.

- The built-in player reports progress every five seconds. “我们看到哪了？” and “Where are we?”
  can use the last position and event successfully recorded for this role's
  current watch. The sample expires 7.5 seconds after observation, even if
  the write took time. Selecting a video alone supplies no position. Changing
  videos, exiting or reaching the end clears the previous sample. The reader
  rechecks the sample, its age and the active player instance when used.
  If a scene becomes inactive without sending an exit event, the previous
  position is unavailable immediately. A late history write cannot replace
  the new scene's selection. These facts contain no plot or captions.
  An unbound player waits for the existing character lookup before starting
  playback so its heartbeat stays with the selected role.
- A local adapter with *already displayed* subtitles starts a timeline with
  `owner.component("viewing").captions()`. Send the returned playback handle
  to the component's `media.progress`, `cue`, `end` and `prepare` methods in
  player order. Pause and seek replace the handle. Draw a prepared short
  reaction only when `offer(handle, evidence, line)` returns a callback.
  Recheck `media.ready` before drawing and call that callback only when
  presentation actually starts. Discard late or replaced candidates.
- Only the immediately following turn may recall a confirmed reaction,
  and only for an explicit question such as “你刚才为什么这么说？”. The
  15-second limit starts at the offer. A delayed confirmation does not
  extend it. A pause, seek or change of video invalidates the playback
  handle. The reader returns only the role's own remark. Captions, plot
  details and pending remarks stay out of the dialogue.

This local interface does not collect captions, generate reactions or change
the player UI. Webpage playback still needs a source of already displayed cues,
a running playback clock and confirmation when a reaction actually appears.
The tests in `tests/unit/test_role_viewing.py` supply these events locally.
They verify which facts a request can read. They do not demonstrate live
webpage playback or an answer from a model.

The built-in reports contain a timestamp and an optional reaction ID. They
cannot supply the visible text or the moving clock that caption reactions
need. The full analysis transcript can include unplayed lines and never feeds
this input. A stalled clock expires after one second. A caption correction,
a new line, a pause or a seek invalidates an outstanding reaction. A rate
change rechecks the time available for the actual clip.

## Built-in player

The built-in `/watch_together` scene uses the mini-game SDK exclusively. In
compact chat mode, users can add the "Watch together" button to the hanging
toolbar from its arrange panel to open the scene (optionally passing a Bilibili
link, a discovery topic, or letting the companion pick); the slash command and
proactive mini-game invitation policy can also open it. In manual mode, only
pressing Play starts audible playback. Enabling Automatic watching may start
audible playback once a selected or discovered video is ready, subject to
browser autoplay restrictions. Manual links handed off from the toolbar use a
short-lived, single-use, session-bound same-origin launch token and still go
through the same over-five-minute confirmation guard before analysis starts.

## Storage and migration

Data lives under `ConfigManager.app_docs_dir / watch_together`, outside the
source tree. Import with:

```powershell
uv run python scripts/migrate_watch_together.py ARCHIVE LIVE_CACHE --audio-assets AUDIO_DIRECTORY
```

Both sources are scanned. The archive's `backup-manifest.json` is checked when
present. Every file is copied to an immutable SHA256-addressed object through a
temporary file, verified, then atomically installed. Job manifests commit only
after the source file set and hashes are rechecked. Re-running safely reuses
verified objects and repairs corrupt copies. A failed/interrupted import can be
retried; source files are never changed. Import runs must use stable sources or
retry when an active preparation changes them.

The original job ID remains the primary identity. Different contents produce
different immutable versions, including multiple jobs for the same video.
The original timeline JSON and audio remain byte-for-byte unchanged. The host
maps legacy `/media/{job}/...` references only when serving a timeline. All
resource paths resolve through the manifest, and the media route supports HTTP
Range requests. Incomplete jobs stay visible but cannot be played. Imported
audio assets also retain their original names and hashes in a local manifest.
Listing a library page still probes every referenced video and reaction file, but
first checks the page's uncached objects in batches of up to 128 per spawn worker;
objects whose batch failed, or whose own probe raised, are then probed one per
worker as before. Rows are checked and validated a chunk at a time (up to 1024
distinct uncached objects), so a page never outgrows the probe cache before its
rows are validated. Library rows carry the validated cover, duration, BV ID and the
number of reactions (never their text); viewing rows carry the video title.

### Automatic cleanup

The main server cleans this directory ten minutes after startup and then once
a day, on its own thread (`main_logic/watch_together/maintenance.py`):

- A preparation's staging folder is deleted as soon as the library holds its
  files. The daily run deletes leftover staging folders (including
  `audio-repairs` runs) once the library holds them, importing any the library
  lacks first; a folder without a timeline (an interrupted preparation) goes
  after a day. Running and just-finished preparations are left alone.
- Analysis frames are deleted after preparation and never kept in the library.
- A video neither played nor prepared for seven days is evicted. While the
  files eviction could free (video, reaction audio, partial downloads) still take
  more than 1 GB (kept files and audio assets do not count), the least recently
  used go next;
  anything used in the last hour, or opened by the scene in the last six hours
  (recorded in the library, so a restart keeps it), stays. Eviction deletes the video and reaction audio (unless a kept version
  shares them) and removes the row from the library list. Its timeline,
  evidence, planning and cover (wherever in the folder) stay, so viewing history keeps its title;
  viewing records and the shared-experience card are untouched. Watching it
  again means preparing it again; importing the same version again (re-running
  the migration) brings it back as just used.
- Objects no manifest names, and interrupted temporary copies, are deleted once
  a day old. `verify()` treats deleted frames and evicted media as expected.
- Imports and the cleanup exclude each other through `library.lock`, across
  processes too (the migration script). A run that waits a minute for an import
  (staging checks included) is skipped until the next day; shutting down ends
  the wait within a second. A staging folder is deleted only after the
  library's objects match its files by content; damaged ones are restored first.

Analysis history and actual viewing history are separate tables. Legacy
watching timestamps, progress and completion remain unknown. New viewing
sessions record actual media events, progress and playback starts. The local
completion field means the player reached its end, not proof that every second
was watched (seeking remains possible).

A video that was actually played is also kept as a shared experience in the
character's long-term memory: one card per video (`watch:<job>`), holding the
title, how far it was played and whether it reached its end, the same things
this viewing history holds and nothing from inside the video. The card is
written when playback ends, pauses or the scene is left, and when another
video is started; a video that was only opened or selected writes nothing.
The character may recall it later, unasked or through `recall_memory`. This
does not depend on the game-memory switches, which only govern the built-in
mini games. The scene still does not request the memory capability and reads
no memory itself. Viewing records cannot be deleted, and neither can the card
made from them: there is no delete for either in this release. See
[Shared experiences](./design/shared-experience-memory).

## Usage counters

Watching is counted only when the media host reports actual playback (`play`),
never on opening the scene, preparing or selecting a video. The scene never
reports `gameStarted`, so the route's first playback adds the shared
`mini_game_played` counter (`game_type=watch-together`) once per route
activation; automatic mode keeps one route across videos. Each viewing session
counts its first playback as `watch_together_video_played` and, only after that, its first end as
`watch_together_video_completed`, both with `automatic` (whether automatic
watching started it). Resuming, seeking or replaying within one viewing session
is not counted again. Each preparation counts `watch_together_prepared` with
`source` (`manual`/`discovery`) and its terminal `outcome`; a live request that
returns spoken lines counts `watch_together_live_spoken` with `action`. These are
counters, so they are uploaded; dimensions never carry character names, titles or
video IDs, and counter failures never affect playback.

## Playback and preparation

Video preparation uses the pinned PyAV package and its bundled FFmpeg libraries.
No `ffmpeg`/`ffprobe` executables, PATH entries, or `NEKO_FFMPEG_PATH` /
`NEKO_FFPROBE_PATH` overrides are needed. The same backend probes history media,
merges Bilibili tracks, converts unsupported browser codecs to H.264/AAC,
extracts frames, and decodes Ogg speech to mono PCM16 WAV at 48 kHz.
Media jobs run in bounded spawn workers. Cancellation and timeout terminate and
reap the worker before the caller returns; decoding never blocks the event loop.

Desktop build workflows include PyAV and run `scripts/check_frozen_media.py`
against the frozen backend before packaging. Its offline smoke clears PATH and
exercises actual decoding, encoding, remuxing, seeking, and worker startup.
Run the source smoke with `uv run python -m main_logic.watch_together.media_smoke`.

The downloaded duration is checked again before frame extraction and analysis.
If it no longer satisfies automatic selection, preparation stops safely. Manual
videos found to exceed five minutes after download pause before analysis and
ask for confirmation using the actual duration. Accepting resumes that same
job; cancelling stops it. Unanswered requests expire after five minutes.

The trusted media host preloads reaction files, owns the only reaction audio
output, and uses `video.currentTime` for scheduling. Pause/buffering stops audio,
resume uses the current offset, seek discards stale reactions and rearms future
reactions, and playback rate follows video. Generation changes invalidate
pending mounts. A Web Lock prevents concurrent timeline output from two scene
windows. The watch-together route suppresses ordinary host speech for the whole
viewing session; plugin responses are spoken by the scene itself in reaction gaps
(see "Automatic watching and speech ownership"). External text and active voice
input do not interrupt the reaction timeline. Exit releases media, renderers and
the SDK route.

Live2D and VRM have symmetric trusted avatar providers mounted through
`game.avatar`. Mouth opening uses the actual reaction waveform. Available happy
expressions are best-effort; missing model expressions do not block playback.
Both idle: Live2D through pixi-live2d-display's idle motions, VRM through the
desktop default idle clip (`wait03.vrma.gz`, its mouth track removed so speech
owns the mouth), falling back to a relaxed pose with breathing and blinking. The
VRM camera frames the posed upper body and refits on every container resize.
The scene avatar is distinct from the desktop renderer. Historical audio keeps
its original voice and is labelled accordingly; it is never mirrored through
desktop speech a second time.

New preparations reuse the Bilibili parser, five-second base frames, one-second
samples from three seconds before through one second after danmaku hotspots,
and 30-second visual analysis windows. Full preparation and official character
TTS preloading finish before playback. Provider-reported usage includes invalid
format attempts. Cached/reasoning tokens are subsets, and TTS is separate.
Missing usage is displayed as unrecorded. New audio comes from the character's
provider-neutral official PCM cache, with voice-change detection.

New preparations snapshot the character session language, prefer matching
subtitles, and generate reactions and laughter in that language. Progress and
warning keys are localized across all eight locales; legacy text/audio remains
unchanged. Discovery has a 180-second backend deadline and a 190-second host
timeout; metadata preparation uses a 75-second host timeout. Each preparation
imports only its own job without writing a migration report. Its staging
folder is deleted once imported; one whose import failed stays for recovery
until the daily cleanup imports it. SQLite connections close after each transaction.

### Local preparation and accounting

With the role runtime enabled, while the current 30-second window is being
analyzed the engine may read and encode the next window's existing frames.
Only one local read runs ahead. Model calls retain the same order, frame
boundaries and prompt-cache policy. Cancellation and failure drain the
reader before staging cleanup. This optimization saves preparation time when
local work overlaps analysis. It does not change the next-video queue or
guarantee uninterrupted playback.

The existing token tracker tags timeline analysis as `watch_timeline` and
live commentary as `watch_live`. The per-job usage breakdown stays separate
from that ledger. `usage.prepared_audio` reports distinct files, their bytes
and scheduled cues. A shared laugh file can serve several cues. These counts
cannot establish whether a cue played, synthesis cost or missing token usage.
For an already running role, each live attempt takes a shared background
slot only while generating. The scene controls the pace. There is no hourly
deliberation debit. The requested gap guides the length of the spoken line.
The scene can generate ahead and choose a suitable gap after synthesis.
A busy slot skips generation without queuing. Interjections lapse on new
input or when every cue expires or is withdrawn. The intermission summary
can still run in those cases. Skipped requests settle their callbacks as
undelivered. A late reply still contributes its reported usage to process counters,
even when the line is discarded. Missing receipts stay unknown. Calls without
a role keep the original path and are never assigned to a name by guesswork.

Timeline windows keep their ordered job accounting. Dropping a busy window
would abort preparation of an entire video. Move these calls into shared
admission only when a bounded, cancellable resume can retain the exact window
without repeating a model call. Audio artifacts remain separate until an
actual per-synthesis receipt is available. Disabling the role runtime restores
serial frame preparation and the original usage fields and tags.

Job history uses the same receipt selection rule with either setting. It takes
the first complete provider receipt, or the first nonempty partial receipt if
none is complete. It never combines fields from different receipts. New jobs
may therefore show different totals or fewer missing receipts than older
versions. Switching the runtime off leaves this rule in place. Restoring the
previous rule for future jobs requires reverting the engine change. Neither
operation recalculates saved jobs.

## Validation and remaining boundaries

Playback starts one SDK-only next-video preparation in the background by default.
The opt-out checkbox clears its queue; already running server work can finish and
remains in history. The current video/audio is never replaced by a preparation
completion. A separate status and Watch next button expose the prepared result;
in manual mode the user chooses when to switch. Discovery excludes videos already selected in
this page and enforces the same strict duration/danmaku policy. Only one next
preparation is allowed, and manual prepare/search is disabled while it runs.

Automatic discovery is exposed through SDK `media.request('discover', {topic})`.
The scene can choose a relevant popular video itself: a supplied topic takes
priority, otherwise it uses the selected video's title, or the popular feed.
Topic search sorts by views; the search is bounded to three pages and does not
relax its thresholds on empty results. Metadata is checked again before starting
preparation and inside the engine: duration must be strictly less than 180 seconds
and danmaku count times 60 divided by duration must be strictly greater than 100.
Automatic discovery excludes multipart videos to avoid dividing a whole video's
danmaku count by a single part's duration. Manual mode keeps playback under the
user's Play control; the opt-in automatic mode continues through the queue.

Manual URLs above 300 seconds return `confirmation_required` before any job,
download, model request or TTS starts. The scene displays the title, duration and
cost/time warning; cancelling starts nothing. Confirmation submits the exact
inspected duration, and changed durations require confirmation again. Exactly
five minutes does not trigger the warning. The existing 20-minute limit remains.

Run `tests/unit/test_watch_together_*.py`, the mini-game manifest tests, and
`node tests/frontend/test_watch_together_media_runtime.mjs`. Existing SDK,
same-origin host and lifecycle regression scripts cover shared behavior. Build
the React chat package to update both floating and full-window entries.

This version uses the internal player. It does not read a Bilibili website tab,
provide a browser extension, perform ASR, or incrementally analyze while playing.
Without subtitles, it explicitly falls back to images, metadata and danmaku.
The parser currently bounds videos to 20 minutes and downloads to 1 GiB.
The official TTS preload interface does not expose the old provider-specific
laughter instruction; newly synthesized laughter therefore uses normal current
character TTS. All previously auditioned laughter files remain intact. Arbitrary
motion selection and PNGTuber/MMD avatar mounting are not part of this SDK API.
Electron host-shell window registration must be checked in its separate source
repository; both `/` and `/chat` share the new React entry and use same-origin
absolute URLs.

## Automatic watching and speech ownership

The stage toolbar has an opt-in Automatic watching checkbox. Its first real user
interaction unlocks the same video/reaction elements reused across videos. It can
start from the selected video or discover the first one. End-of-video advances to
the single prepared next item; missing results and failures retry with exponential
backoff capped at 60 seconds. Failed candidates are excluded from subsequent
searches in this page. Browser autoplay denial stops automatic mode and requires
a new user gesture. Stop watching cancels automatic transitions, pauses media and
releases the game route, including when startup is still pending. It is shown
whenever something can be stopped: automatic mode, a manual search or
preparation, or a selected video. A preparation job that already started
cannot be cancelled; stopping says it keeps preparing in the background and
will appear in the library, and that notice clears when the job ends.

The same game route stays active during preparation and automatic transitions,
so ordinary proactive speech stays behind the SessionManager takeover gate.
External text and STT do not invoke generic game speech or interrupt the
reaction timeline.

Plugin respond cues (push_message `ai_behavior="respond"` and plugin entry
results, from every plugin) are not queued behind that gate while this scene is
open; topic hooks, computer-use/browser results and system cues still are. The
route holds plugin cues
in a bounded inbox: at most 12, same `coalesce_key` keeps the newest, the lowest
priority/newest cue is shed first, and a cue is dropped after its `expires_in_s`
or five minutes. While the video plays, the scene polls every 2.5 seconds; when
no reaction is playing and the next reaction (or the video end) is at least five
seconds away, the backend turns up to three held cues into one line with the
chat model (or a deprecated, separately configured vision model while one exists) and the character's official TTS. The line is played only if it
still fits the gap, through the reaction output (soundtrack ducking and mouth
movement). A reaction coming due, pause, seek or buffering cuts it off. A
generated line that never started (the gap closed, playback paused or ended)
waits up to 60 seconds, at most three, for the next gap or the intermission.

In automatic mode each finished video gets an intermission before the next one
plays: one summary sentence from the title, description and reactions, plus up
to three replies to the cues still held. Failures skip the intermission; the
next video is never blocked. When the scene route ends, cues received in the
last 90 seconds go back to ordinary proactive delivery and older ones are
dropped, matching that queue's own expiry. Generated lines are not written to chat history or
memory, and synthesized audio lives only in a bounded in-memory store for ten
minutes. NEKO Live needs no plugin change for this; streaming software must
already capture the companion player and its audio.

Automatic mode allows background playback and uses timeupdate as a media-clock
fallback when animation frames stop. Browser throttling, device sleep and audio
autoplay restrictions still apply; live platform output needs an actual broadcast
acceptance test. Ordinary mode still pauses when its document becomes hidden.

Drag the character container to move either Live2D or VRM. Drag its bottom-right
handle to resize, or focus that handle and use arrow keys. Bounds are clamped on
window resize/fullscreen changes; the SDK ResizeObserver resizes either renderer.
The container stays within the picture; its reaction bubble opens toward the
roomier side, next to the companion's head, clear of bottom-burned subtitles.

## Page layout

`host.mjs` passes presentation hooks to `run(game, character, ui)`; the scene keeps
all playback state and works without them (the regression suite runs it bare).
The stage (title, status, picture, dock) leads; the finder and the cover-card
library sit in a sticky side column, or below the stage under 900px. An empty
stage offers the same three entries (let the companion pick, paste a link, the
library); preparations show a card with the stage name and a progress bar; a
manual video that ends offers watch next, watch again or pick another. Reaction
lines, viewing history and model usage are collapsed below, and the poster shows
only how many reactions are prepared. Selecting or playing never maximizes the
stage; maximize and fullscreen are the viewer's choice, and while playing in
either the title row and dock fade after 2.5 seconds without input. The
long-video confirmation is an in-page dialog that cancels itself after 290
seconds; a selection made while it is open releases the job instead of resuming
it. The chat invitation card for this scene uses its own title, hint, video icon
and accept/decline labels; the later option and every other game are unchanged.
