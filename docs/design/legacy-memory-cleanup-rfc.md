# 存量长期记忆自动化清理方案与实测评估（RFC v2）

- **状态**：Implemented（已按 Owner 拍板 1–4 落地，含 B1 同日唯一作品名消歧护栏与同步向量预热）
- **代码基线**：`origin/main` @ `5988f9ccf4`（2026-12-03，含 `fact_archive/` 分片改造）
- **关联能力**：[Memory System](/architecture/memory-system)、[User-driven memory evidence](./memory-evidence-rfc)、[Learned-memory sync across devices, schema 3](./long-term-memory-sync-v3)、[Shared experiences, the sectioned recent memo and the people/works line in fact extraction](./shared-experience-memory)、[LLM prompt budget](./llm-prompt-budget)
- **前置说明**：本文档中所有实测数据均在**进程隔离 + 根目录隔离的离线沙箱**中完成；所有真实历史样本均已完全匿名化（样本名用 `样本 A / B / C`，游戏作品名泛化为 `沙盒建造游戏 A` 等），不出现任何私聊原文、角色真名、具体游戏真名或隐私细节。所有「人工核验」均由本 RFC 编写方（AI 代理在本地脱敏审计表上逐条审查原文）完成，非外部人工复核。

---

## 零、已拍板结论、既定默认值与需回报的新发现

### 0.1 Owner 已拍板结论（2026-12-03，全部落盘）

1. **存量游戏过程事实的去向 — 选 B（已确认成本并认领）**：先按游戏归并成共同经历卡（`memory/experiences.py`，每个被清的游戏一张卡，键前缀 `legacy:`），再把原事实移入冷存（`arbitration_reason='legacy_ingame_cleanup'`，无 `superseded_by`）；绝不直接冷存而不留共同经历卡。
2. **新增模型调用策略 — 选甲**：使用与线上事实抽取同一档位 `EVIDENCE_EXTRACT_FACTS_MODEL_TIER`（现值 `memory`）全量扫一遍；不做关键词词表预筛，不改用 `recognition` 档小模型，**不做用户开关**；同步保持 `#4357` 线上 `FACT_EXTRACTION_*` 提示词不变。
3. **无正式作品名判据 — 选 B1**：两道门判别允许**具名内置小游戏**（如具体名称的球类或棋类内置小游戏）独立建卡，并允许在正文未写游戏名时**仅当同批同日（同一 `YYYY-MM-DD`）其它显式条目唯一指向 1 部游戏**时通过 `same_day_context` 确定性继承补全；若同日存在 0 部或 `>=2` 部不同游戏、提案标题与当日唯一游戏不一致、或属于「未知游戏 / sandbox survival game」等泛称，由纯代码护栏强制降级为 `keep` + `unknown_title=true`。
4. **写卡后即时向量预热 — 已采纳**：写卡完成后在同一清理流程中同步执行 `aembedding_backlog` → `embed_batch` → `aapply_embeddings`，避免新生成的大游戏卡片因暂无向量被 `_cosine_rank` 跳过而挤出 `hybrid_recall` Top-8。

### 0.2 维护者评审既定默认值（实现期沿用；若改需在 PR 描述说明）

- **Q1**：全扫、不预筛、走 `EVIDENCE_EXTRACT_FACTS_MODEL_TIER`、不做用户开关。
- **Q2**：`facts_archive.json` 中由弱事实归档迁入且尚无 `arbitration_archived_at` 的条目（`weak_archived_at`）一并纳入候选池。
- **Q3**：孤立游戏事实冷存后没有 `survivor` 替代事实时，保留反思/人格里的旧 `source_fact_ids`（不改指经历卡；且同事务退役全部证据被撤回的未晋升反思）。
- **Q4**：`ingame_or_plot_detail` 加入 `memory/introspection.py` 的 `_RESTATEMENT_BLOCKING_ISSUES`。
- **Q5**：不必卡在 `#4414` 之前；前序目录备份沿用 `legacy_dedup` 独立目录模式，不接入尚未合入的 `#4412` 与 `#4254`。
- **Q6**：在 `app/memory_server/evidence_loops.py` 的空闲维护循环中排在 `legacy_dedup` **之前**执行，但两者各自幂等，不互设前置依赖。
- **作品名认不出的条目默认 `keep`**（并计数汇报）；**存量卡用 `legacy:` 键前缀**，不接管进行中对话卡、不被新对话并入、不进摘要目录；**「每条旧事实只判一次」取代「按版本号只跑一次」**；**这一期事实侧只清游戏**，不清影视/小说/动画剧情细节。

### 0.3 补测后需向 Owner 与维护者显式回报的 4 项关键发现

1. **消耗实测 vs 拍板预估对比（有两项微超预估）**：
   - **Stage 1 判定调用**：两道门 v4 提示词实测为每 1,127 条 `39` 次调用、`146,104` token、`82.69s` 模型时间（wall `106.02s`），折合每千条约 **34.6 次调用、129.6k token、73.4s 模型时间**（`~129.6k` 较此前 v1 `~117k` 估算偏高 **+10.9%**，源于两道门反误杀规则与输出 JSON 标题字段增加；耗时反更短，注：表 2.2 的 v1 耗时也由 `"约 139 秒"` 修正为每千条 `123.7s`）。
   - **Stage 1.5 条件别名归并（新增微调用）**：为解决同一游戏跨批次或跨语种拆卡（如样本 A 同一游戏拆出中/英文两组 `57 + 25` 条），当去重作品名 `>= 2` 时增加 1 次轻量归并调用；实测仅样本 A/B 各触发 1 次（分别 `489` / `374` token，约 `1.0s–1.6s`），成功将样本 A 别名合为 1 张卡。
   - **Stage 2 归并写卡**：严格实测 **每个被清游戏 1 次调用**（合计 `5` 次调用、`8,459` token、`5.59s` 模型时间），与“约 1 次/游戏”预估一致（若未来单个游戏事实极多触发分块，首轮分块摘要能直接放进总合并预算时为 `N + 1` 次，否则 `_synthesize_game_card` 最多递归分块 4 轮后截断再做总合并）。
   - **周度内省规则 8**：实测全部 8 个语种精确增量在 **111 至 166 token/次**（其中 `zh` `134`、`en` `114`、`es` `111`、`pt` `115`、`ru` `132`、`ko` `147` 在 `100–150` 区间内；**`zh-TW` `157` 与 `ja` `166` 略高于 `150` 上限**）。首轮运行因应用动作增加会比基线多跑 `2` 次确认轮次，**收敛后稳态每周 0 新增调用**（维持每角色 1 次、`+111~166 tok/call`）。
2. **`#4357` 现行抽取提示词在补充场景下仍会漏抽（Exp C 实测，交 Owner 决策是否另改抽取提示词）**：
   - 用现行 `FACT_EXTRACTION_PROMPT["zh"]`（`config/prompts/prompts_memory.py:1906-1917`）测 4 段构造对话：Boss 战与装备数值被完美拦截（仅留 1 句近况）；**但「局中掉线重登」仍抽出 2 条含当前任务目标的事实现况，「单局小游戏邀约」亦抽出 1 条含角色分工的未来计划**（因这两者属于现实发生而非作品虚构内部）。这解释了为什么 `12-02` 补充规则确有必要，但**是否收紧线上抽取提示词属于产品口径变更，不在本 RFC 顺手改动，交由 owner 另行决策**。
3. **`unknown_title` 漏留规模与 3 轮稳定性偏低（按评审 §2.5 回报）**：
   - 在 v4 三轮独立评测中，样本 A 冷存数依次为 **`84 / 53 / 42`**，均值 **Jaccard = `0.5928`**（三轮交集 `38`，并集 `85`），同期显式标 `"unknown_title": true` 保守留存数为 **`0 / 4 / 12`**；对照样本 C 中另有 `3` 条未具正式名的英文内置球类小游戏邀约也因此归入 `unknown_title` 保守留存（样本 C 冷存率 `0.0%`，三轮 `Jaccard = 1.0000`）。
   - 波动并非随机乱删误杀（`run1` 偶发漏入的 2 条开发配置与 1 条 URL 在 `run2`/`run3` 均被稳定拦回），而是 **`31/47` 条波动条目**属于“单条正文只写‘在游戏中’而未重复游戏名”的真局内操作——模型在“借同批上下文推断作品名”与“死守单条文本标 `unknown_title -> keep`”之间整批摆动。请 owner 确认：维持“无正式作品名一律 `keep`”，还是允许实现期对高置信单批游戏增加“同批主作品名消歧补全”策略。
4. **体验卡刚写入无向量会被同类事实挤出 Top-8（已由沙盒证实并补入设计）**：
   - 写卡刚完成时，新卡尚无缓存向量；`memory/hybrid_recall.py:694-698` 的 `_cosine_rank` 会直接跳过无向量的文档。在样本 A/B 主游戏中，数十条带缓存向量的宏观游戏偏好与项目事实填满了 Top-8，导致**未预热前两大核心游戏卡 `q1` / `q2` 均未进 Top-8（`(False, False)`）**；按生产 `EmbeddingWarmupWorker` 路径对新卡执行 `aembedding_backlog` → `embed_batch` → `aapply_embeddings` 后，**`q2` 立即升至 5/5（100% 召回），样本 A 全部 3 张卡 `q1` 与 `q2` 均达 3/3（100%）**。本设计已补充“写卡后主动触发或同步预热新卡向量”。

---

## 一、背景与近 14 天记忆系统 PR 边界

近 14 天记忆系统合入并推进了大量 QoL 与数据可靠性加固（如 `#4334` / `#4347` / `#4354` / `#4357` / `#4358` / `#4370` / `#4380` / `#4381` / `#4387` / `#4393` / `#4411`），以及在途 PR（`#4414` 跨角色共享用户画像、`#4413` 冲突主动澄清、`#4412` 存储与云同步安全网、`#4254` 记忆浏览与校准 UI）。

但针对**历史存量事实库中积累的大量“游戏单局操作流水账”**，代码级审计与沙箱实测表明现有机制**无法自愈**：

1. **新入口防护回不去旧存量**：`#4357` 的抽取边界与 `#4380` / `#4393` 的会话去重只作用于新写入或单回合注入阶段，对已经落入 `facts.json` 与 `facts_archive.json` 的历史条目不产生回溯清理。
2. **弱事实归档行在召回读取端未被过滤**：`memory/facts/forget_archive.py:842` 起的 `aarchive_stale_weak_facts` 会把未吸收的超龄弱线索（`importance < 5`）移入 `facts_archive.json` 并加盖 `weak_archived_at`；核对 `memory/hybrid_recall.py:1045-1059` 可知，`_aload_archive_facts` 仅过滤了 `subject_archived_at` 与 `arbitration_archived_at`——该处注释最初针对的是“已吸收归档留作 BM25 关键词长尾”，而 `weak_archived_at` 是 `#4354`（`5b1f5b4aa9`）才新增的字段，彼时并未改动 `hybrid_recall.py`。因此实情是**读取端未对弱归档行做过滤**（非原设计为弱线索而留）；是否应在召回池直接屏蔽弱归档行会改变现行召回行为，不在本 RFC 中顺手修改。
3. **一次性去重只合并相似对，不删孤立流水账**：`memory/legacy_dedup.py` 与 `app/memory_server/legacy_dedup.py`（`VERSION = 1`、`NOMINATE_COSINE = 0.80`）只针对同源或高余弦相似的成对事实做 `merge` / `replace`，单条独立存在的局内操作完全不会被提名。
4. **周度内省不管事实库，且缺少局内/剧情维度**：`memory/introspection.py`（`#4381`）仅审阅每周注入的 `persona + reflections`，其 `ISSUE_CODES` 与 `config/prompts/prompts_memory.py` 的 8 语种模板均未定义“局内过程或作品内部细节”规则，导致包含具体局内操作玩法的旧反思反而会被合并保留。
5. **与在途 PR `#4414` 的精确风险边界**：`#4414` 的跨角色共享画像综合从各角色**活跃的 `facts.json`（及 `persona + reflections`）** 采集证据，**不直接读取 `facts_archive.json`**。在本文档 1,127 条本地样本中，`830` 条已在 `facts_archive.json`，只有约 `12` 条（`1.1%`，占全部候选待清条目的 `~12%`）仍留在活跃 `facts.json` 中，因此**本清理器不必卡在 `#4414` 之前，作为并行或后置收尾即可**，但在实现前仍可顺手把活跃区残余的几十条游戏操作与旧反思提前收口。

---

## 二、离线沙箱实测方法、隔离验证与全量数据

### 2.1 脱敏实验数据集与基线环境

| 匿名样本 | 活跃事实 (`facts.json`) | 归档事实 (`facts_archive.json`) | 总事实数 | 启发式游戏线索（其中强局内线索） | 活跃反思 `pending+confirmed`（含游戏线索） | 样本角色定位 |
|---|---|---|---|---|---|---|
| **样本 A** | 92 | 493 | **585** | 83（49） | 9（5） | 多游戏重度样本（含大量单局操作碎屑 + 正常游戏偏好） |
| **样本 B** | 152 | 214 | **366** | 46（20） | 19（6） | 游戏 + 直播/开发混合样本（含大量开发与测试观察事实） |
| **样本 C** | 53 | 123 | **176** | 0（0） | 10（0） | 低游戏日常向纯净对照组（专用于测误杀率与过度清理上限） |
| **合计** | **297** | **830** | **1,127** | **129（69）** | **38（11）** | — |

> 注：上表活跃反思 `38` 条口径为 `pending + confirmed`（未永久压制）；另有样本 A、C 各 1 条已 `promoted` 反思不在每周自省可编辑集内。

- **模型档位**：`EVIDENCE_EXTRACT_FACTS_MODEL_TIER`（现值 `memory` 档），沙箱实测绑定免计费测试模型；另在 `90` 条子集上以 `recognition` 档小模型作已拒绝备选方案对照（全部调用经 `utils/llm_client`，严格带成对水印围栏、`timeout` 与输出 token 上限，无 `temperature=`）。
- **向量服务**：本地 ONNX `local-text-retrieval-v1-256d-int8-mlen1024`（仅在隔离沙箱内读取）。
- **隔离与零污染硬验证**：实验前基准 `pristine_manifest.json` 共 **95 个** memory 文件；全部写入型沙箱实验（含 `run_new_m1`、`run_focused_combo`、`run_game_only` 及本次两道门 v4 全链路沙盒验证）复原后逐文件做 SHA-256 校验，均为 **`95/95`、0 mismatches（100% 字节级一致）**；所有实验结束并清除临时审计文件后，运行 `verify_step5.py` 对宿主机备份压缩包与两处真实记忆根目录做 SHA-256 比对，均为 **0 新增、0 删除、0 修改**。

### 2.2 实验一（`origin/main` 自愈能力）算术核验与可信范围声明

在 `origin/main` 未改任何生产规则，依次跑通 `aarchive_stale_weak_facts` → `#4381` 周度内省 → `legacy_dedup` → `MemoryRefineEngine._compute_clusters`：

- **活跃库抽干算术核验（回答评审 §4.5 #1）**：
  - 样本 A：`92（pristine 活跃）- 46（pristine 活跃中已有 absorbed=True 标记）- 44（weak_moved）= 2`（精确吻合）；
  - 样本 B：`152 - 146（absorbed）- 2（weak_moved）= 4`（精确吻合）；
  - 样本 C：`53 - 46（absorbed）- 5（weak_moved）= 2`（精确吻合）。
  - **原因确认**：`memory/facts/forget_archive.py:937-938` 在 `aarchive_stale_weak_facts` 内锁下同步调用 `_archive_absorbed`。由于这批离线备份文件写入时间为 2026 年 4–7 月，在 **2026-12 时钟**下几乎全部超龄，导致第一步即把 297 条活跃库抽干到只剩 8 条。
  - **结论可信范围收窄**：因此，RFC v1 第 3.1 / 3.2 节展示的“弱归档后游戏召回从 37→39 变化、8 探针各自命中率”**仅代表陈旧离线备份在当前时钟下活跃库几乎抽空、靠每探针 4 条 BM25 归档补位时的表现，不能直接外推至活跃事实充足的持续日常用户**；在持续使用中的用户端，新旧游戏事实混合留在活跃库内，仍需依赖经历卡向量预热才能避免卡片在召回 Top-8 中被已有事实挤出（见 2.5 节实测）。

- **既有机制残余统计**（总耗 `20` 次调用、`39,070` tok、`46.27s` LLM）：`aarchive_stale_weak_facts` 与 `#4381` 内省后，`legacy_dedup` 仅冷存 18 / 29 / 3 条（仅 9 条为游戏类），样本 A 归档池仍留 **76 条游戏相关事实（含 42 条强局内线索）**、样本 B 仍留 **44 条（含 19 条）**；基线 `#4381` 自省后样本 A 仍保留 3 条强局内玩法反思。现有机制确实**无法自愈存量游戏流水账**。

### 2.3 实验二（Judge v1 → 两道门 Judge v4 对比）与 §4.5/§4.6 数据补全

按拍板 1（选 B 先建卡再冷存）与拍板 2（选甲全量扫描），我们将早期 `M1-game-only`（v1，`63` 条冷存）迭代升级为严格锚定 `#4357` 三分法与 `12-02` 补充边界、并先过「是否真实进入游戏游玩过程」再过「能否明确认出具体游戏名」的 **两道门版（v4）**：

1. **各版冷存量与对照组对比（全量 1,127 条候选）**：

| 版本与边界说明 | 冷存总量（A / B / C） | 对照组 样本 C 冷存率 | 认不出作品名保留数（`unknown_title`） | 非游戏/开发误杀（编写方逐条审阅） | 核验小结 |
|---|---|---|---|---|---|
| `M1-wide`（已淘汰：6 类+改写） | **464**（240 / 129 / 95） | **54.0%** | — | 极高（大量改写与误杀正常记忆） | 不可接受 |
| `M1-focused`（已淘汰：3 类） | **195**（119 / 38 / 38） | **21.59%** | — | 高（`one_off_noise` 误杀开发与生活） | 不可接受 |
| **`M1-game-only`（v1，旧版直接冷存口径）** | **63**（58 / 3 / 2） | **1.14%**（2 条小游戏单局邀约） | 未分列 | **0 条**（严格扣除 3 条泛化机制描述后精确率 **`60/63`（95.2%）**；宽口径 `63/63`） | 未建卡、且缺少与线上 `#4357` 边界及作品名门槛的直接耦合 |
| **`v3`（#4357 对齐初版 + 别名归并，过渡对比）** | **101**（88 / 10 / 3） | **1.70%**（3 条球类小游戏邀约） | 2（日文小游戏邀约） | 仍混入约 6–8 条开发配置/预告片识别/视频选题/后台挂机，主因“见到游戏名即过审” | 已修正为 v4 两道门 |
| **`v4`（两道门 + Stage 1.5 别名归并，最终沙盒基线）** | **89**（**84 / 5 / 0**） | **0.00%**（3 条英文无正式名邀约被 Gate 2 保留） | **3**（样本 A `0` / B `0` / C `3`） | 样本 B 从 10 降至 5（开发/起源/挂机/选题误杀清零）；全量 89 条含 **`3` 条非游玩误杀**（2 条英文同批模块配置受挫 + 1 条 URL 分享）及 **`1–2` 条近况/时长边界**；严格精确率 **`84–85/89`（94.4%–95.5%）**，非游戏/开发误杀 `3.4%` | 在不增加白名单/预筛前提下，逼近该免计费模型单轮批量能力上限 |

2. **被清条目的原始存储来源分布（回答 §4.6）**：

| 口径版本 | `pristine` 状态分布 | 经过 `aarchive_stale_weak_facts` 后（`post_weak_sweep`） |
|---|---|---|
| `M1-game-only` v1（`63` 条） | `live_unabsorbed`: 9（A=9）<br>`live_absorbed`: 28（A=28）<br>`arch_absorbed`: 26（A=21, B=3, C=2） | **`weak_archived_row`: 9**（A=9）<br>**`absorbed_archived_row`: 54**（A=49, B=3, C=2） |
| **两道门 v4（`89` 条）** | `live_unabsorbed`: **11**（A=11）<br>`live_absorbed`: **40**（A=40）<br>`arch_absorbed`: **38**（A=33, B=5, C=0） | **`weak_archived_row`: 11**（A=11）<br>**`absorbed_archived_row`: 78**（A=73, B=5, C=0） |

3. **`69` 条启发式强局内线索（`mc_ingame`）交集与漏检人工核验（回答 §4.5 #2）**：
   - **v1（`63` 条）**：与 `69` 条 `mc_ingame` 交集 `26` 条（A=23, B=3），额外命中不带正则标签的单局事实 `37` 条（A=35, C=2）；保留的 `43` 条 `mc_ingame` 事实经逐条核验：`37/43` 为有效长期偏好/角色来源/AI 研发事实，约 `6/43`（全在样本 A）为边界单局操作或单次邀约漏网。
   - **v4（`89` 条）**：与 `69` 条 `mc_ingame` 交集增至 **`42` 条**（A=38, B=4），同时清出 **`47` 条不带 `mc_ingame` 正则标签**的真实单局流水账（含英文挖矿/熔炉/掉线重登行与中文跨游戏事实）；保留的 **`27` 条 `mc_ingame` 事实**（A=11, B=16）经编写方逐条审核：**`27/27` 全部为长期偏好、拒绝声明、AI 开发测试、直播观察或口误寒暄，真实局内流水账漏检 0 条**。

4. **冷存集与 `38` 条活跃反思（`pending + confirmed`）的重叠度（回答 §4.4）**：
   - 在 **v1（`63` 条）** 上：`0` 条 `all_hit`、**`5` 条 `partial_hit`**（样本 A `pending` 3 条分别命中 `5/8`、`1/5`、`26/102`；样本 B `pending` 1 条命中 `1/122`；样本 C `pending` 1 条命中 `2/19`）、`33` 条 `none_hit`（另 2 条 `promoted` 均 `none_hit`）。全部 5 条受影响反思均生成于 `fact_source_counts` 引入之前（`counts = null`）。
   - 在 **v4（`89` 条）** 上：`0` 条 `all_hit`、**`6` 条 `partial_hit`**（样本 A `pending` 5 条、样本 B `pending` 1 条）、`32` 条 `none_hit`；本轮 `pending_all_withdrawn_retired = 0`。虽然本地旧样本尚未出现 `all_hit` 样本，但“部分证据被清导致用户来源降为 0、原本直接走 `awaits_user_signal` 或全清反而不拦”的机制链条已在代码中确认，仍须做确定性退役与单测保护（见 4.2 节第 7 点）。

### 2.4 v4 归并写卡、别名处理、双通道冲突与向量预热后召回实测（回答 §2.10）

1. **作品分组、Stage 1.5 别名归并与写卡实测**：

| 匿名样本 | 判冷事实数 | Stage 1 原始作品组数 | Stage 1.5 别名归并（`unify_game_titles_llm`） | 归并写卡数 | 各卡容纳事实分布（匿名） | 归并模型消耗（总 Token / 耗时） |
|---|---|---|---|---|---|---|
| **样本 A** | `84` | `4` 组（含核心作品中/英别名 `57` 与 `25`） | `1` 次调用、`489` tok、`1.55s` LLM：成功将英文别名并入中文正名（`4 → 3` 组） | **3/3**（`created`, `event_time_approximate=True`） | `沙盒建造游戏 A`: **82** 条<br>`桌面概率游戏 C`: **1** 条<br>`射击游戏 D`: **1** 条 | `3` 次调用、`6,292` tok（`6,098 + 194`）、`3.43s` LLM（wall `5.25s`） |
| **样本 B** | `5` | `2` 组 | `1` 次调用、`374` tok、`1.03s` LLM：判定非同一作品，保持 `2 → 2` | **2/2**（`created`, `event_time_approximate=True`） | `沙盒建造游戏 A`: **4** 条<br>`模拟冒险游戏 E`: **1** 条 | `2` 次调用、`2,167` tok（`2,005 + 162`）、`2.16s` LLM（wall `3.37s`） |
| **样本 C** | `0` | `0` 组（3 条英文无正式名邀约记入 `unk=3` 保守留存） | `0` 次调用（跳过） | **0/0** | — | `0` |
| **合计** | **89** | `6` → `5` 组 | `2` 次调用、`863` tok | **5/5** | `82 / 1 / 1 / 4 / 1` | **`5` 次调用、`8,459` tok、`5.59s` LLM**（严格 = `1 次/游戏`） |

2. **逐张卡片防脑补核验**：编写方对写出的全部 5 张卡文本与各自全部源事实逐一比对：**0 张出现无中生有的剧情/游玩脑补**（例如只含分享 URL 的 `桌面概率游戏 C` 卡片如实记录为“分享了相关 URL”，未像早期初版那样脑补为“双方一起进行了游玩”）。唯一检测到的格式微瑕：样本 B 的 `沙盒建造游戏 A` 卡片中，模型将同一句正面评价同时写入 `summary` 与 `user_reaction`，`build_card_text` 拼接渲染后出现句义重复；已在 4.2 节第 4 点加入确定性去重约束。

3. **双通道隔离冲突检验（样本 A 主游戏 `82` 条卡片上实测）**：
   - 在写入存量卡前先于样本 A 通过 `apply_compression` 预置一张同名 `"ongoing"`（`source="recent_compress"`）对话卡；
   - **冲突 1 验证（`ongoing_untouched_by_legacy_upsert: True`）**：存量写入跳过无主卡片接管，原进行中对话卡 `source` / `status` / `progress` 保持不变；
   - **目录隔离验证（`active_catalog_excludes_legacy: True`）**：`active_catalog` 返回集合排除所有 `source="legacy_cleanup"` 卡片；
   - **冲突 2 验证（`new_compression_excluded_legacy: True`）**：清理当天通过 `apply_compression` 压缩新对话后，新增进展准确更新原进行中对话卡（`created=0, updated=1`），存量卡保持完全未改写。

4. **体验卡 `hybrid_recall` 召回对比（预热前 vs 预热后）与恢复删除**：
   - 对每张写入的卡分别以两句核心问题探测 `hybrid_recall(..., experience_store=exp_store)`：`q1 = "我们一起玩过{title}吗"`、`q2 = "之前在{title}里做过什么"`：
   - **预热前（卡刚写入，`_VECTOR_FIELDS` 为 `None`）**：样本 A、B 的主游戏卡 `沙盒建造游戏 A` 均因缺少向量在 `_cosine_rank` 被跳过、仅靠 BM25 被数十条宏观同类游戏事实挤出 Top-8，呈现 **`q1/q2` 双未命中（`3/5` 张小众卡命中，`0/2` 主游戏卡命中）**。
   - **模拟 `EmbeddingWarmupWorker` 预热后（样本 A 嵌入 4 卡 + 样本 B 嵌入 2 卡）**：
     - **`q2` 召回率 = `5/5`（100%）**：样本 A 3 张（`游戏 A/C/D`）与样本 B 2 张（`游戏 A/E`）全部进入 Top-8（层级 `experience`）；
     - **`q1` 召回率 = `4/5`（80%）**：样本 A 3/3 全命中（100%）；仅样本 B 的 `游戏 A` 在 `q1` 未进 Top-6（因该卡正文描述“自主学习/录像”而非“一起玩过”，Top-6 槽位由直接含共同话题词的 `fact` / `fact_archive` 占据，而在 `q2` 已于第 4 位稳定召回）。
   - **删除与恢复验证**：调用 `ExperienceStore.aremove(ch, key_prefixes=("legacy:",))` 后，`leftover_legacy` 全部为 `0`；恢复备份并校验 `95/95` 文件 SHA-256 100% 一致；宏观游戏偏好与项目开发事实仍保留在事实库中。

### 2.5 v4 三轮独立重复判定稳定性实测（回答 §4.5 #4）

以完全独立的缓存（无交叉命中，每次 `39` 批全量请求线上 `memory` 档模型）对 1,127 条存量重跑 3 轮：

| 匿名样本 | Run 1 冷存（`unk`） | Run 2 冷存（`unk`） | Run 3 冷存（`unk`） | 3 轮交集 / 并集 | 两两 Jaccard (`1-2 / 1-3 / 2-3`) | **平均 Jaccard** | 票数分布 (`3/3` / `2/3` / `1/3`) |
|---|---|---|---|---|---|---|---|
| **样本 A**（585 条） | 84（0） | 53（4） | 42（12） | **38** / **85** | `0.6118` / `0.5000` / `0.6667` | **`0.5928`** | 38 / 18 / 29（共 47 条波动） |
| **样本 B**（366 条） | 5（0） | 4（0） | 3（0） | **3** / **6** | `0.5000` / `0.6000` / `0.7500` | **`0.6167`** | 3 / 0 / 3 |
| **样本 C**（176 条） | 0（3） | 0（0） | 0（0） | **0** / **0** | `1.0000` / `1.0000` / `1.0000` | **`1.0000`** | 0 / 0 / 0（稳定 0 误杀） |

- **47 条样本 A 波动条目的精确定性归因**：
  1. **`31/47`（66.0%）为“单条正文未直呼具体游戏名”的真实局内流水账**：包括 13 条英文炉灶/木头/卡顿行（`run1/2` 借同批前文归入游戏 A、`run3` 严守单条文本标 `keep`）与 18 条仅写“在游戏中/沙盒生存游戏”的中文坐标/制作/死亡行（仅 `run1` 归入、`run2/3` 全批按 `unknown_title` 留存）。**这是造成样本 A 均值 `0.5928` 的决定性原因，效果上是保守漏留，而非误删日常记忆**。
  2. **`9/47`（19.1%）为 Run 1 漏网噪音被后两轮自动消除**：`run1` 偶发漏入的 `2` 条模块配置受挫、`1` 条 URL 分享、`6` 条互动愿望行全部只有 `1/3` 票，在 `run2` 与 `run3` 中全部被稳定拦回。
  3. **`7/47`（14.9%）为少量边界描述**：如视幻觉/卡顿类比/近况陈述。
  4. **标题拼写多态实测**：3 轮间模型对同一游戏分别给出了中文正式名、英文原名以及 `"英文名（中文名）"` 三种写法——进一步印证 **Stage 1.5 别名归并（外加括注归一化）在生产链路中的必要性**。

### 2.6 周度内省 `ingame_or_plot_detail` 3 周稳态、现行抽取核验与 8 语种烟雾测试（回答 §4.1 #3、§4.2、§4.5 #5/#6、§4.7）

- **Exp B（`ingame_or_plot_detail` 3 周稳态实测，`memory/introspection.py` `_build_prompt` 每轮探测语种注入全 8 语种版本，0 处 `work` 歧义）**：
  - 规则 8 实测精确 token 增量（`count_tokens`）：`zh=134`、`zh-TW=157`、`en=114`、`ja=166`、`ko=147`、`ru=132`、`es=111`、`pt=115`。
  - **收紧效果**：收紧前带歧义的旧命名标签曾在样本 A 把工作疲惫沟通习惯误读为“extended hard work”而误杀，也曾误杀样本 B 的 2 条直播研发/系统验证反思；更名为 `ingame_or_plot_detail` 并明确排除开发调试与日常插曲后：
    - 样本 A `ingame_or_plot_detail = 0`（不再误杀沟通习惯）；
    - 样本 B `ingame_or_plot_detail = 0`（直播研发与功能测试 2 条误伤清零），**第 3 周达到完全稳态收敛（`rounds=1, applied=0`）**；
    - 样本 C `week1` 仍压制 **1 条单次外卖延迟英文反思**（因英文原句聚焦“hours-long single incident”，大模型泛化为“具体单次事件”，属提示词边缘案例），第 3 周结束于 2 轮确认收尾（`rounds=2, applied=1`）；
    - **非游戏影视/小说/动画剧情在本批 3 个样本中实际命中为 `0` 条**（所有反思均不含剧情流水账）。
  - **首轮 vs 稳态轮次说明（回答评审 §3）**：基线自省跑 `7` 轮共 `17,108` token，而 Week 1 跑了 `9` 轮（多 `+2` 次调用）共 `22,252` token。多出的 `2` 次是因为 `arun_introspection`（`memory/introspection.py:680-761`）在 `applied > 0` 时继续下一轮直到 `applied == 0` 或达 `MEMORY_INTROSPECTION_MAX_ROUNDS=3`；新规则在首轮触发动作与联动改写使原本 2 轮收手的样本多跑了 1 轮。随着旧积压被改写/压制完毕，Week 2 消耗降为 `16,869` token，**Week 3 进一步降为 `5` 次调用（`8,155` token），完全稳态下每个角色每次周度内省仅调用 1 次（合计 3 次），比基线多 0 次调用、仅增加规则 8 本身的 `111–166 tok/call`**。

- **Exp C（现行 `#4357` `FACT_EXTRACTION_PROMPT["zh"]` 4 场景实测，回答 §4.1 #3）**：`4` 次调用、`8,399` token、`7.94s`：
  - `scene1`（游戏中掉线卡死重登 + 接着做铁镐）：抽出 **2 条**（曾联机游玩 + 当前目标完成某工具制作）；
  - `scene2`（单次即时开局小游戏邀约）：本次运行抽出 **1 条**（双方将玩某小游戏与本局站位；注：免计费模型具有非确定性，同一提示早先一轮曾抽出 0 条）；
  - `scene3`（具体 Boss 阶段与抗性装备数值）：**仅抽出 1 条“最近在玩《作品名》”近况**，Boss 与装备数值被成功拦截；
  - `scene4`（周末联机偏好 + 第一人称 3D 眩晕）：准确抽出 **2 条**长期偏好与体质。

- **Exp D（全 8 语种合并硬反例烟雾测试，回答 §4.5 #5）**：每语种构造 8 条纯虚构样本（含 3 条正例：采矿建造、Boss 战喝药、局中掉线重登 + 5 条负例：长期偏好、加班疲惫、小说剧情、**算术×UI模型选项测试**、**AI 机器人报错调试 + 预告片 URL 分享**）：
  - `zh` / `zh-TW` / `en` / `ja` / `ko` / `ru` / `es` / `pt` **全部 8/8 语种实现 `valid_json=True, tp=3/3, tn=5/5, fp=0, fn=0, titles_extracted=3/3`**（`8` 次调用、`12,118` token、`13.86s`）。
  - **已知局限声明**：除中文与英文具备真实历史样本实测外，`zh-TW`、`ja`、`ko`、`ru`、`es`、`pt` 仅通过了虚构合成批测试，尚无真实多语种用户历史库验证。

---

## 三、消耗「前 → 后」明细与已评估未采纳方案

### 3.1 方案 2A（已拍板路线）消耗「前 → 后」对照表

> 经核查 `config/providers.py` 与 `utils/token_tracker/`，仓库不维护统一商用 API 单价，下表给出实测调用数、Tokens、模型耗时与相对“现有生产基线”的严格增量。全部 LLM 调用统一通过 `config_manager.aget_model_api_config(EVIDENCE_EXTRACT_FACTS_MODEL_TIER)`（`config/memory_settings.py:1363`，现值 `memory`）。

| 成本项与生命周期 | 性质（新调用 vs 既有调用变长） | 变更前（`origin/main` 基线） | 变更后（本方案实测） | 每千条存量 / 单周期净增量 |
|---|---|---|---|---|
| **1. 存量判定扫描**（一次性，按 `judged_ids` 幂等，空闲分片，无新候选后 `0` 调用） | **新增调用** | `0` 调用 / `0` token | `39` 次（1,127 条）：`127,959` prompt + `18,145` completion = **`146,104` tok**，`82.69s` LLM | 每千条约 **`34.6` 次、`129.6k` tok、`73.4s` LLM**（高出拍板预估 `~117k` 约 `+10.9%`） |
| **2. 作品名别名归并**（一次性、仅去重名 `>=2` 且有判冷事实的角色触发） | **新增微调用** | `0` 调用 / `0` token | `2` 次（A/B 各 1 次，C 跳过）：`783` prompt + `80` completion = **`863` tok**，`2.58s` LLM | `0–1` 次 / 角色，约 **`370–490` tok/角色** |
| **3. 共同经历归并写卡**（一次性，按归并后游戏作品分卡；超单次上限时首轮分块可直入总合并则为 `N+1` 次，否则最多递归分块 4 轮后再合并） | **新增调用** | `0` 调用 / `0` token | `5` 次（5 张卡）：`8,103` prompt + `356` completion = **`8,459` tok**，`5.59s` LLM | 严格 **`1` 次 / 被清游戏**（与拍板预估一致），约 `1.1k–2.1k` tok/游戏 |
| **4. 体验卡向量预热**（写卡后调用本地 ONNX 嵌入） | 本地纯 CPU 计算（0 LLM 调用） | `0` | 嵌入 `6` 张卡片（耗时 `< 0.1s`） | **0 LLM Token**，局部毫秒级 |
| **5. 周度内省新增规则 8 `[ingame_or_plot_detail]`** | **既有调用长期变长**（非新增调用） | `#4381` 基线 `7` 次、`17,108` tok、`28.28s` LLM | 仅首周整理多跑 2 次收敛轮（`9` 次、`22,252` tok）；Week 3 降至 `5` 次 `8,155` tok；**稳态每周 0 新增调用**，仅规则文本长出 **`111–166 tok/call`** | 稳态每周 **+`111–166` prompt tok / 角色·次**（`zh` `+134`，`zh-TW` `157` / `ja` `166` 微超 `100–150` 预估） |

> 注：以上一次性总计（1,127 条 + 5 卡 + 2 次别名归并）实测仅 **`46` 次调用、`155,426` token、`90.86s` LLM 时间**；叠加 `legacy_dedup` 排在其后运行（见第 4 节）后，还可省掉原本为这批局内事实配对去重的冗余 LLM 仲裁调用。

### 3.2 已评估但未采纳的备选方案（仅留数据供备查）

1. **方案 2B（已否定：改用 `recognition` 档小模型或做“小模型粗筛 + 大模型复核”二段式）**：
   - 在固定 `90` 条子集（A 前 60 + B 前 30）上以 `recognition` 档实测：`M1-wide` 一致率 `76.7%`（`69/90`）、`M1-focused` `96.7%`（`87/90`）、`M1-game-only` **`93.3%`**（`84/90`，总耗 `10,231 tok / 8.38s`，6 条差异中有 5 条是小模型更保守留 `keep`）。虽可用于极度敏感计费场景，但违背单一模型档位维护简单性与高精度目标，已按拍板 2 否决。
2. **方案 2C（已否定：基于双语/8 语种闭集关键词词表 + `fold_script` 预筛 `M2`）**：
   - 离线验证对 v1 `63` 条冷存：纯中文正则仅命中 **`44/63`（69.84%）**，双语正则 `M2` 命中 **`61/63`（96.83%）**（仅省下 82.1% 批次数至 7 批 `~23.7k tok`，漏掉 2 条不含游戏词的英文感知条目）。一旦推向全 8 语种与开放式游戏词汇（新游/音游/二游黑话），繁体补词易与日文汉字碰撞且需长期维护词表债，已按拍板 2 否决。

---

## 四、拟议生产架构设计

整体保持两个互耦度极低的小子模块：子模块 A 收口反思与人格注入层，子模块 B 做「判定 → 别名归并 → 经历写卡 → 向量预热 → 冷存与关联退役」。

### 4.1 子模块 A：周度内省补齐 `[ingame_or_plot_detail]` 规则（Q4 已定）

- **改动位置**：
  1. `memory/introspection.py`：`ISSUE_CODES` 与 `_RESTATEMENT_BLOCKING_ISSUES` 均新增 `'ingame_or_plot_detail'`（流水账属于措辞本身问题，防止重述还原）。
  2. `config/prompts/prompts_memory.py`：`MEMORY_INTROSPECTION_PROMPT` 与 `MEMORY_INTROSPECTION_SCOPED_PROMPT` **全部 8 个语种键**（`['zh', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'es', 'pt']`）同步在既有条目前追加第 8 条规则。
- **范围差异说明（回答评审 §4.2）**：
  - 事实侧这一期**只清理游戏**，是因为历史事实条目短、缺上下文，测试发现影视/小说剧情类精确率（约 13/15）与非游戏事件混杂度不足以支撑自动批量撤回事实；
  - 反思侧是一整段可读总结并直接占系统提示词常驻预算，因此规则 8 覆盖**游戏单局过程 + 影视/小说/动画剧情细节**，但在中文及 7 个非中文语种正文中**严禁出现 `work` 歧义词**（已全文替换为 `gameplay` / `story plot` / `software engineering debugging` 等无歧义表达），并**显式排除现实生活单次插曲与软件/AI 开发测试流程**。
- **中文参考条款（0 具体游戏名、全 8 语种均带成对 `======以下为...======` / `======以上为...======` 水印且遵循繁体规则与禁用物化称呼）**：
  > `8. 游戏局内过程或作品内部细节：仅限于单局游戏内的具体操作（资源采集、合成制造、坐标装备、关卡与 Boss 打法、比分过程、掉线重登或单局邀约），或影视/小说/动画/书籍的具体剧情桥段与台词；真实生活中的单次日常插曲（如点餐配送、外出琐事）、软件/AI 开发测试流程及关于用户或{AI_NAME}性格、偏好、习惯与长期活动的概括一律保留 [ingame_or_plot_detail]`

### 4.2 子模块 B：存量游戏过程先归并经历卡再冷存（`legacy_ingame_cleanup`）

整体复用 `memory/legacy_dedup.py` + `app/memory_server/legacy_dedup.py` 已验证的「离线空闲维护 + 独立目录备份 + 断点续传 + 多端同步」范式，仅采用方案 2A（无开关、无预筛）。

1. **模块职责与守卫边界（回答 §2.9）**：
   - `memory/legacy_ingame_cleanup.py`：纯领域逻辑、版本与键常量（`ARCHIVE_REASON = 'legacy_ingame_cleanup'`、`EXPERIENCE_SOURCE = 'legacy_cleanup'`、`EXPERIENCE_KEY_PREFIX = 'legacy:'`、`MAINTENANCE_KEY = 'legacyIngameCleanup'`、`BACKUP_PREFIX = 'legacy-ingame-cleanup-'`、`BACKUP_RETENTION_DAYS = 30`）、候选筛选、B1 两道门 + 同日唯一作品护栏、行指纹、别名归并校验与目录备份清理。**严格禁止在该模块及 `memory/facts`、`memory/reflection`、`memory/persona`、`memory/evidence.py`、`memory/introspection.py`、`memory/long_term_sync.py` 导入 `ExperienceStore` 或读写经历文件**。
   - `app/memory_server/legacy_ingame_cleanup.py`：仅此模块登记进 `tests/unit/test_shared_experience_guards.py` 的 `EXPERIENCE_READERS`。负责在 `evidence_loops.py` 调度下串联三段执行、静态签名稳态零开销缓存、`ExperienceStore` 写卡与同步向量预热、`FactStore` / `cold_store` / `memory.archive_shards` 落盘与同事务反思退役，以及发布 `long_term_portable.json` 整数版本标记和 `/internal/memory/{lanlan_name}/legacy_ingame_cleanup/restore` 回滚入口。
   - `config/prompts/prompts_memory.py` + `memory/legacy_ingame_cleanup.py`：前者作为 L0 纯模板层新增 8 语种「两道门存量判定提示词」、「通用别名归并提示词」及「历史经历卡归并提示词」（其中字段写法规约复用同文件 `SUMMARY_EXPERIENCE_ADDENDUM`）与 `get_*` 取词器；后者作为 L2 领域层提供经 `fence_safe` + `render_prompt_template` 单次安全渲染函数，遵守 `check_module_layering.py` 单向依赖边界；全部模板 **0 具体游戏名、带成对简化字水印围栏**；`zh-TW` 严格按台湾繁体本地化。
   - `config/memory_settings.py` / `config/__init__.py` §3.7：集中登记活跃常量：`LEGACY_INGAME_BATCH_SIZE = 30`、`LEGACY_INGAME_FACT_INPUT_MAX_TOKENS = 512`、`LEGACY_INGAME_JUDGE_PROMPT_MAX_TOKENS = 8000`、`LEGACY_INGAME_ALIAS_INPUT_MAX_TOKENS = 2000`、`LEGACY_INGAME_MERGE_INPUT_MAX_TOKENS = 3000`、`LEGACY_INGAME_LLM_TIMEOUT_SECONDS = 90.0`、`LEGACY_INGAME_BACKUP_RETENTION_DAYS = 30`；LLM 输出统一复用 `runtime.fact_store._allm_call_with_retries` 的 `LLM_OUTPUT_GUARD_MAX_TOKENS = 4096`（防止默认开启思考的 `memory` 档模型因过小上限在 JSON 输出前耗尽额度），满足 `scripts/check_llm_budget.py` 与 `check_no_temperature.py`。任何包含事实文本的调试/审计输出只能用 `print`，**禁止写 `logger`**。

2. **「存量」可检验时间界与「每条只判一次」机制（回答 §4.3）**：
   - **时间定义**：`memory/scopes.py` 的 `is_legacy_private_entry(row)` 语义是「未设 scope 的私聊条目」，并不等同历史条目。本方案规定：在某个角色**首次运行本清理器时**，写入不可变的基准截止时刻 `cutoffAt` 于每角色进度文件 `legacy_ingame_cleanup.json`（与 `judgedIds` 均仅保存在本地 `legacy_ingame_cleanup.json`），而在 `long_term_portable.json` 中遵循 V3 协议规则仅发布整数版本号 `maintenance.legacyIngameCleanup = 1`（`long_term_memory_protocol._maintenance` 要求值落在 `1..1000` 整数区间）。
   - **候选过滤条件（全部同时满足）**：
     1. `is_legacy_private_entry(row)` 为真；
     2. `created_at < cutoffAt`（严格排除升级/首次清理启动之后新写入的事实；缺失 `created_at` 视作截断前历史）；
     3. 覆盖 `facts.json` 与 `fact_archive/` 分片 / 旧版 `facts_archive.json`（通过 `memory.archive_shards.read_fact_archive_sync`，含 `weak_archived_at` 与 `absorbed`）中**尚未被仲裁或主体过期归档**（`not row.get('arbitration_archived_at') and not row.get('subject_archived_at')`）的条目；
     4. `row['id']` **未出现在本角色进度文件的 `judgedIds` 集合中**（实现「每条旧事实只判一次」；同时 `/restore` 放回的副本会把新 `id` 写入 `judgedIds`，避免下轮被自动重清）。
   - **稳态零开销与多端补判边界**：取消“写完 `MAINTENANCE_KEY` 后永远整角色跳过”的开关；`stage == 'done'` 且 `organizer.allowed(name)` 时先对比进程内磁盘 `stat` 签名缓存（无变化时 **0 JSON 读取、0 LLM 调用**），若其它设备同步来早期旧事实（`created_at < cutoffAt` 且不在 `judgedIds`），自动转入增量判定与更新。**已知边界两项**：(a) 仍在运行旧客户端版本的其它设备在此之后新产生（`created_at >= cutoffAt`）的流水账，本存量清理器管不到；(b) `#4357` 为提示词软约束，新版本对话下极少数场景（如掉线重登或单局邀约）仍可能继续产出。

3. **判定口径（锚定 `#4357` 三分法 + `12-02` 补充 + 拍板 3 `B1` 两道门）**：
   - **第一道门（事件本质）**：仅当事实记录玩家或角色**实际进入具体游戏游玩**时产生的局内操作与数值（`#4357` 第三类：资源采集、合成制造、建造设施、坐标传送、关卡与 Boss 打法、装备数值、对局进展、击杀/死亡重生），**或 `12-02`「过程进经历库」新增的两类单局过程**（a. 实际该局游玩途中掉线/卡死重登；b. 明确针对当下立即开打的单局游玩邀约），才算通过第一道门。`#4357` 第一类（偏好、性格、3D 眩晕等体质、习惯、现实打算、围绕游戏展开的 AI/软件开发配置报错与直播/后台状态观察）、`#4357` 第二类（一句话近况）、非游戏事实（影视小说剧情、日常、算术问答/UI/模型选择测试、纯预告片识别或链接分享）一律直接 `keep`。
   - **第二道门（具名作品 + B1 同日唯一游戏护栏）**：过第一道门且能从原文明确辨认出具体具名游戏（含具名内置小游戏）写入 `"title"`（`title_source="explicit"`），才判 `archive_cold`；若原文未直说游戏名，仅允许模型以 `title_source="same_day_context"` 填入同批同一 `YYYY-MM-DD` 显式指向的游戏名。代码侧 `validate_batch_decisions` 同步执行确定性双重校验：(a) `is_meaningful_game_title` 拒绝「未知游戏 / 某游戏 / sandbox survival game / 测试互动」等泛称；(b) 对 `same_day_context` 检查该日同批显式条目在合并括号译名变体后是否**严格等于 1 个**且标题匹配，若同日有 `0` 个或 `>= 2` 个不同游戏，强制降级为 `keep` + `unknown_title=true`。所有 JSON 解析失败、缺项、越界或超时在前两次连续失败时保存进度并暂停等待下次空闲，第 3 次（`MAX_FAILURES = 3`）仍失败则将该批保守降级为 `keep` 并继续推进后续批次。

4. **三段断点续传流程、写卡接口与防重复/防脑补设计（回答 §2.2、§2.3、§2.5、§2.6）**：
   - 严禁边判边写（`upsert_keyed` 会整段覆盖卡片 `summary`，同一游戏的事实分落多批时后者会盖掉前者），严格拆为可断点续传的三步：
     - **Step A（全量判定并持久化进度）**：分批判定所有候选（默认 `BATCH_SIZE=30`），将 `{id: {action, raw_title, fingerprint, decided_at}}` 写入进度文件；行指纹直接复用 `legacy_dedup.fingerprint(row)`（`memory/legacy_dedup.py:100`）；此阶段零改动事实库与经历库。
     - **Step B（按作品分组归并写卡）**：
       - 对所有判冷条目做 `normalize_title` 分组；若某角色去重分组数 `>= 2`，先调一次通用 `unify_game_titles_llm` 将确定同指一部作品的中英文别名/译名归并为列表内出现的最正式名；
       - 每组事实按时间排序拼入围栏输入（若事实过多超过 `LEGACY_INGAME_MERGE_INPUT_MAX_TOKENS`，则先分块摘要再递归合并——当首轮分块摘要能直接放进总合并预算时为 `N+1` 次调用，否则 `_synthesize_game_card` 最多分块 4 轮后截断再做总合并），复用 `SUMMARY_EXPERIENCE_ADDENDUM` 写法并叠加硬约束：仅写源事实明确包含内容、禁止为仅发邀约或仅分享链接的条目脑补游玩发生、且**若已填写 `summary` 中等价反应句则省略 `user_reaction`**（入库前再用规范化完整句精确匹配做一次确定性去重检查，保留逗号归属或含义可能相反的高相似句）；
       - 通过记忆服务进程内直接调用 `ExperienceStore.aupsert_keyed`（`memory/experiences.py:873`）写入：`key = f"legacy:{normalize_title(canonical_title)}"`、`kind = "game"`、`source = "legacy_cleanup"`、`status = "completed"`、`event_start_at` / `event_end_at` 取该组事实最早与最晚时间；
       - **接口扩展（回答 §2.3 & §2.5 两项明确选型）**：为 `upsert_keyed` 增加两个向后兼容默认值可选参数——`event_time_approximate: bool = False`（存量清理传 `True`，明确标记时间戳为事实写入估计而非真实事件起止）与 `user_reaction: str | None = None`（省略或传 `None` 时保留卡片已有 `user_reaction`，显式传入字符串时覆盖写入、传入 `""` 则清空；存量清理显式传入合成后的反应文本而不再往 `summary` 尾部硬拼，保持结构对齐 `EXPERIENCE_REACTION_MAX_TOKENS` 80 token 上限）。
     - **Step C（写卡成功后再冷存原事实 + 立即向量预热）**：
       - **仅对已成功写入经历卡的游戏组**执行该组事实的冷存；若某组归并调用失败或写卡未落盘，该组事实本轮保留不冷存也不标已完结，计入连续失败上限后留待下次空闲重跑；若进度文件中记录的候选在应用前已被用户改动（`fingerprint(current_row) != saved_fp`），自动跳过该条不冷存；
       - **立即向量预热（尽力而为）**：本轮新写入或更新的 `legacy:` 卡片随后在同一角色上下文中主动唤醒 `EmbeddingWarmupWorker`（或当 `get_embedding_service().is_available()` 时顺路执行一轮优先级 `aembedding_backlog(..., priority_keys=...)` → `embed_batch` → `aapply_embeddings(..., priority_keys=...)`），尽力在写入当轮补齐向量以进入 `_cosine_rank` 召回；若嵌入服务不可用或预热失败，卡片会暂保持无向量状态，直到后台 `EmbeddingWarmupWorker` 后续补齐。

5. **和现有卡片规则的两处冲突隔离与 200 卡上限（回答 §2.4）**：
   - **冲突 1（不接管进行中对话卡）**：`memory/experiences.py:941-948` 在 `upsert_keyed` 新建键时默认搜无主卡片（`not item.get("upsert_key")`）并直接接管改写为通道状态。当 `source == "legacy_cleanup"` 时，必须**跳过 `_find_title_match` 接管逻辑，直接创建独立历史卡片**，绝不把用户当前仍在游玩的同名进行中对话卡改写为 `"completed"`。
   - **冲突 2（不被新对话并入、不进摘要目录）**：在 `active_catalog`（`memory/experiences.py:789-793`）和 `apply_compression` 的按标题查重（同文件 `:845` 调用的 `_find_title_match`）两处过滤中，**排除 `source == "legacy_cleanup"` 卡片**；新对话谈及同名游戏时按现有规则创建自己的进行中卡片并入正常流转，互不覆盖。
   - **200 张上限边界**：活跃卡片上限为 `EXPERIENCE_MAX_ACTIVE`（`200` 张），超出时由 `_move_overflow_to_cold`（同文件 `:1134`）按“已完成 / 超 90 天未碰的进行中卡片最旧优先”移入 `experience_cold/` 分片，且 `source == "legacy_cleanup"` 卡片按其历史事件时间排序并在同时间下优先退位；新建 `legacy:` 卡片时由 `upsert_keyed` 在存储锁内原子执行 `can_admit_legacy_card` 校验：根据插入候选卡后的超额数量 `overflow = len(cards) + 1 - EXPERIENCE_MAX_ACTIVE`，在按淘汰顺序排序的列表里检查即将被移出的前 `overflow` 张卡（`ranked[:overflow]`）——若其中包含 `legacy_cleanup` 卡片则直接拒绝（不再越过历史卡去挤出普通卡），否则要求其中最晚淘汰的一张（`ranked[overflow - 1]`）严格旧于历史候选；拒绝时返回 `("capacity_full", "")`，清理流程据此跳过该组回补并保留原始事实，既不在锁竞争或单次超额提交下挤出更新近的用户真实经历卡，也不互相挤出已有历史卡。此外，若增量合并原本依赖的既有历史卡在合成窗口内被并发淘汰（`require_existing=True` 触发 `("missing_existing", "")`），会清掉陈旧快照并重新校验当前事实后再基于仍有效条目合成；而四项时间字段全缺失的无日期旧事实保留 `event_start_at`/`event_end_at` 为 `None`（不用写入时间 `stamp` 兜底），可使用空位但绝不在满容时挤出任何有日期用户卡。

6. **冷存落盘细节、备份保留与恢复机制（回答 §2.7、§6）**：
   - **活跃行 vs 归档行差异化落盘（回答 §6 第 1 条）**：
     - 仍在 `facts.json` 的活跃行：直接在 `fact_store._get_persist_alock(name)` 锁下调用现成的 **`aarchive_arbitrated_facts`**（`memory/facts/forget_archive.py`，支持 `superseded_by=None` 的冷存撤回路径，自动写冷存并清理与逐一删索引）；
     - 已在 `fact_archive/` 分片或旧版 `facts_archive.json` 的归档行：在 `fact_store._get_persist_alock(name)` + `fact_store._get_lock(name)` 与云存档写事务保护下，先写 `cold_store.append(..., identity=_fact_scoped_identity)`（带 `arbitration_archived_at` 与 `arbitration_reason='legacy_ingame_cleanup'`、不写 `superseded_by`），再调用 **`memory.archive_shards.rewrite_fact_archive_sync`** 原子重写分片及旧版归档文件移除这批行，并调用 `adelete_fact_from_index` 与 `_invalidate_pool_cache()`。
   - **前置整目录备份与清理策略（回答 §6 第 3 条）**：为避免双份一次性维护在多个周期下长期积累体积（嵌入向量占空间大头），每个角色**仅在首轮实际应用冷存前**创建 1 份 `backups/legacy-ingame-cleanup-<ts>/`，并在备份元数据写明截止时刻；**维护完成（`maintenance` 标记落盘）满 30 天后，由空闲循环自动清理超过保留期的旧清理备份目录**（同时也支持经恢复入口回滚或运维手动删除）。
   - **在线回滚入口与全目录物理恢复区分（回答 §2.7 & §6）**：在线 API / `restore(name)` 入口面向多端同步安全撤销：调用 **`await experience_store.aremove(name, key_prefixes=("legacy:",))`** 清除活跃 `shared_experiences.json` 与 `experience_cold/` 分片中的存量副本，按 `owned()` 识别并把冷存事实以新 `id`（`restored_from` 指向原 id）放回活跃池，对清理退役的 `pending` 反思按新 id 重建可恢复副本（去掉退场屏蔽并把 `source_fact_ids` / `counted_fact_ids` 重映射至恢复后的事实 id，同时在旧条目上清除 `issue` 解除后续复述拦截），并在 `legacy_ingame_cleanup.json` 写入 `restoredOptOut = true` 以停止后续空闲轮自动重跑；若需要与清理前**字节级完全一致**的本机回滚（例如撤回已保留的原 id 与精确磁盘文件内容），则直接以停机方式还原 `backups/legacy-ingame-cleanup-<ts>/` 整目录备份。

7. **冷存对反思晋升的连带影响（回答 §4.4）**：
   - 无 `superseded_by` 的 `arbitration_archived_at` 行会被 `is_withdrawn_fact`（`memory/evidence.py:148`）识别为撤回，`current_fact_source_counts` 扣减其来源贡献；`awaits_user_signal` 在“用户来源大于 0，**或角色来源不大于 0**”时均视为无需等待用户确认（`memory/reflection/promotion.py:86-96` 晋升时带冷存占位重算）。
   - 由此导致：(a) 若反思部分事实被清使 `user_obs` 归零但剩 `ai_disclosure`，则会卡在待用户确认；(b) 若反思**全部**来源事实均被清使计数双双归零，`awaits_user_signal` 会判定通过并可能被自动晋升进人格。
   - **处理设计**：延续 Q3 原则保留旧 `source_fact_ids`（严禁把共同经历卡作为替代证据喂给反思或人格），同时在 Step C 冷存落盘的**同一锁事务中**，检查该角色尚未晋升（`status == "pending"` 且尚未 `permanent_suppression`）的反思：**凡本次后其全部关联证据事实在 `load_facts_full(..., include_cold_stubs=True)` 中均为 `is_withdrawn_fact` 者，确定性加盖 `permanent_suppression`（`issue="ingame_or_plot_detail"`）原地退役**；`confirmed` 反思保持留待周度内省按规则 8 审查，或由人类证据后续修正。必须为此新增上述两条情形的单元测试（部分撤回 vs 全部撤回同事务退役）。

8. **多端同步边界（回答 §2.8）**：
   - 不需要升 `schema 3` 同步版本。`memory/long_term_sync.py:270-278`、`:400-405` 与 `:873-887` 已原生把“有 `arbitration_archived_at` 且无 `superseded_by` 的冷存行”按 `status='retracted'` 同步至多端，冷存事实正文仅留本机（仅传出 id 名单、截止时间与 `maintenance` 标记）。
   - 共同经历卡文件（`shared_experiences.json`）纳入云存档受管清单，**不进 V3 学习记忆同步，也不进记忆浏览器快照**。因此，启用云存档的设备可同步获得合并后的共同经历卡，仅走 V3 协议同步的另一端会看到这批旧游戏流水账已变为 `retracted` 撤回态且不带卡。此为现有两条架构规则自然叠加的预期结果。

9. **空闲调度顺序（Q5 & Q6）**：
   - 在 `app/memory_server/evidence_loops.py` 中，`legacy_ingame_cleanup` 排在 `legacy_dedup` **之前**执行，但两者不设互锁前置条件——任一跳过或暂未完成均不影响另一方幂等安全运行。先行清掉单局游戏流水账，可避免 `legacy_dedup` 浪费配对模型调用去仲裁本该归并进经历卡的碎屑。

---

## 五、文档同步与实现阶段验收门禁

1. **前置文档与守卫同步**：
   - `tests/unit/test_shared_experience_guards.py:29` 的 `EXPERIENCE_READERS` 登记 `app/memory_server/legacy_ingame_cleanup.py`。
   - 同步修订 [Shared experiences...](./shared-experience-memory)（`docs/design/shared-experience-memory.md`）第 2 节（补充 `source="legacy_cleanup"` 取值与 `event_time_approximate` 说明）、第 4 节（除 4 条不调模型的结构化通道与摘要压缩外，登记存量归并作为调模型的第 5 类带键写入方）与查重/接管隔离规则。
   - **当实现 PR 合入仓库时**，在 `docs/design/index.md` 第 25–27 行附近登记本 RFC，并在该 PR 描述中**按实测重报各项 Token 与耗时**及填写完整的「回归报告」章节。

2. **实现 PR 功能与契约测试矩阵**：
   - **候选集与时间界单测**：验证仅命中 `is_legacy_private_entry` 且 `created_at < first_run_cutoff_at`、`judged_ids` 跨轮增量补判、归档与弱归档行均覆盖、严禁触碰 pinned / scoped / persona / reflections。
   - **双通道冲突单测（必配两条）**：① 存量写卡绝不接管正在进行中的同名 `recent_compress` 对话卡；② 30 天内新对话压缩与 `active_catalog` 严格跳过 `source="legacy_cleanup"` 卡片；外加 `user_reaction` 与 `summary` 重合去重测试及 `200` 张活跃卡溢出单测。
   - **写卡原子性、指纹、预热与恢复删卡单测**：先判全量再分块/分组写卡、写出卡后才冷存、行指纹变动跳过、写卡后触发向量预热可进 `hybrid_recall` Top-8、`restore(name)` 后卡片及 `experience_cold/` 分片清零、以新 id 恢复冷存事实并重映射复活被清理退役的 `pending` 反思且停止自动重跑（字节级磁盘一致性由 `backups/legacy-ingame-cleanup-<ts>/` 目录备份承担）。
   - **反思晋升连带影响单测（必配两条）**：部分证据冷存后重算 `current_fact_source_counts` 行为、全部证据被冷存后 `pending` 反思在同一锁事务中确定性退役（不会因计数归零漏过 `awaits_user_signal` 而晋升）。
   - **多语种与同步单测**：全部 8 语种两道门/归并/规则 8 模板非空、无具体游戏名、成对水印完整、无 `\bwork\b` 歧义、无物化称呼，以及 `long_term_sync` `retracted` 往返导入导出验证。
   - **静态守卫全通**：`check_no_temperature.py`、`check_llm_budget.py`、`check_prompt_hygiene.py`、`check_prompt_zh_tw.py`、`check_async_blocking.py`、`check_docs_no_relative_paths.py` 全部返回 0。
