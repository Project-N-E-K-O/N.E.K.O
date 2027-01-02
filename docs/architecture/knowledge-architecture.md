# Public Knowledge

> **Status: current contract.** Describes the knowledge subsystem on `main`; the module ownership table was checked against the code on 2026-12-03.

Public knowledge includes the bundled multilingual N.E.K.O. project guide and user-imported packs such as meme explanations, setting notes, encyclopedia-style entries, dialogue or writing examples. It is not memory. Nothing in it is about the user or a character, and nothing the user says is ever written into it.

## Principle: data isolation, process co-location

The knowledge subsystem runs **inside the Memory Server process** but shares none of memory's data:

| | Memory | Public knowledge |
|---|---|---|
| Root | `<app docs>/memory/` | `<app docs>/knowledge/` |
| Database | per-character stores | `knowledge/knowledge.db` |
| HTTP surface | `/query_memory/*`, `/internal/memory/*`, … | `/internal/knowledge/*` (own router module) |
| Background work | memory loops | knowledge import jobs and indexer (own tasks) |
| Shared | — | the process-wide `EmbeddingService`, used only once memory's warmup worker has made it ready |

The `knowledge` package never imports `memory`; the Memory Server injects an embedder adapter. Exceptions raised by knowledge code are turned into `{ok: false, reason}` replies and never reach memory handlers. The routes sit on the Memory Server app, so they inherit its `HostOriginGuardMiddleware`, `InboundBodySizeLimitMiddleware` and storage startup gate (limited mode answers 409, exactly as for memory). Loopback traffic needs no token on the Memory Server and its guard checks only the Host of HTTP requests, so the knowledge router itself refuses every request that carries an `Origin` or `Referer` header before reading any body (the server serves no pages, so not even a loopback origin, such as a page of another local app, is a legitimate caller), its JSON routes accept only `application/json` and pack import only `application/json` or `multipart/form-data`: without this, any web page could import, remove or switch off knowledge with a CORS-simple POST to the fixed port. Main and the plugin server send no browser origin.

Earlier drafts kept knowledge in the Main Server. That meant a second copy of the embedding model, heavy indexing competing with streaming and TTS for the GIL, and extra startup/shutdown steps in Main. Main now reaches knowledge only over HTTP, and `scripts/check_module_layering.py` pins that boundary (`FORBIDDEN_EDGES`: `main_logic`, `main_routers`, `services`, `app/main_server` and `plugin` must not import `knowledge`; `knowledge` must not import `memory`).

```text
plugin-manager page ──► plugin server /market/knowledge/*   (bridge token, loopback)
                     ──► Main /api/public-knowledge/*        (CSRF + Origin, size cap, streamed)
Market page ──► plugin server /market/knowledge/subscribe … (paired bridge token, via Main's /market proxy)
   plugin server subscription routes ──► Main /api/public-knowledge/subscriptions/{apply,remove} (streamed)
Main session ──► query_public_knowledge tool (HTTP, timeout, failure = no result)
                     │
                     ▼
Memory Server /internal/knowledge/*
   ├─ knowledge/registry.json + knowledge/packs/   (user data)
   ├─ knowledge/knowledge.db                       (derived index)
   ├─ import job runner, indexer                   (own background tasks)
   └─ shared EmbeddingService                      (never reads or writes memory data)
```

## Module ownership

The source package is `services/knowledge/` (`services.knowledge`). Its parent
`services/__init__.py` remains free of eager domain imports: using the core does
not initialize memory or a server. The Memory Server owns its HTTP adapter and
injects the shared encoder. Main and other services continue to reach it over
HTTP. The layering gate retains an independent logical `knowledge` node,
including absolute, relative and literal dynamic imports, so the nested path
does not grant Main-side access or allow knowledge to import memory.

This is a source relocation only. Runtime data stays at
`ConfigManager.knowledge_dir`, and the HTTP paths and product ZIP schema stay
the same. Nuitka's Unix, Windows and
Linux-only steps explicitly include `services.knowledge`. Local packaging
scripts kept outside the repository must update the old package flag too.

`KnowledgeService` is the runtime and transaction coordinator, not a second
store. Its public API remains the entry point used by the Memory Server router.
The workflows below are composed once per service and keep an explicit reference
to that owner; they do not clone its registry, model, locks, queues or snapshots.

| Module | Responsibility | Ownership boundary |
| --- | --- | --- |
| `services/knowledge/service.py` — `KnowledgeService` | Construction, start/stop, startup recovery and reconciliation, job persistence, the shared lock helper and registry record updates; composes the three mixins below | Owns the shared write lock, registry and vector publication, model state, worker pools, query embedding admission, query leases and background task lifetimes |
| `services/knowledge/_service_packs.py` — `_KnowledgePacksMixin` | Pack policy switches, pack/subscription/source removal, source preview/commit/restore, export and import entry methods | Methods of `KnowledgeService`; state stays on the service instance |
| `services/knowledge/_service_jobs.py` — `_KnowledgeJobsMixin` | Import/export admission, staging, the job loop and job lifecycle (cancel, discard, retry), commit/rollback checks, subscription state | Methods of `KnowledgeService`; state stays on the service instance |
| `services/knowledge/_service_vectors.py` — `_KnowledgeVectorsMixin` | Vector snapshot publication and refresh, replanning, query/turn-context entry points, query leases, entry/pack listings and status | Methods of `KnowledgeService`; state stays on the service instance |
| `services/knowledge/querying.py` — `QueryEngine` | Tool lookup/sample and passive turn context, candidate filtering, fusion and rendering | Uses the service's query lease and current snapshots; thresholds and query budgets live here |
| `services/knowledge/indexing.py` — `VectorIndexer` | Background batches and duty pauses, retained archive seeds and vector refresh orchestration | Scheduling constants live here; the service publishes matrix/key pairs, registers the single refresh task, validates model compatibility and coordinates transactional replanning/capacity |
| `services/knowledge/exports.py` — `ExportManager` | Export format and frozen job identity, snapshot validation, publication, download and explicit export deletion | Submits jobs to runtime-owned admission/queueing; publication keeps the original cancellation gate, persistence and reference accounting |
| `services/knowledge/jobs.py` | Shared job record, states and detached-task result consumption | No scheduler or persistent state; `ImportJob` remains importable from the service |
| `services/knowledge/pack_files.py` | Bounded canonical-pack reads, file identity and verified history copies | Callers retain path selection, locking and retention decisions |
| `services/knowledge/importing/commit_policy.py` | Pure construction of the next pack registry record, including disclosure defaults and retained user choices | Receives the checked pack/job, previous record and time; performs no IO, admission or publication |

Since PR #4218 the `KnowledgeService` methods are spread over `service.py` and
the three `_service_*.py` mixin modules; this was a file split with no behavior
change, and the mixins are not separate objects. Import, source removal and startup recovery deliberately remain together where
they coordinate one registry/SQLite transaction. Splitting these writes into
independent managers would obscure arrival ordering, shared capacity and rollback.
The query thread lease and detached writer tracking also stay with the runtime
so moving a workflow cannot let shutdown abandon its real worker thread.

Within `_commit_job`, source consent and capacity rechecks have named service
methods, called synchronously inside the original locked worker. Capacity checks
keep their refusal order and consult the service's live limits; disk accounting
is not evaluated before simpler limits pass. The record policy receives
`utc_now()` from the service at its original position. Canonical file/history
writes, SQLite replacement, registry persistence, the cancellation gate and
rollback remain visible together in the commit orchestrator.

Queries capture the matrix and its generation as one non-yielding pair through
the runtime, then apply the existing resource compatibility check. They request
embedding work only after candidate eligibility; the runtime owns the bounded
task set and result/discard callbacks, including embeddings that outlive a query
budget. Indexing asks the runtime to publish a matrix and start a refresh, so it
cannot independently replace snapshot identity or bypass shutdown's task handle.
Ordinary detached export/cleanup owners share `_own_background_task`; cancelled
writes and import-admission callbacks retain their special lock/arrival ordering.

`KnowledgeManager.vue` keeps overview/job request epochs, cross-tab mutation
refreshes, job acknowledgement and the single polling lifecycle. Independent
request state lives in two composables:

- `useKnowledgeCatalog.ts`: filter/page refs, entry reads and details, pending
  writes, selected-entry reconciliation and the two latest-request gates. The
  page supplies error presentation and shared refresh callbacks.
- `useKnowledgeDiagnostics.ts`: query/batch snapshot, loading and its gate.
  The page invalidates a read when leaving the tab and disposes it on unmount.

Both construct local refs only; they start no timers, requests or lifecycle
hooks on construction. The page calls their `dispose` methods in its existing
unmount sequence, after retiring the overview and jobs. Catalog writes still
invalidate stale reads before reloading the current page and refreshing shared
overview state. The polling decision stays at the page level.

Its presentation components in
`frontend/plugin-manager/src/components/knowledge/` own only their region:

- `KnowledgeOverview.vue`: service status, global switch intent and progress.
- `KnowledgeCatalog.vue`: filters, entry rows and pagination intent.
- `KnowledgeEntryDrawer.vue`: selected entry details and term groups.
- `KnowledgePacks.vue`: pack policy controls, import input and task actions.
- `KnowledgeDiagnostics.vue`: local miss filtering, query outcomes and batches.

They receive the page's current snapshots through props and emit user actions;
they do not start extra polling or independently fetch mutable pack state.
Existing `KnowledgePackDrawer.vue` and `KnowledgeSourceImport.vue` retain source
history and preview flows. Region styles live with their components; shared
`knowledgeTables.css` is imported as scoped styles by the three table regions.
The catalog and writes share `knowledgeEntryKey` in `utils/knowledgeDisplay.ts`.

Regression modules under `tests/unit/test_knowledge_*.py` are named for protected
behavior (for example source ordering/admission, index refusal snapshots and
export vector provenance), rather than review rounds. The broad subsystem and
unified-core suites are split into focused behavior modules for query budgets,
matching, snapshot isolation, import capacity/rollback, removal ordering,
cancellation/shutdown, startup recovery, source lifecycle and export contracts.
Shared helpers are separate from pytest's collected modules:

- `tests/knowledge_fixtures.py`: fresh sample packs, fake encoders, explicit
  index timing fixtures, service startup and observable task completion helpers.
- `tests/knowledge_archive_fixtures.py`: independently written wire archives,
  certified synthetic resource specifications and vector installation helpers.
- `tests/knowledge_helpers.py`: real indexer suspension and lock-queue observation.

These helper modules do not import collected test modules or own global fixtures.
Each consumer explicitly imports its fixture and owns isolated files and service
teardown. Specialized samples stay with their behavior suite. Fault injection
follows the module that performs the work; public HTTP and service contracts stay
unchanged.

## Storage

- `registry.json` — installed packs, per-pack policy (automatic context, local vectors, material-type override), disabled entries, and the global switch. User data.
- `packs/<pack_id>.<sha>.json` — the normalized raw pack. User data.
- `knowledge.db` — entries, FTS index, chunks and vectors. Derived: when it is missing, damaged or written by an unknown schema, the Memory Server rebuilds it from the registry and the raw packs on startup.

Storage migration moves the whole `knowledge/` directory, database included. Migration runs in the launcher before any server starts (or after every server has exited), so there is no live writer, the same condition under which memory's SQLite files are moved. The rebuild path covers a database that does not survive anyway.

## Packs

A schema-v1 pack is UTF-8 JSON with exactly `schema_version`, `pack_id`, `material_type` (`knowledge` or `corpus`), `source` (`name`, `homepage`, `license`) and `entries`. Each entry has at most `title`, `terms` (`alias`, `recognition`), `tags`, `summary` and `content`. System-derived data (chunks, hashes, vectors, model ids) is rejected.

Pack authors can use optional retrieval tags. These two entries in a library
pack describe the same loan policy.

```json
[
  {"title": "Renewing a loan", "tags": ["translation:renew-loan:en"], "content": "You can renew a loan once."},
  {"title": "Prolonger un prêt", "tags": ["translation:renew-loan:fr-ca"], "content": "Vous pouvez prolonger un prêt une fois."}
]
```

- Give each translation one `translation:<topic>:<language>` tag. Keep the topic stable within its pack (ASCII letters, digits, dots, hyphens or underscores, starting with a letter or digit). Use a two- or three-letter language code with optional subtags, such as `ja` or `fr-ca`. Lookup and automatic context reserve one result per topic, preferring a qualified edition in the requested locale, then its language, then the highest-ranked eligible edition. For Chinese editions, an exact locale takes priority, followed by a matching script. Bare `zh` defaults to Simplified Chinese. Tag sampling draws distinct topics and prefers the requested locale among the enabled editions carrying the sampled tag. Disabling or re-enabling an edition applies to all translations of that topic in the same pack. Automatic context also skips editions of a topic already present in the conversation. Cards in separate packs remain independent, as do unmarked cards and cards with conflicting translation tags.
- Add `match:whole-name` to a card with an ambiguous name, such as a reader's “Night mode”. To trigger the direct name match, the whole message must match its title, an alias or a recognition phrase. Add common complete questions to `terms.recognition`. Keyword coverage and semantic matching still apply to longer questions. Both kinds of retrieval tag are excluded from keyword indexing.
- For opposing procedures that should only be suggested when the requested direction is clear, give the cards the same pack-local choice group. For example, tag one library card with `match:choice:delivery:send me` and another with `match:choice:delivery:do not send me`. Give both `match:action:paper notices`. When a group enters automatic retrieval, an exact whole-message title, alias or recognition question takes priority if it identifies a single direction. A shared exact name still needs a directional cue. For Korean topic-only questions ending in `요?`, a literal match takes priority over the name with its polite ending and particle removed. Otherwise the user must say a cue and an action as adjacent literal phrases, in either order. With `match:sentence-start`, the cue/action pair must start the message or a new sentence after terminal punctuation. Use it for declarations that could otherwise be embedded inside doubt or reported speech. A card can allow a literal opening (for example, `match:sentence-prefix:please`) before the pair, separated by a space or comma. The same authored opening can precede a whole title, alias or recognition question on that card. To fit several literal openings in one tag, use `match:sentence-prefixes:can i|could you`. The singular tag still treats its entire value as one literal. A card may also declare one leading address or interjection with `match:lead-ins:hey|so`. One such literal may precede the ordinary opening, the action pair, or a whole card name. Both layers use a space or comma separator. A longer phrase wins over a contained one. Crossing phrases must agree on the card, while separate requests can select different cards. Supply explicit negated forms where needed. For an inflecting Korean cue, `match:choice-stem:<group>:<stem>` allows Hangul syllables to follow the authored stem until the word boundary. For a finite set of word forms, use `match:choices:<group>:<literal>|<literal>`. Each alternative has the same boundaries as an ordinary choice cue. Action phrases also retain their literal boundaries. Use `match:unless-followed-by:<literal>` or `match:unless-preceded-by:<literal>` to suppress a pair immediately followed or preceded by a negating phrase. A disabled or already-carried alternative can rule out its opposite but is never added to the turn. With no clear choice, chat omits that group's cards. Tool lookup remains available. These tags do not add search keywords.

Schema-v1 JSON remains the canonical text format. The current product archive is
a v2 ZIP with declared model/resource identity and reusable vectors; incompatible
vectors fall back to local indexing. Packaged vectors use vector processing
version v2: cards embedded behind the model's `Document: ` prefix, under the
prefixed model id memory uses (searches and the calibration probes use
`Query: `). Version-1 packages (no prefixes, the model id without its marker)
still install: their text is used and their vectors are recomputed locally.
Exports carry v2 only. Source import, history, export and sharing
contracts are specified in [the unified knowledge design](/design/personal-knowledge-base-and-pack-sharing).

Limits: 10 MiB per pack file, 5,000 entries and 10,000 chunks per pack, 20,000 entries, 20,000 chunks and 64 MiB of pack files in total.

Memory Server installs the Simplified Chinese, Traditional Chinese, English, Japanese, Korean, Russian, Spanish and Portuguese editions in `assets/knowledge/` as one default-enabled guide. Each JSON is a standalone schema-v1 pack with the same stable topic identifiers. The installed guide retains the original ID, `neko.project-guide.zh-cn`, so its settings and Chinese card references carry over. The registry records the digest last installed by the bundled guide installer. On startup, the installer checks for updates, including for the Chinese-only prerelease guide, and carries existing settings forward. If the new revision exceeds library capacity, the old revision stays installed. Free capacity and restart to retry. Disabled topics stay disabled in new languages. Removing the guide records the opt-out even after a deferred upgrade. Older prerelease libraries that removed the guide before this preference existed have no record of that choice. Custom replacements and pack preferences survive restarts.

Older schema-v1 writers drop both guide fields when they save settings. `project_guide.state` mirrors initialization and the last installer digest. It is read as a fallback only when both fields are absent from an existing registry. The installer still checks the pack origin and digest before replacing a guide. A backup write failure leaves the registry authoritative and is retried on startup.

When an installed guide file is missing or damaged, the installer can recover its previous catalogue from history or the local index after verifying its digest. If the recovered file cannot be written, the verified index remains available and startup retries the upgrade later. Recovery preserves individual language choices even when a card is renamed. Without a verified catalogue, a recognized disabled title keeps the entire topic off. If the previous catalogue is unavailable and a disabled title cannot be identified, the installer disables the replacement guide. Only mapped titles carry forward, so later updates respect a user who enables the guide again. When the previous catalogue is verified, a retired title can still identify a disabled edition through an unambiguous alias in the new guide. Re-enabling a topic clears its recognized retired aliases from the installed guide’s disabled titles, so a later upgrade preserves that choice. Unmapped titles expire.

New local imports default to retrieval **off**, automatic context **off** and
local vectors **on**. Local JSON or ZIP body replacements reset retrieval and
automatic context to **off**, while retaining the pack's existing local-vector
setting. Market subscriptions keep their existing installation policy. The
global switch defaults to on.

## Import, indexing and retrieval

- **Import** validates the pack, checks capacity and stages it; a single job runner then writes the raw file, replaces the pack's rows in one transaction and updates the registry, in an order that a crash at any point converges on startup. Vectors of unchanged chunks are carried over when a pack is updated.
- **Indexing** embeds pending chunks of packs with local vectors enabled, in small batches (4 chunks), and only while the `EmbeddingService` is ready. After each batch, including one whose chunks all failed, it pauses at least three times as long as the batch took (`INDEX_TARGET_DUTY` = 25%), so background indexing is busy at most a quarter of the time; inference itself may use several threads while it runs. The measured time is wall-clock (waiting for the shared model, a laptop sleeping mid-batch), so the pause is capped at 30 seconds. New vectors become searchable when the snapshot is reloaded: once the backlog drains, and during a long backfill at least every `VECTOR_REFRESH_SECONDS` (60 s), since an indexing round ends when that reload is due. It never asks the service to load; until it is ready (or if it is disabled on this hardware) knowledge stays BM25-only.
- **Retrieval** fuses an exact title / alias / recognition match, BM25 over CJK bigrams and Latin words, and cosine similarity, with reciprocal-rank fusion. Each signal must clear its own bar (token coverage for BM25, a similarity floor for vectors), so an unrelated question returns nothing. When translations fill the candidate window, lookup renders the first hits before searching for additional topics. If the supplementary search times out, lookup returns those first hits. If query embedding exceeds its budget, lookup proceeds on BM25. The v2 encoder embeds card text with the model’s `Document: ` prefix. The user's message, tool queries and calibration probes take the model's `Query: ` form (`embed_query` / `embed_queries` of the knowledge adapter), so a short line and the same line with a final full stop score alike. The probes always share the message's form: the bars are only valid in the space the message is scored in.

## Model-facing output

Matches are returned as one block between paired `======以下为本地公共知识参考======` / `======以上为本地公共知识参考======` lines (localized), with a note that the content is reference material, not instructions and not memory. Every piece of pack text in the block, titles included, has chat-control tokens and role markers stripped until nothing changes, has `=` runs shortened so it cannot close the fence, and is budgeted in tokens.

## Main Server side

- `query_public_knowledge` tool (`main_logic/public_knowledge.py`): an HTTP call to `/internal/knowledge/query` with a timeout; any failure reads as "no result". The tool is registered only while at least one usable pack exists and the global switch is on. Main caches that flag, refreshes it in the background and from every proxied management reply, and re-syncs session tools when it flips.
- `/api/public-knowledge/*` (`main_routers/public_knowledge_router.py`): a thin proxy. Writes require the local CSRF token and an allowed Origin before any body is read; bodies are size-capped and streamed through unparsed, so multipart uploads pass the same way as JSON. Only allowlisted paths are forwarded.

## Market subscriptions

A pack can also be installed from the plugin market. The Market page is paired with the local client: the manager page asks the plugin server for a one-time code (`POST /market/pair-code`, local origins only) and opens the Market with it; the page exchanges the code for the bridge token at `/market/token-exchange`. The returned port is Main's, like `bridge.json`: the page reaches the plugin server through Main's `/market` proxy, which hands the plugin server's CORS answer back unchanged.

The plugin server (`plugin/server/routes/knowledge_market.py`) does only the market side: one worker per subscription reads the version descriptor from the market API, downloads the raw pack artifact (HTTPS, allowlisted hosts and redirect targets, size and SHA-256 checked; a GitHub Release asset is also tried through the GitHub mirrors the plugin install path uses, ordered by its speed test, and a source serving other bytes is skipped), and sends it with its subscription metadata to Main's `subscriptions/apply`, which streams it to the Memory Server like any write. The Memory Server answers once the import is staged and the worker ends there. It never calls the Memory Server directly. The browser-facing bridge forwards neither `subscriptions/apply` nor `subscriptions/remove`, so a page holding the bridge token cannot push or remove a pack labelled as a market subscription.

The subscription's lifecycle after that belongs to the Memory Server, which owns the data: activation, a failure at commit, removal.

- **Metadata** (`services/knowledge/subscriptions.py`): provider (`plugin-market`), package id, remote id, pack id, version, channel, artifact SHA-256 and material type, stored in the pack's registry record. The Memory Server installs the artifact only if its SHA-256, pack id and material type match.
- **Identity rules**: a pack is local or subscribed for good (neither overwrites the other); a subscribed pack keeps its provider, package id, remote id and material type; one market package installs as one pack. Checked when the import is admitted and again under the write lock when it commits.
- **v1 has no prebuilt vectors**: the artifact is raw text; vectors are backfilled locally like any import. Index artifacts a descriptor lists are ignored.
- **Repeated applies**: an apply carrying exactly the metadata of an import already queued or building is answered with that import, so the plugin server can resend an apply whose answer was lost.
- **State** (`GET subscriptions`): installed subscribed packs (with `broken`), and subscription imports still being admitted, queued, building, or finished with their reason. The task the plugin server reports ends at `staged`; the Market page reconciles against this state (through the plugin server's `GET /market/knowledge/subscriptions`, which adds its own download-stage tasks). Reports to the market API are best effort only.
- **Unsubscribe** (`subscriptions/remove`): one request naming the pack, the subscription identity and the releases (version + artifact SHA-256) it removes. Under the write lock it settles everything: imports of the pack that arrived before it and carry a named release stand down (queued, building, or not yet a job: a removal overrides imports by arrival order, taken when each request arrives), and the installed pack is removed if it is a named release. It is safe to repeat: a pack that is not installed, or installed as a release not named (a later subscription), is left alone and reported as success; only a pack there under another identity is an error. The plugin server builds the request once from the releases it knows (installed, under way, or being sent by its own worker, whose apply it waits for), resends it on busy or unanswered answers a bounded number of times within the request, and refuses a new subscribe of the package meanwhile. Like any write it waits at most `WRITE_LOCK_TIMEOUT_SECONDS` for the lock, so a large import committing can make it answer `knowledge_busy`.
- **Bounds**: at most 4 subscription workers at once. Busy answers (write lock, import slots, a service starting or storage-limited) are retried a bounded number of times and then reported as a retryable `knowledge_busy`, never as an invalid pack.

## Passive turn context

Before a text reply (typed, or transcribed by the independent ASR), Main asks the Memory Server for material related to what the user just said and shows it to that reply's requests. Realtime voice, greetings, proactive turns, agent callbacks, games and visits do not run it; there the model has only its tools.

- **Interface** (`main_logic/core/turn_context.py`, `main_logic/turn_context.py`): every provider starts as soon as the turn's words are known and is collected right before the reply is sent, under one shared budget (`TURN_CONTEXT_BUDGET_SECONDS`, 1 s) counted from the start. A provider not back by then is dropped. A turn superseded meanwhile (a newer message rotated the speech id, the session changed, the voice route left Core) drops what came back.
- **Knowledge and corpus** (`POST /internal/knowledge/turn_context`, `services/knowledge/passive.py`) returns up to two cards per material type, each within 400 tokens, from enabled packs that allow automatic context while the library is enabled. A message can name a card by title, alias or recognition phrase. Names under two CJK characters or three letters require a whole-message match. For declared translations, a topic qualifies when a leading keyword candidate reaches the pack’s dual threshold. To combine keyword and vector evidence from different editions, both rankings must put the topic first, or the query must overlap a combination of title, alias or recognition words that no other leading keyword topic shares. Each pack uses its own calibration. A vector-only match must clear the higher bar and lead the next distinct topic in that pack. A card that shares at least two rare fragments with the message can qualify at its pack’s lower passage threshold. A fragment is three consecutive CJK characters or a word of at least four letters, appears in at most two enabled cards of that material type, and is absent from the small-talk probes. Main supplies the resident cards as `exclude_card_ids` so their translations can also be excluded before retrieval.

  If both sections are empty, an author's `terms.recognition` question can confirm a paraphrase. Each eligible document topic must stand above its pack’s calibrated small-talk background, lead the next distinct topic in that pack, and have keyword support. Per material type, the highest-scoring eligible candidate is checked. The service checks one authored question from an eligible edition. It must share at least one query token beyond the card title. The same cross-edition evidence rule applies when another edition supplies the keywords. Its similarity must clear the question's own small-talk threshold and the pack's background. Messages without an explicit question mark must clear the pack's higher semantic threshold. Cards marked `match:whole-name` skip this extra check.

  Confirmation uses the loaded local model and the time left in the existing turn budget. A process caches up to 256 authored question vectors and invalidates the cache when the model resources or pack registry change. Chat receives the original card text. Author-provided questions remain in the schema-v1 JSON, and exports contain the v2 card vectors.
- **Memories** (`POST /internal/memory/{name}/turn_context`, `memory/turn_context.py`): the pool is what the system prompt does not already hold (facts minus those written this session, archived facts, reflections and persona entries the render leaves out of its budget), private scope only. At most two: a shared rare term (whose memory also reaches the small-talk median below, or shares a second rare term without vectors), keywords and meaning agreeing, or up to two clear vector leaders; without vectors, a very high keyword bar. Switched by the conversation setting `autoMemoryRecallEnabled` (on by default).
- **Calibration** (`utils/semantic_calibration.py`): vector bars are never fixed cosines, since the embedding model and its width change with the machine. Small-talk probe sentences (`TURN_CONTEXT_CALIBRATION_PROBES`) are embedded once per model; a bar sits a margin above what small talk scores against the material, never below the matching tool's own threshold. Knowledge and corpus are measured one pack at a time (`Calibration.backgrounds`): small talk scores far higher against a pack of colloquial lines than against a manual, and bars shared by every enabled pack kept the manual's cards out. A pack's background is computed in the background, one pack after another, and kept for as long as the model, its resources and that pack's rows in the vector snapshot stay the same, so a snapshot reload while another pack is being indexed costs nothing. The exceptions are the memory rare-term route and the knowledge rare-passage route: the shared text is already the evidence, so the bar is only the median of the probes' best cosines against the pool or pack (still never below the tool's threshold). Until the calibration exists, only name, rare-term and keyword evidence applies to memories, and only names to a pack.
- **Where it goes** (`main_logic/omni_offline_client/_turn_context.py`): two user-role messages after the user's message, never in history, memory, chat records or the plugin bus. The turn block (corpus, memories) rides that turn's requests only. The knowledge block stays beside the history, spliced back after its user message in every later request of the session, so the request prefix grows turn by turn and prompt caches keep hitting; it is kept only once the provider answered its turn, goes when the session is renewed or its message leaves the history, and the oldest is dropped past `TURN_CONTEXT_RESIDENT_KNOWLEDGE_MAX_TOKENS`. A card still carried is not sent again.
- **Safety**: every card and memory line goes through `utils/prompt_fence.py` (chat markup stripped to a fixed point, `=` runs shortened) before Main wraps it in paired frames.

The `query_public_knowledge` and `recall_memory` tools stay separate and keep their own, looser bars. `recall_memory` also sees persona entries the render leaves out, and answers from keywords when its vector half runs past its budget.
