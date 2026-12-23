# Design and Implementation Records

These documents preserve design intent and implementation context. They are grouped by maintenance purpose, not by delivery date. Most records are written in the language used by the original implementation work.

> The current code and tests are authoritative. Read [Documentation Maintenance](/contributing/documentation) before treating a proposal or dated record as a current contract.

## UI design language

- [Qingchuang and Xinghui: the UI design language](/design/ui-overhaul/00-design-language) — Chinese-only. Current contract and the single canonical spec for the user interface: philosophy, rules and variable values, motion, templates, self-checks and design decisions. The [directory overview](/design/ui-overhaul/README) lists the playground, the check tools and where the code lives. Changing the spec needs the project owner's approval label; see [UI Changes](/contributing/ui-changes).

## Architecture and long-lived contracts

- [Avatar performance module maintenance](./avatar-performance-module-maintenance)
- [Avatar tool interaction design and maintenance](./avatar-tool-interaction-design-and-maintenance)
- [User-created avatar tools: design and maintenance](./avatar-tool-user-created-design-and-maintenance) — Chinese-only. Long-term rules for locally created avatar tools: `recordVersion: 2` fixed slices and `recordVersion: 3` image-interaction graphs, the editor presets, and the create/modify/delete storage contract. The document records manual acceptance on every surface as still pending.
- [Avatar tool prompt guidelines](./avatar-tool-prompt-guidelines)
- [Cat Mind state-machine rules](./cat-idle-state-machine-rules)
- [Cat idle states](./cat-idle-states-feature)
- [Deep topic hooks](./deep-topic-hooks)
- [Image message history](./image-message-history) — Current contract for `utils/image_history.py`: how offline image turns keep or drop pixels in history and leave an attachment receipt.
- [Image-generation plugin contract and task-agent media loop](./image-gen-plugin-contract) — The vendor-neutral request/result schema for optional image-generation and editing plugins, and how task-agent image artifacts are validated and shown inline in chat (#4291).
- [LLM prompt budget](./llm-prompt-budget)
- [Local integration branch maintenance](./local-integration-maintenance) — Current contract for `scripts/maintain_local.py`: backing up, reviewing and merging upstream changes into a personal `local/…` branch. A checkout that never carries local commits can use `scripts/dev_launcher` instead: it fast-forwards the official branch, syncs dependencies, builds the frontends and starts the backend.
- [Plugin local HTTP service and proxy](./plugin-service-proxy) — Chinese-only implemented record. Plugin authors read [static pages and the local service](/plugins/static-ui#local-http-service).
- [Plugin model slots](./plugin-model-slots) — Current contract for plugin-only model settings (`config/plugin_models.json`), manifest-declared usage bindings, SDK access and the Plugin API page.
- [Python role runtime preview](./role-runtime-preview.zh-CN) — Chinese instructions for trying the optional runtime and returning to the previous chat flow.
- [Proactive reason-code guide](./proactive-reason-code-guide.zh-CN)
- [User activity tracker](./user-activity-tracker)
- [Voice design architecture](./voice-design-architecture)

## Voice input and speaker identity

- [ASR client phase record](./asr-client-phase1)
- [Smart Turn v3 runtime contract](./smart-turn-v3-runtime-contract) — Chinese-only. Current contract between Smart Turn, provider endpoints, backpressure recovery and transcript routing in the independent ASR runtime.
- [SmartTurn v3 human-voice and Electron validation](./smart-turn-v3-human-electron-validation) — Validation procedure and evidence boundary. A checkpoint replay pass does not approve product-quality endpointing; that approval stays blocked without the live Electron matrix.
- [Phase 4B voice throttling contract](./phase4b-voice-throttling) — RNNoise evidence, wake and endpoint ownership, and throttling rules that change resource scheduling only.
- [Phase 4C speaker shadow](./phase4c-speaker-shadow) — Chinese-only. Permission and dependency contract for the default-off speaker-similarity observer, which has no authority over ASR decisions.
- [Phase 4C-B CAM++ speaker shadow backend](./speaker-shadow-phase4c-b-campplus) — Chinese-only implemented record (#2450). Later code such as `main_logic/voice_identity_service/` may supersede details.
- [Phase 4C-C in-memory speaker reference and profile](./speaker-reference-profile) — Chinese-only. Model identity, reference vector and profile lifecycle in `main_logic/voice_identity/`.

## Implemented design records

- [Compact chat mode](./compact-chat-mode-design)
- [Memory event journal](./memory-event-log-rfc)
- [User-driven memory evidence](./memory-evidence-rfc)
- [Learned-memory sync across devices, schema 3](./long-term-memory-sync-v3)
- [Shared experiences, the sectioned recent memo and the people/works line in fact extraction](./shared-experience-memory)
- [Legacy in-game memory cleanup](./legacy-memory-cleanup-rfc)
- [Plugin control requests and entry execution](./plugin-control-rpc)
- [PNGTuber lightweight avatar](./pngtuber-lightweight-avatar-plan)
- [Proactive chat domain refactor](./proactive-chat-domain-refactor-design) — Chinese-only. The move of proactive-chat logic into `main_logic/proactive_chat/`; the body is the 2026-07-22 snapshot and a dated section lists modules and gates added since.
- [Model workshop integration (N.E.K.O side)](./model-workshop-integration) — Chinese-only. Steps N1–N4 merged with #3752 on 2026-11-29; opening production linking with the market still waits for joint acceptance on real machines.
- [Translation subtitle panel](./translation-subtitle-panel-design)
- [TTS provider and voice-source unification](./tts-voice-source-unification) — The provider dispatch registry is implemented; the source-first voice picker UI remains a proposal.
- [Live2D idle motion selection and recovery](/live2d_motion_plan)
- [PNGTubeRemix layered physics compatibility](/pngtuber-remix-physics-plan)

## Neko visiting

- [Neko visiting infrastructure (v3)](./visit-infrastructure) — Chinese-only implemented record. Visits have been on by default since 2026-10-26 (`NEKO_VISIT_ENABLED=0` turns them off); parts of the body still use pre-implementation wording, and a dated section lists changes merged in November and December.
- [Neko visiting: Servers contract](./visit-servers-contract) — Chinese-only. Current contract for the closed-source Servers endpoints; generated from §4.7 of the design record and pinned to it by a unit test.
- [Neko visiting: field tests T1–T15](./visit-field-tests) — Chinese-only. Result table and `chrome://webrtc-internals` acceptance fields for the design record's field-test list.

## Multi-instance and local visits

- [Multi-instance and local visit developer tools](./multi-instance-local-visit) — Chinese-only implemented tool record. `scripts/multi_instance.py` runs one isolated profile per role (independent data root, runtime lock, Electron userData and ports; the official Steam shell attaches to the git backend through `customPorts`), and `scripts/local_visit_server.py` plus a local `livekit-server --dev` lets two isolated instances on one machine visit each other without the community Servers. TTS audio relay stays off by default so one shared speaker plays every line once. Not a shipped feature; the production visit contract is unchanged.

## N.E.K.O 小剧场与剧本工坊

- [小剧场体验目标与设计约束](./neko-theater-optimization-plan)：当前产品目标、职责与事实权限、运行交付与工坊发布边界、验证方法及维护责任。
- [小剧场架构](./neko-theater-architecture)：当前唯一的实现合同——模块与权限、Story Package／Session／Ledger／记忆归档数据合同、回合流水线、复核与确定性检查、生命周期事务、胶囊展示合同与当前固定模块配置。
- [小剧场设计决策记录](./neko-theater-decisions)：关键取舍、被否决方案及已知风险与未验证范围。
- [小剧场市场接入](./neko-theater-market-integration)：已实现设计记录——主动入口、随机邀约选剧、内置剧本安装与市场导入。
- [小剧场 Actor 与叙事提案职责拆分](./neko-theater-actor-responsibility-split)：历史实验方案；其中的动态叙事账本已删除，不描述当前链路。

剧本工坊 SDK 的调用、宿主与发布合同见仓库 `services/theater_workshop/README.md`。

## Product-flow and interaction records

- [Unified knowledge base and ready-to-use package sharing](./personal-knowledge-base-and-pack-sharing) — Chinese-only implementation plan and verification record, merged with #3765 on 2026-11-27. Personal documents use the existing knowledge packs, search and task pipeline; the plugin manager provides the single interface for documents, history, export and market sharing.
- [Knowledge package version updates](/design/knowledge-package-version-updates) — Chinese-only implementation record covering author submissions, independent review, update notices, installation and verification.
- [Seven-day floating avatar guide](./avatar-floating-7day-complete-guide-dev)
- [Seven-day tutorial content inventory](./seven-day-tutorial-content-inventory) — Chinese-only. A static inventory of the 48 scenes in the seven day modules, taken at a stated commit as input for the click guide; not a runtime acceptance record.
- [Click guide: development and validation](./click-guide-development) — Chinese-only. Modules in `static/tutorial/click-guide/`, progress state, opened-window handling and validation for the one-off click guide offered when the tutorial is reactivated.
- [Click guide: step order and advancement](./guided-onboarding-sequence) — Chinese-only. The two-stage route (chat capsule, then the buttons beside the avatar) and what advances each step.
- [Floating avatar panel functions](./avatar-floating-panel-functions)
- [Post-tutorial low-disruption chat branches](./avatar-floating-post-theater-chat-branches)
- [CAT1 Playground Drop](./cat1-playground-drop-design)
- [Cat-form visits: maintained product design](./cat-form-visits) — Chinese-only. The long-term baseline for the friend entry, visible flow, dual-cat ownership, host-authoritative shared world, exit behavior and regression acceptance.
- [Focus / True-Name mode](./focus-truename-mode)
- [Memory-browser particle dissolve](./memory-browser-particle-dissolve) — Chinese-only historical record. The particle effect was removed in #2465; the document's dated section describes the current row fade-out.
- [Yui guide-system cursor hiding](./yui-guide-system-cursor-hiding)

## Security, persistence, and incident analysis

- [Screen-history isolation and local references](./screen-history-local-reference) — Chinese-only. Stage 0A-1 (request-side rewrite of chained screen comments) is implemented; explicit reference selection, delivery and context isolation remain a proposal.
- [Local mutation endpoint authentication](./security/local-mutation-auth)
- [Community accounts and remote instance access](./security/community-remote-access) — Chinese-only implemented record (#3289, merged 2026-10-05). First-connection instance authorization for remote access, checked separately from community account login; the release and on-device acceptance items it lists were merge gates, not a record that all were completed.
- [Speaker trust, platform-neutral design](./speaker-trust-platform-neutral) — Chinese-only design record for moving the speaker trust pool to the memory server with an entity ← account model; the pool now lives in `memory/trust_store.py`.
- [Speaker trust: entity ontology revision](./speaker-trust-entity-ontology-revision) — Chinese-only revision of §2 of the design above: why the two QQ channels cannot be linked automatically and how one entity links accounts across channels.
- [Speaker trust: entity-centric semantics](./speaker-trust-entity-semantics) — Chinese-only §2.15: testable invariants for entities, group participants and trust; it takes precedence over the two records above where they conflict.
- [Steam Auto-Cloud synchronization](./cloud-save-sync-optimization-plan)
- [Telemetry distribution and Steam user ID race](./telemetry-distribution-race-impact)

## Proposals and partly implemented plans

- [Plugin call chains and capability checks](./plugin-call-chain) — Chinese-only, with an English summary. Host-maintained call chains between plugins, chain-wide capability checks against the user's plugin permissions, and an audit trail. P0 and P1 landed with #3780 (observe only); P2–P4 are not implemented and the host still refuses no calls.
- [NekoPower rewrite](./nekopower-rewrite) — Chinese-only. Approved direction plus per-PR landing notes (partly implemented). Replaces the agent module: a resident task brain that routes what the main dialogue dispatches (plugins first, task agent sessions for multi-step work), a built-in Python runtime with optional dsh, one capability gateway, and a per-project work memory. Section 19 summarizes what landed by 2026-12-03.
- [NekoPower agency and more kinds of familiars](./nekopower-agency/00-overview) — Chinese-only. A full agentic front end for task agents (the “agency”) and other vendors' agents as runtimes or child task agents, in eight pull requests. The runtime registry (part 1) has landed; the rest is a plan.
- [Prosody loss after custom ASR takes over](./custom-asr-prosody-followup) — Chinese-only proposal, not implemented. Custom ASR itself landed (#4200, #4216); none of the four directions for keeping tone and emotion information is implemented.

New records should state whether they are a current contract, implemented record, proposal, historical snapshot, or deprecated document near the beginning.
