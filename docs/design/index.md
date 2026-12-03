# Design and Implementation Records

These documents preserve design intent and implementation context. They are grouped by maintenance purpose, not by delivery date. Most records are written in the language used by the original implementation work.

> The current code and tests are authoritative. Read [Documentation Maintenance](/contributing/documentation) before treating a proposal or dated record as a current contract.

## Architecture and long-lived contracts

- [Avatar performance module maintenance](./avatar-performance-module-maintenance)
- [Avatar tool interaction design and maintenance](./avatar-tool-interaction-design-and-maintenance)
- [Avatar tool prompt guidelines](./avatar-tool-prompt-guidelines)
- [Cat Mind state-machine rules](./cat-idle-state-machine-rules)
- [Cat idle states](./cat-idle-states-feature)
- [Deep topic hooks](./deep-topic-hooks)
- [LLM prompt budget](./llm-prompt-budget)
- [Proactive reason-code guide](./proactive-reason-code-guide.zh-CN)
- [User activity tracker](./user-activity-tracker)
- [Voice design architecture](./voice-design-architecture)

## Implemented design records

- [ASR client phase record](./asr-client-phase1)
- [Compact chat mode](./compact-chat-mode-design)
- [Memory event journal](./memory-event-log-rfc)
- [User-driven memory evidence](./memory-evidence-rfc)
- [Learned-memory sync across devices, schema 3](./long-term-memory-sync-v3)
- [Shared experiences, the sectioned recent memo and the people/works line in fact extraction](./shared-experience-memory)
- [Plugin control requests and entry execution](./plugin-control-rpc)
- [PNGTuber lightweight avatar](./pngtuber-lightweight-avatar-plan)
- [Translation subtitle panel](./translation-subtitle-panel-design)
- [TTS provider and voice-source unification](./tts-voice-source-unification)
- [Live2D idle motion selection and recovery](/live2d_motion_plan)
- [PNGTubeRemix layered physics compatibility](/pngtuber-remix-physics-plan)

## N.E.K.O 小剧场与剧本工坊

- [小剧场体验目标与设计约束](./neko-theater-optimization-plan)：当前产品目标、职责与事实权限、运行交付与工坊发布边界、验证方法及维护责任。
- [小剧场架构](./neko-theater-architecture)：当前唯一的实现合同——模块与权限、Story Package／Session／Ledger／记忆归档数据合同、回合流水线、复核与确定性检查、生命周期事务、胶囊展示合同与当前固定模块配置。
- [小剧场设计决策记录](./neko-theater-decisions)：关键取舍、被否决方案及已知风险与未验证范围。

剧本工坊 SDK 的调用、宿主与发布合同见仓库 `services/theater_workshop/README.md`。

## Product-flow and interaction records

- [Unified knowledge base and ready-to-use package sharing](./personal-knowledge-base-and-pack-sharing) — Chinese-only implementation plan and verification record. Personal documents use the existing knowledge packs, search and task pipeline; the plugin manager provides the single interface for documents, history, export and market sharing.
- [Seven-day floating avatar guide](./avatar-floating-7day-complete-guide-dev)
- [Floating avatar panel functions](./avatar-floating-panel-functions)
- [Post-tutorial low-disruption chat branches](./avatar-floating-post-theater-chat-branches)
- [CAT1 Playground Drop](./cat1-playground-drop-design)
- [Cat-form visits: maintained product design](./cat-form-visits) — Chinese-only. The long-term baseline for the friend entry, visible flow, dual-cat ownership, host-authoritative shared world, exit behavior and regression acceptance.
- [Focus / True-Name mode](./focus-truename-mode)
- [Memory-browser particle dissolve](./memory-browser-particle-dissolve)
- [Yui guide-system cursor hiding](./yui-guide-system-cursor-hiding)

## Security, persistence, and incident analysis

- [Screen-history isolation and local references](./screen-history-local-reference) — Chinese-only. Stage 0A-1 (request-side rewrite of chained screen comments) is implemented; explicit reference selection, delivery and context isolation remain a proposal.
- [Local mutation endpoint authentication](./security/local-mutation-auth)
- [Steam Auto-Cloud synchronization](./cloud-save-sync-optimization-plan)
- [Telemetry distribution and Steam user ID race](./telemetry-distribution-race-impact)

## Proposals under review

- [Desktop silent startup](/design/desktop-silent-startup) — English-only. Electron integration proposal and validation fixtures.

## Approved proposals (not yet implemented)

- [Neko visiting infrastructure (v3, all decisions approved)](./visit-infrastructure)
- [Neko visiting: Servers contract](./visit-servers-contract) — Chinese-only. Current contract for the closed-source Servers endpoints; generated from §4.7 of the design record and pinned to it by a unit test.
- [Neko visiting: field tests T1–T15](./visit-field-tests) — Chinese-only. Result table and `chrome://webrtc-internals` acceptance fields for the design record's field-test list.
- [Plugin call chains and capability checks](./plugin-call-chain) — Chinese-only, with an English summary. Host-maintained call chains between plugins, chain-wide capability checks against user consent, and an audit trail; P0–P4 plan, P0 and P1 (observe only) implemented first.
- [NekoPower rewrite](./nekopower-rewrite) — Chinese-only. Replaces the agent module: a resident task brain that routes what the main dialogue dispatches (plugins first, task agent sessions for multi-step work), a built-in Python runtime with optional dsh, one capability gateway, and a per-project work memory.

New records should state whether they are a current contract, implemented record, proposal, historical snapshot, or deprecated document near the beginning.
