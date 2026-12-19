# 猫娘空闲状态与 Cat Mind 功能说明

## 一、文档定位

本文是猫形态功能的当前总说明，统一描述玩家看到的功能、现有表现链、Cat Mind 状态机、桌面窗口感知、桌面窗口互动和 return 经历链路。它不是历史方案，也不记录逐次实施过程。

[需求和情绪数值表](cat-mind-numeric-redesign.md)记录初值、变化速度、每项交互与动作的增减。[状态机规则](cat-idle-state-machine-rules.md)记录调度、冷却、验证范围和返回提示词。

普通与重力模式的当前开放范围、动作准入、物理会话及跨桌面恢复合同，统一见 [Playground 设计](/design/cat1-playground-drop-design)。两种模式共用既有阶段和行为规则，重力只开放已解决位置、物件与恢复所有权的内容。

## 二、产品目标

用户“请她离开”后，角色模型隐藏，原有回来入口变成可停留、可 hover、可拖拽、可点击回来的猫形象。长时间无有效交互时，系统复用既有 goodbye 链自动进入猫形态，并从清醒逐步过渡到打盹、睡觉。

猫形态不只是定时播放素材。Cat Mind 根据时间、用户互动、聊天窗状态、现有表现结果和自主动作结果维护一组内部需求，再在安全条件内选择少量既有动作。用户叫她回来时，系统最多把最近一段真实、已完成的猫形态经历压缩成结构化摘要，交给模型自然带入本次回归对话。

体验目标：

1. 从不或只有少量交互时，持续平均保持状态机接入前约 3–5 分钟一次的克制生命感，并由评分自然轮换动作。
2. 正常交互要比无/少交互更早出现回应、在一段时间内有更多 started；普通交互档位的差异来自三项需求累积，不把一次 hover 或拖拽直接翻译成固定动作。
3. 悬停、文字和拖动提高互动需求，结合当前体力和饱腹影响回应和活动评分。拖动先按真实路径和时长扣费。CAT1 的文字反馈在体力 25 时最强，体力再下降时逐渐减弱，耗尽时仍能增加互动需求。拖动结束时的增量按剩余体力单独计算。聊天和拖甩都不会补充体力。把毛线球从远处拖到猫旁或反复在猫旁递毛线，则会额外形成权重更明显、但仍短时衰减的玩毛线意图。在 gate 和 runner 可用时，大量交互应明显提前首响；高频输入停止后由动作反馈和自然流恢复普通节奏，毛线意图也会自行衰减。点掉气泡则满足当前回应，不能继续给下一次气泡加分。
4. 猫形态动作必须来自当前真实环境和既有 runner，不能为了显得聪明而虚构能力。
5. 回归对话只叙述可证明的完成经历，不复述事件流水账，也不混入午饭、时段等其他主动问候。

## 三、核心语义

| 概念 | 当前语义 |
|---|---|
| `CAT1` | 清醒猫形态；允许轻声回应、吃零食、小移动、玩毛线 |
| `CAT2` | 打盹猫形态；只允许小憩反馈 |
| `CAT3` | 熟睡猫形态；只允许熟睡反馈 |
| 点击猫 | 仍是“请她回来”，继续走既有 return 链 |
| 自动 idle | 自动触发既有 goodbye，不复制 goodbye 业务逻辑 |
| Cat Mind | 猫形态内部状态、异步调度、动作选择和经历归并 |
| renderer adapter | 唯一可以启动既有动作 runner 的层 |
| 短时意图证据 | 对当前明确互动目的的短暂、会衰减的选择器上下文；不是第六维，也不是动作命令 |
| return episode | 最近一个可信自然段的短结构化概括，不是长期记忆 |

必须保持：

1. `CAT1 / CAT2 / CAT3` 是猫形态视觉分层，不是新的会话状态。
2. return 继续使用现有 `live2d-return-click`、`vrm-return-click`、`mmd-return-click`。
3. 自动 idle 继续派发既有 goodbye 事件，由原链隐藏模型并显示回来入口。
4. 已进入猫形态后，普通鼠标、键盘、滚轮和聊天活动不自动唤醒角色，也不重置 tier。
5. Cat Mind 只在猫形态内运行；debug 是否显示不影响其运行。

## 四、职责边界

### 4.1 输入、状态、动作三层

```text
现有 UI / avatar / desktop 事实
  -> observation
  -> Cat Mind 更新三项需求与最近事件
  -> 下一轮异步 decision
  -> hard gate / tier gate / provider gate / score
  -> DOM-free action request
  -> renderer adapter
  -> 既有 runner
  -> accepted / started / done | failed | cancelled | interrupted
  -> action result observation
  -> 下一轮异步 decision
```

任何 wakeup、observation 或 action result 只排入下一轮判断，不能在旧入口的同步调用栈中立即选择和启动另一个动作。

### 4.2 Cat Mind

Cat Mind 负责：

- 三项需求为饱腹、体力、互动需求，决定动作评分。开心、生气、伤心只影响选用的待机、悬停和行为反应素材。
- 30 秒自主时钟和按真实经过时间结算；
- observation 规范化、去重、分类和有界 recent events；
- 对明确互动目的维护会衰减、会饱和的短时动作意图证据；
- hard gate、tier gate、provider 结果与动作计分；
- pending request、active action、统一节奏分和动作自身软 cooldown；
- 严格动作结果驱动的 return episode 归并；
- return 时生成一次性结构化摘要。

Cat Mind 不写 DOM、不直接播放素材、不直接操作窗口，也不保存到长期记忆。

### 4.3 renderer adapter 与既有 runner

动作 adapter 读取当前 renderer 事实，判断动作是否真的可执行，并把 action request 翻译成既有 runner 调用。runner 仍拥有动画素材、音频、DOM class、目标跟随、取消、恢复和结束时机。

avatar 侧另有只读 observation adapter：它只汇总已有的毛线拖拽阶段、坐标和猫/毛线矩形，生成完整手势事实；不写 journey 状态、不选动作，也不启动 runner。输入适配和动作执行因此仍是两个方向明确、职责分离的边界。

只有 runner 真实进入 `started` 后，Cat Mind 才写 cooldown 并重置共享节奏分。provider dry-run 必须只读；provider 拒绝、adapter 接受后启动失败或终态先于 started 都不得写 cooldown、不得伪造完成反馈或经历。未确认的 request 最多占用 `5s`，已经 accepted 但没有 started 的 request 最多占用 `12s`，超时只释放调度租约并记录协议失败，避免 selector 永久卡住。音频动作只有 `audio.play()` 成功后才能报告 started，不能在仅创建 `Audio` 时提前开始冷却。六个需求评分动作统一使用连续恢复曲线；普通状态使用原节奏底部，只有 active action 被下一次真实拖拽中断时临时加深连续恢复底部，避免没有完成反馈的高需求在随后每次拖拽后连播。它们的 cooldown 不从实际动作分数中扣除，只产生 `0–1` 的独立排序位。有多个合法候选时，更久没执行的动作优先；只有一个动作达到资格时，新鲜 cooldown 也不会阻止它执行。三个形态各自的视觉随机组是明确例外，在 30 秒 tick 上使用固定概率和本组硬 cooldown，不进入需求评分排序。

动作进行中到达的用户 observation 不会丢失，也不会在旧回调内同步连播。Cat Mind 会把同类触发合并为一次 deferred reevaluation，在 runner 终态和表现恢复后异步重新计分。明确毛线意图暂时被 provider 拒绝时，后续既有 walk/stretch 完成可以作为“条件已变化”的唤醒事实；它们仍不是主动候选，也不直接指定玩球。

### 4.4 NEKO-PC

Web 主页面与 NEKO-PC 的 Pet renderer 页面运行同一套页面内 Cat Mind。NEKO-PC 桌面壳（main、preload 和 native bridge）只提供：

- 聊天窗最小化、compact、展开、移动、idle-dock 等 observation；
- 毛线球用户拖拽阶段、矩形和坐标空间等原始桌面事实；
- 跨窗口坐标和可见性同步；
- 毛线球临时隐藏与恢复；
- 桌面窗口命中、遮挡和层级安全。

桌面壳不持有 Cat Mind 运行状态，不维护需求和情绪、短时意图、cooldown、pending/active action 或 return episode，不运行 selector，也不发 action request。它把安全的真实桌面事实提供给 Primary Pet renderer；需要进入 Cat Mind 的事实再由页面 consumer 转换为 observation，其他 renderer 功能可以并列消费对应的通用窗口、坐标与命中能力。窗口移动时可能连续产生桌面事实：`source=desktop-window-sensing` 的正式原生窗口 observation 只进入 recent events 和 debug，不排入 Cat Mind decision，因此不能在 runner 完成后立即串起下一动作；其他来源的同名 observation 保留既有异步判断语义。后续计分、选择、request、Cat Mind runner 结果和 return 摘要仍由 Pet renderer 内的同一条 Cat Mind 链处理。

普通猫形态的桌面窗口感知只在 CAT1 启动 legacy session；普通 CAT2/CAT3 不启动感知。进入 Playground 后使用 gravity session，并在 CAT1、CAT2、CAT3 切换时保留同一会话、窗口 scene 和物理对象。退出 Playground 后按当前阶段恢复普通感知规则；return commit、切换呼吸球、猫容器失败或页面卸载时停止并清理。感知沿用猫形态和 Playground 生命周期。

正式窗口事实是 Primary Pet renderer 的通用能力。页面内唯一 owner 通过只读的 `window.nekoDesktopWindowSensingContext.getCurrent()/subscribe()` 同时服务多个职责不同的 consumer：

- Cat Mind consumer 将事实投影为 CAT1 的 `desktop_occlusion_or_layer_change` observation，只进入 recent events 和 debug 上下文，不排入普通动作 decision；
- 桌面窗口互动协调层在收到正式窗口事实时比较窗口内重力、窗口上沿蹲守和窗口边缘探头；猫身体已经在窗口内部时优先进入重力；
- 门式行走不由 sensing 事件主动启动，只在既有 CAT1 毛线球 journey 的走路帧读取当前窗口事实并判断原路线是否受阻。

因此窗口移动、缩放、切换或失效不能直接修改需求和情绪、唤醒 Cat Mind 动作、启动毛线球 journey 或移动对话框。四个桌面窗口互动接入与其他 CAT1 独立动作相同的统一表现框架：共用动作占用、互斥、拖拽、return、tier/形态切换、playground 接管和 cleanup 规范；差异只在触发输入、私有表现状态和自身周期。它们不是 Cat Mind action，因此不写 Cat Mind 的动作 cooldown 或 return episode。

### 4.5 后端

后端只接收 allowlist 后的短结构化摘要，把枚举映射为服务端持有的自然语言 scene，再走独立的 `cat_greeting_check`。摘要只在本次调用中使用，不写数据库、长期 memory 或角色设定。

## 五、进入、分层与回来

### 5.1 手动进入

用户点击“请她离开”后，原 goodbye 链隐藏当前模型和浮动按钮，显示相应模型的 return-ball，视觉从 `CAT1` 开始。按饱腹、体力、互动需求的顺序，手动进入的初值为 78 / 79.33333 / 22，自动进入为 68 / 76.26583 / 32，详见[数值表 2.2 节](cat-mind-numeric-redesign.md#_2-2-三项需求与初值)。两种入口的情绪初值和后续状态机相同，各自保留回归原因语气。

### 5.2 自动进入与 tier

用户把启动默认形态设为猫时，启动链会以 `startup-default-form` 进入 CAT1，使用自动进入的需求初值和回归原因；它仍复用同一 Cat Mind、goodbye/return 和一次性摘要链，不另建启动专用状态机。

当前发布阈值：

| 阶段 | 累计 idle 时间 |
|---|---:|
| 自动 goodbye / `CAT1` | 10 分钟 |
| `CAT2` | 15 分钟 |
| `CAT3` | 18 分钟 |

教程或接管态、录音或语音会话、运行中的任务、聊天 grace window、核心 UI 未就绪等会阻断自动 goodbye。阻断解除后重新经过完整 idle window，不立即进入猫形态。

切入 CAT2 和 CAT3 时体力分别最多保留 57.65 和 40.6，随后按阶段结算时间和动作反馈。拖拽降级不会赠送体力，切换模式不重置需求或情绪。

### 5.3 点击回来

点击与拖拽通过位移阈值区分。点击回来时先取消 hover、拖拽和当前 CAT1 子动作，再派发当前模型的既有 return 事件。原链恢复模型、聊天区和浮动按钮；Cat Mind 同时冻结本轮摘要并清空运行态。

摘要只属于这一次 return：前端消费者读取后立即清除。无 socket、发送失败、短时静默或重复 return 都不能把旧摘要留给下一次。

## 六、Observation

### 6.1 时间

自主时钟每 30 秒产生一次 cat_elapsed，按真实经过时间结算，跨阶段分段计算。隐藏或失去稳定支撑时不恢复体力，重新可见也不补发离散动作。

普通和重力模式下，CAT1 安稳待机时体力低于 12 才有额外恢复。只算待机，体力高于约 7.9 时仍会下降，低于该值才会回升。这个过程不触发睡眠，也不切换形态。进食和活动的体力变化另算。

`inactive_elapsed` 和 `since_last_action` 可作为判断触发事实，但不另造额外需求字段。

### 6.2 用户互动

有效悬停按 1.5 秒窗口合并。本地猫聊天按接收请求去重，不读取文字内容。悬停、文字和拖动提高互动需求，戳破气泡在 CAT1 满足当前互动需求的 28%，在 CAT2／CAT3 满足 21.3%。自动声音即使复用了悬停素材也不计为用户悬停。

普通和重力共用拖动结算。按下只登记手势，确认真实移动时计一次开始反馈，快速拖甩至多一次，结束或取消只结算一次。未移动就松开不改变三项需求。真实拖猫保留原有路径成本和互动需求剂量。取消拿球不奖惩。正式玩球与局部玩球按同一活动身份去重，首次合法终态生效。

它们不直接启动吃、回应、玩球或移动，也没有“进入高互动模式”的特判。普通 hover、本地文字、拖拽和 rapid drag 不生成动作意图，只通过已有三项需求进入统一评分；有界需求贡献、共享节奏和可选短时意图共同决定动作资格，cooldown 只在已经达到资格的候选之间调整顺序。因此高互动可以更密，但不能随 observation 数量线性连发，也不能绕过 hard gate 和 provider。本地文字本身不生成 return episode；之后严格完成的既有动作仍按原规则进入一次性 summary，并继续服从统一的 180 秒回归问候门槛。

CAT1 本地文字另有固定 `5%` 的哈气回复彩蛋。它不是 observation 到动作的映射，也不进入 selector；回复执行时只通过哈气专用的窄表现入口请求既有独立伸懒腰 runner。runner 仍执行 CAT1、可见性、贴边、拖拽、return、transition、playground 和其他动作等全部限制，拒绝时回退普通猫叫。runner 确认启动后，同一次回复显示哈气文字和专用对话表情包，并播放服从猫形态音频开关的本地哈气音效；音效播放失败不撤销已经启动的视觉表现。该条文字仍只结算原有一次互动反馈，彩蛋不另写 cooldown、严格 action result、return episode 或 near-chat 伸展完成 observation。

### 6.3 毛线意图与物理活动事实

用户主动把毛线球从远处拖到猫旁，是较强的“想让猫玩球”证据；已经在猫旁仍有明显路径的递球是较弱证据，反复递球通过饱和合并逐步增强。avatar 的只读 observation adapter 统一接收桌面、自带毛线球、Wayland 和嵌入式 minimized chat 的拖拽阶段，在完整拖拽结束、既有 journey 完成几何同步后才发送一条结构化事实。正常路径等待双 RAF；后台页面暂停 RAF 时由带序列保护的短 fallback 释放 settling。拖拽 active 和紧随其后的 settling 都是 hard gate，原始 move 帧不会直接制造动作请求，也不能永久锁住选择器。

毛线意图只影响 `cat1_play_yarn` 的短时分数，并在保鲜期后持续衰减。它不是额外需求字段，不修改三项需求，不把毛线 observation 翻译成 runner 调用，也不能越过 near-chat、毛线可隐藏或其他 provider 硬条件。它足以明显提高玩球的资格分；刚真实启动过的玩球会留下较高 cooldown 排序位，在还有其他合法候选时优先让位，但不会因此失去已经达到的动作资格。provider reject 和 `accepted` 都保留证据；对应 Cat Mind runner 真实 `started`，或既有 journey 局部玩球真实 `done`，才消费。

猫自身的真实位移则作为物理活动事实结算。return-ball 拖拽、既有 walk、compact 上缘落位和自主 small move 在完成或取消终态报告非空稳定 `activityId`、实际路径和持续时间；按[真实活动成本](cat-mind-numeric-redesign.md)第 2.4 节折算。满负荷移动在 CAT1 消耗 4 点饱腹和 4.7214 点体力，在 CAT2／CAT3 消耗 3.9 点饱腹和 2.09 点体力。小移动和玩球都在完成时满足部分互动需求，取消只按实际路径或已播放比例结算体力和饱腹。同一个 `activityId` 只结算一次，start、move、rapid 等中间事件不重复收费；取消只结算已经发生的路程，不领取成功到达或动作完成反馈。没有稳定 ID 或没有实际正路径就不结算。物理负荷描述“猫实际动了多少”，短时意图描述“用户此刻想让她做什么”，两者不能混为一个状态。

快速甩动按扣除路径后的体力判定，体力不足优先于打断玩球。抛掷松手、飞行和滑行不重复收取路径成本。重力模式中只按猫实际承受的冲击结算情绪，自动入场下落至首次落稳免计。玩球和伸展按实际播放比例收费，完整玩球才有完成反馈。

### 6.4 聊天窗和桌面

聊天窗最小化可见、移动较远、compact 表面、idle-dock、重新展开和桌面层级变化都只是环境 observation。它们为 provider、near/far 和安全判断提供事实，不直接给三项需求加分。Native IPC、BroadcastChannel 和本地 UI 可能重复送达同一状态；Cat Mind 按最小化状态和矩形去重，同一状态、同一 rect 的心跳不重复记录或制造判断机会。

外部桌面窗口事实与聊天窗事实不是同一个对象。前者来自 N.E.K.O-PC 对原生窗口的识别：普通 CAT1 使用 legacy rect，从 CAT1 进入的 Playground 会话在三个阶段中持续使用 gravity scene 为重力提供几何；后者是 N.E.K.O 自己的聊天窗、compact surface 或毛线球状态。自身可见 UI 可提供碰撞区域，但不能因此启动对话框动作，也不能反向唤醒或恢复对话框 journey。外部桌面窗口 observation 仅在普通 CAT1 保留于 Cat Mind recent events 中供诊断，且 `source=desktop-window-sensing` 时明确不触发普通 decision；gravity scene 不进入 Cat Mind。

### 6.5 既有表现结果

走到聊天球旁、journey 请求的伸懒腰结束、compact 上缘落位/掉落、拖拽后边缘探头等是已有表现的结果。它们可以反馈三项需求，但不是 selector 主动候选。

### 6.6 自主动作结果

只有与当前 `actionId + requestId + runId` 匹配的 adapter/runner 结果才能结束 active action。`done` 回写动作完成反馈；`cancelled / failed / interrupted` 按各自语义处理。公开 observation 不能冒充严格动作结果写入 return episode。

## 七、选择器与动作池

每轮按以下顺序判断：

1. Hard Gate：return、猫拖拽准备/进行、毛线拖拽 active/settling、CAT1 贴边半隐藏、tier transition、其他独立动作、不可见 return-ball、无效猫运行态、聊天窗拖拽等情况输出 `quiet`。
2. Tier Gate：只保留当前 tier 合法动作。
3. Provider Gate：adapter 根据实时 renderer/DOM/目标条件确认可执行性。
4. 统一评分：每个动作先计算“需求基础分－自身阈值”的需求余量，再加距上次真实 started 连续恢复的共享节奏分和该动作当前的短时意图贡献，形成基础资格分；需求和意图都使用有界曲线。
5. cooldown 不改动作分数或资格。通过资格的候选先按独立 cooldown 排序位从小到大排列，再按资格分从大到小排列；两者都相同时按固定顺序选择。cooldown 不能单独产生 `stay_idle`。

这套评分覆盖 CAT1/CAT2/CAT3 的全部动作。它没有动作配额、连续两次硬禁止、气泡硬冷却或“到 5 分钟强行选一个动作”；一两次重复和高互动时更快回应都必须从同一套分数自然产生。

当前主动动作池：

| tier | 动作 | 既有 runner 语义 | 主要 provider 条件 |
|---|---|---|---|
| CAT1 | `cat1_social_ping` | 轻声/环境回应与气泡 | 可见、音频可播放、无表现锁 |
| CAT1 | `cat1_eat_snack` | 吃零食 | eat runner 可用 |
| CAT1 | `cat1_small_move` | 普通模式按聊天窗形态单猫/成对移动；重力模式按物理支撑单猫/成对移动 | 普通：journey settled、对应 surface 可用、有空间；重力：[安全支撑与位移准入](/design/cat1-playground-drop-design#自主位移、走球与玩球) |
| CAT1 | `cat1_play_yarn` | 玩毛线球 | 普通：已在聊天球附近、毛线球可隐藏/恢复；重力：[当前物理球与路径准入](/design/cat1-playground-drop-design#自主位移、走球与玩球) |
| CAT1 | `cat1_idle_random` | 八个独立动作的统一随机入口 | CAT1 自主 tick、5 分钟硬 cooldown、八份动画和 OIIA 音频资源均可用 |
| CAT2 | `cat2_nap_feedback` | 小憩声音/气泡反馈 | 睡眠反馈 runner 可用 |
| CAT2 | `cat2_idle_random` | CAT2 turn/back 独立视觉动作组 | CAT2 自主 tick、1 分钟硬 cooldown、两份资源均可用 |
| CAT3 | `cat3_sleep_feedback` | 熟睡声音/气泡反馈 | 睡眠反馈 runner 可用 |
| CAT3 | `cat3_idle_random` | CAT3 turn/back 独立视觉动作组 | CAT3 自主 tick、5 分钟硬 cooldown、三份资源均可用 |

以下不是主动候选：drag、hover、return、tier demotion、除 `happy / touch / laugh / love1 / wagging / banana / ninjutsu / oiia` 统一随机组外的 8.3.1 至 8.3.5 CAT1 独立动作、walk-to-chat、compact top edge、mirror、chat idle-dock、屏幕边缘探头、四个桌面窗口互动，以及原 journey 到达聊天球后的局部尾动作。各形态的视觉随机成员不各自注册候选，只由本形态的单一随机动作占用一次调度机会。伤心素材只在本次实际冲击后且猫落稳时显示一轮，不占用新的调度机会。

普通模式下，Cat Mind 不主动 walk-to-chat。玩毛线要求已经 settled near-chat；小移动不借此接近聊天球，但会沿用既有两种 runner 形态：最小化聊天球 near-chat 时移动猫与球，聊天窗已展开或 compact surface 可用时只移动猫。没有对应 surface 或表现条件不满足时，provider 拒绝动作。重力模式的小移动不要求聊天窗 surface，走球与玩球使用当前物理对象和支撑条件，具体见 [8.4 自主小移动、吃零食与玩球](#_8-4-自主小移动、吃零食与玩球)。

## 八、现有表现功能

### 8.1 基础动画、hover 与思考气泡

每个 tier 有默认、hover/click 和拖拽素材。hover 离开后等待当前动画一轮播完再恢复，tier 或动作切换会清理旧 token 和 timer。

CAT1 待机时，三种情绪共用同一套悬停事件。开始新一轮时，生气、伤心有对应悬停图就直接使用。开心、缺图或加载失败时，鼠标移入才在普通悬停动画、摇尾 1 和摇尾 2 中各以 `1/3` 概率选一份。自动叫声复用悬停表现时同样优先使用对应情绪图，回退时只用普通悬停图，不计用户互动。首轮未播完时重新移入或遇到自动叫声，沿用已选动画和原起始时间。鼠标停留可继续循环，移出时仅补完首轮剩余时间，首轮已结束就直接恢复。走路时移入仍播放走路互动。

思考气泡由音频真实开始后临时显示。CAT1 使用普通内容气泡；CAT2 有 `1/3`、CAT3 有 `2/3` 概率改用睡眠 ZZZ。普通气泡显示 `5s`；ZZZ 跟随本次实际音频剩余时长，无法取得时使用 `8s` fallback。活动气泡有独立点击命中，点击播放 `540ms` pop 并产生 observation，同一次点击在 `800ms` 内去重，不触发 return 或拖拽。气泡在拖拽 pending/进行、tier 切换、walk、stretch、play、eat、hover 暂停等冲突阶段隐藏。

三个形态的普通气泡和 ZZZ 共用同一戳破周期。开始时关联声音随动画淡出，`540ms` 收尾时关闭气泡并停掉仍在播放的声音。声音若先自然结束，动画仍播满本轮。CAT1 的玩具老鼠和小鱼饼干在收尾后按现有门禁分别接上抓鼠或吃零食，进食沿用三套等概率动画和原声音。CAT1 的猫薄荷袋同样在收尾后接上猫薄荷 1 或猫薄荷 2，每次等概率选择一个。CAT2/CAT3 图案和 ZZZ 收尾后即结束。拖拽、tier 切换、return 等既有清理入口可取消本次收尾及后续动作。

### 8.2 拖拽与边缘反馈

长按进入拖拽准备，真实移动后才进入拖拽。仅 pointer-down/pending 不取消正在运行的子动作或 journey；确认发生真实位移后，才以统一的 `return-ball-drag-active` 原因中断互斥 runner、journey 和音频，避免轻点或长按误伤正在发生的回应。结束后按真实结果恢复或取消。拖拽 CAT3 第一次仍保持 CAT3，第二次降为 CAT2；拖拽 CAT2 一次降为 CAT1；CAT1 不降级。CAT3 降到 CAT2 后把推进时钟重放到累计 `15m`，再过 `3m` 才回 CAT3；CAT2 降到 CAT1 后重放到累计 `10m`，再过 `5m` 才回 CAT2。拖拽不刷新用户 idle 基线。

CAT1 同一次按住拖拽中，约 `1100ms` 内至少 6 次有效方向反转、夹角至少约 `90°` 且整段平均速度约 `800px/s` 时，进入约 `5s` 的快速甩动反馈；它只改变本次拖拽表现和三项需求 observation。CAT1 松手靠近屏幕边缘时可以进入半隐藏/角落表现；该表现是 hard gate，直到再次拖出、切 tier 或 return cleanup 前不启动自主动作。

CAT1 拖拽结束后如果进入屏幕边缘探头/半隐藏状态，renderer 会报告 `edgePeekActive`，Cat Mind 保持 `quiet`，provider 也会二次拒绝 CAT1 动作。下一次拖拽开始、退出 CAT1 或 return cleanup 清除边缘状态后才恢复判断；CAT2/CAT3 不受 CAT1 边缘 class 误锁。

#### CAT1 交互哈气

猫已生气又被甩动或被打断走球／玩球，或 5 秒内被连续拖动、右键合计 6 次，会哈气一轮。触发的右键立即替换上一次右键表现。正常松手后恢复，重力下等猫落稳。详细边界见[交互规则第 3.3 节](cat-idle-state-machine-rules.md#33-聊天窗和既有表现)。

交互哈气与开心、抚摸、挥手同级，共用独立视觉动作的注册表、播放位置、互斥检查、打断和恢复流程。右键和行为结束后的反应都通过 `window.NekoCatIdlePresentation.requestCat1Hiss` 请求播放。

| 调用场景 | 传给动作的参数 | 处理方式 |
| --- | --- | --- |
| 猫本体右键达到条件 | `{ button, interaction: 'contextmenu' }` | 检查通过后立即替换同一只猫上一次右键随机表现，本次不再抽取 |
| 拖猫或玩球打断后达到条件 | `{ button, interaction: 'recovery' }` | 在原恢复节点尝试一次，重力模式等猫落稳。不能替换正在播放的右键动作 |
| 手动预览 | 无参数 | 服从普通动作的互斥检查，不清空打扰次数，不启动冷却 |

两套外观的 `action.cat1.hiss` 共用专用动画 `cat-idle-cat1-hiss.webp`（162 帧，6.75 秒），只播一轮，首帧播放 `cat1.hiss`，音量 0.12，服从猫形态静音。支持逐帧解码时，按每帧最下方的非透明像素对齐 CAT1 待机底边，画面和点击区域一起移动。交互触发从实际播放开始冷却 90 秒。它与聊天哈气彩蛋分开，没有聊天文字、贴图或伸展体力消耗。

### 8.3 走向最小化聊天球

CAT1 与聊天球距离达到当前代码的进入阈值 `180px` 后，既有 journey 可以等待后走向聊天球；停止阈值当前为 `14px`，基础速度约 `82px/s`。目标移动时沿用既有追踪和加速规则。

到达后仍由 journey 做一次局部结果选择：`25%` 请求局部玩球，否则请求独立的伸懒腰 runner。journey 只负责选择和接收终态；伸懒腰自身的素材、计时、互斥、取消、恢复和结束回调由独立 runner 管理，不作为 journey 子状态。两种结果都不进入 selector，不写 Cat Mind cooldown，也不写严格 return episode。局部玩球真实完成时可以结算与玩球相同的完成反馈，并视为已经满足尚未消费的毛线邀请；取消则不领取完成反馈，也不消费邀请。由 journey 请求的伸懒腰只有真实完成时才产生既有表现反馈，取消不冒充完成。selector 的 `cat1_play_yarn` 是另一条受评分和 near-chat provider 约束的自主请求。

同一个独立伸懒腰 runner 也可由 CAT1 本地回复的 `5%` 哈气彩蛋请求。该入口不要求 near-chat；因此它的完成不冒充 journey 的 `cat1_stretch_done_near_chat`，本次互动数值已经由对应的 `cat_local_text_received` 结算。runner 拒绝时只回退普通猫叫；确认启动后，专用音效附着在本次伸懒腰状态上，随既有结束、中断和全局猫形态音频关闭链清理。哈气文字和表情包是本次猫形态对话的消息，保留到当前猫形态聊天周期结束，不随短动作提前移除。

这些距离同时受 GIF 透明边、目标矩形和视觉停止点影响。修改前必须重新以当前代码、静态测试和真实桌面画面共同确认，不能只改文档数值。

### 8.3.1 CAT1 独立开心动作

CAT1 注册一个视觉-only 的独立开心 runner：`window.NekoCatIdlePresentation.requestCat1Happy()`。它使用 `action.cat1.happy`，播放素材的一整轮约 `4.04s` 后恢复原 art 和暂停前的 journey；进入和正常结束都直接换源，不走通用 `820ms` 模糊/缩放过渡，避免重启 GIF 或破坏首尾姿态衔接。它不绑定声音；显式 API 本身不进入 Cat Mind selector、数值反馈、cooldown 或 return episode，但它是 8.3.3 所述 `cat1_idle_random` 的表现成员之一。它与吃、玩、伸懒腰、桌面表现和 Playground 共用 independent-action 互斥及 return、真实拖拽、tier/形态退出、容器移除清理。

### 8.3.2 CAT1 独立接触与 cosplay 动作

CAT1 另注册两个视觉-only 独立 runner：`window.NekoCatIdlePresentation.requestCat1Touch()` 使用 `action.cat1.touch`，表现猫主动伸爪接触；`window.NekoCatIdlePresentation.requestCat1Cosplay1()` 使用 `action.cat1.cosplay_1`，表现第一套 cosplay。两者分别完整播放素材一轮约 `6.04s` 和 `4.04s`，随后恢复原 art 和暂停前的 journey。素材自身虽然声明无限循环，但 runner 以核验出的单轮时长主动结束；首尾都回到 CAT1 基准坐姿，因此进入和正常结束直接换源，不走通用 `820ms` 过渡。`touch` 同时由 8.3.3 的统一随机入口调度，`cosplay1` 仍只保留显式 presentation API。

这两个模块都保留显式 presentation API；`touch` 的正式自动入口是 8.3.3 所述统一随机组，`cosplay 1` 只额外保留临时右键验收入口，两者都不绑定键盘或本地文字。它们与开心动作共享视觉动作占用和统一清理机制，但各自保留独立资源槽位、能力名、公开 API 和终态原因；同一时间只能运行一个，并继续服从 CAT1、可见性、拖拽、return、tier/形态切换、桌面表现、其他独立动作与 Playground 的门禁。调用被拒绝或动作取消都不冒充完成，也不生成 observation、数值反馈、cooldown、严格 action result 或 return episode。

### 8.3.3 CAT1 其余视觉-only 独立动作

`action` 目录中其余 13 份素材各自注册为独立 CAT1 profile。表中时长是动画单轮时长；素材自身声明无限循环，runner 到时主动恢复原 art 和暂停前的 journey。CAT1 动作素材使用保持原画布、原 Alpha 和原显示时间轴的 Q90 animated WebP；runner 从注册表读取已核验时长，不把 WebP 误交给 GIF 二进制解析器。

| 表现 | 资源 | slot | capability | presentation API | 单轮 | layout |
|---|---|---|---|---|---:|---|
| 变换 | `cat-idle-cat1-change.webp` | `action.cat1.change` | `cat1_change` | `requestCat1Change()` | `6.04s` | `normal` |
| cosplay 2 | `cat-idle-cat1-cos-2.webp` | `action.cat1.cosplay_2` | `cat1_cosplay_2` | `requestCat1Cosplay2()` | `6.04s` | `normal` |
| 进食变体 2 | `cat-idle-cat1-eat-2.webp` | `action.cat1.eat_2` | `cat1_eat_2` | `requestCat1Eat2()` | `5.04s` | `normal` |
| 进食变体 3 | `cat-idle-cat1-eat-3.webp` | `action.cat1.eat_3` | `cat1_eat_3` | `requestCat1Eat3()` | `4.04s` | `normal` |
| 大笑 | `cat-idle-cat1-laugh.webp` | `action.cat1.laugh` | `cat1_laugh` | `requestCat1Laugh()` | `4.04s` | `normal` |
| 舞狮 | `cat-idle-cat1-lion_dance.webp` | `action.cat1.lion_dance` | `cat1_lion_dance` | `requestCat1LionDance()` | `4.04s` | `tall-bottom` |
| 爱心 1 | `cat-idle-cat1-love-1.webp` | `action.cat1.love_1` | `cat1_love_1` | `requestCat1Love1()` | `4.04s` | `normal` |
| mouse | `cat-idle-cat1-mouse.webp` | `action.cat1.mouse` | `cat1_mouse` | `requestCat1Mouse()` | `5.04s` | `wide-centered` |
| 挥手 | `cat-idle-cat1-wave.webp` | `action.cat1.wave` | `cat1_wave` | `requestCat1Wave()` | `4.04s` | `normal` |
| 伤心 | `cat-idle-cat1-sad-1.webp` | `action.cat1.sad` | `cat1_sad` | `requestCat1Sad()` | `4.04s` | `normal` |
| 害怕 | `cat-idle-cat1-scared.webp` | `action.cat1.scared` | `cat1_scared` | `requestCat1Scared()` | `4.04s` | `normal` |
| 抚摸 | `cat-idle-cat1-stroke.webp` | `action.cat1.stroke` | `cat1_stroke` | `requestCat1Stroke()` | `7.98s` | `normal` |
| 摇尾 | `cat-idle-cat1-wagging.webp` | `action.cat1.wagging` | `cat1_wagging` | `requestCat1Wagging()` | `4.04s` | `normal` |

这些 profile 保留各自的显式 API；直接调用仍是无声音、无数值变化、无 cooldown 的视觉-only 表现。`eat 2`、`eat 3` 的素材另作为正式自主吃零食的两个表现变体，但其独立 API 不冒充一次业务 eat。当前 CAT1 右键人工验收入口已移除 `scared`，未触发交互哈气时独立加权随机：`stroke` 为 `50%`，cosplay 1、change、cosplay 2、lion dance、wave 各为 `10%`；不保留顺序、完成下标或上一次抽取结果。气泡、呼吸球和非右键不触发该入口。其余文件名中的 `play` 等字样只描述素材，不复用自主动作的声音、需求和情绪、cooldown 和 episode。静态素材核验表明它们的首尾都回到 CAT1 基准坐姿，因此进入和正常结束均直接换源。

CAT2/CAT3 的猫本体右键使用独立人工入口：不参与 CAT1 加权随机，而是固定触发原第 6 项 `scared`，并把自动视觉 tier 的推进基准正式重放到 CAT1 的累计 `10m`。旧睡眠 art 通过已有 `820ms` 双图层 tier transition 直接渐变到 scared；渐变完成并从首帧重新载入后，才开始计算 scared 的完整 `4.04s` 单轮，结束后利用对齐尾帧直接恢复 CAT1 idle。后续仍按标准在 CAT1 停留 `5m` 再进入 CAT2，不会在下一 tick 被旧的全局空闲时长立即推回 CAT2/CAT3。气泡或呼吸球上的右键不触发此入口。

CAT1 正式随机入口只注册一个 `cat1_idle_random` 动作，不把八个 profile 分别变成候选。每个没有合并用户输入的 CAT1 30 秒自主 tick，在全局硬门通过后先检查 5 分钟硬 cooldown 和本组资源能力；可用时以 `20%` 概率争夺本轮唯一动作槽。命中后不再运行本轮原有评分候选，未命中才交给原 Cat Mind 评分，因此它会真实参与调度而不是等待所有旧动作失败。统一入口随后在 `happy / touch / laugh / love1 / wagging / banana / ninjutsu / oiia` 中各以 `1/8` 选一次并锁定到终态；单个成员在一个合格 tick 的无条件概率为 `2.5%`。硬 cooldown 只从严格 `started` 开始，期间不做 provider 检查、不消耗随机数；done/cancelled/interrupted 不修改需求和情绪、短时意图或 return episode。

CAT2/CAT3 在同一 Cat Mind 自主 tick 和动作槽中分别使用 `cat2_idle_random`、`cat3_idle_random`；当前 tier 以外的随机组不参与候选。两组也只在无合并用户输入的 `cat_elapsed`、全局硬门与本组资源能力通过后掷一次 `20%`，命中则先占用本轮动作槽，未命中仍由原有 `cat2_nap_feedback` / `cat3_sleep_feedback` 需求评分决定是否反馈。CAT2 视觉组从严格 `started` 起硬 cooldown `1m`，CAT3 为 `5m`；两组各自冷却，不改变原睡眠反馈的 `10m/12m` 软 cooldown、评分公式或音频门禁。CAT2 组内 `turn_1` 为 `80%`、`back1_1` 为 `20%`；CAT3 组内 `turn_2` 为 `80%`、两个 back 各为 `10%`。视觉-only runner 不要求音频开启，直接 presentation API 不写 Cat Mind cooldown；严格终态只关闭本次生命周期，不结算睡眠反馈三项需求或 return episode。turn 播完恢复本形态，back 仅在完整播完且正式降级成功后回到 CAT1；取消或 tier/return 中断不伪报完成。

CAT2/CAT3 视觉动作在素材加载成功后才开始计算完整单轮；加载失败或等待超过 `5s` 时取消本次动作并恢复当前形态待机图，不执行 back 降级，也不报告 `done`。

开心就是平常，只随交互和动作反馈增减。生气或伤心达到 20 且不低于开心时，取较高的一项，同分优先生气。按最后一次负面反馈后的强度，轻、中、重分别在 1.5、3、6 分钟后自然恢复。安抚沿用原进度，可提前恢复。详见[数值规则第 3 章](cat-mind-numeric-redesign.md)。

普通模式在手势结束时判断，重力模式等猫落稳、形变结束后判断。只有本次行为造成的情绪仍胜出，才在 CAT1 空闲时显示一轮。伤心按 20／40／70 三档显示 sad／sad_2／cry。生气没有额外的单轮反应。加载失败或姿态不兼容时保留原画面。新动作随时接管，随机组照常播放原素材。等待 13 分钟不触发伤心，保留显式验收 API。

CAT1 空闲时按当前情绪显示待机动画。伤心和生气时，鼠标移入显示对应的悬停图。生气悬停只换图，不触发哈气动作、音效或冷却。移出收尾时按当时的情绪恢复待机。伤心三档反应结束后也按这个规则恢复，不重复点播反应。自然恢复或安抚回到开心时，正在循环的待机图会更新，其他动作照常播完。CAT2／CAT3 的选图保持原样。

`mouse` 是 `896×512` 画布：主猫放入 `175%` 宽图盒后直接复用 return button 既有的 flex 水平居中，不能再叠加 `left:-37.5%`；只有非 flex 的 compact mirror 显式使用该偏移。`lion_dance` 是 `512×704` 画布：主猫使用 `137.5%` 高图盒和 `align-self:flex-end` 底对齐，compact mirror 才使用 `top:-37.5%`。两种 layout 都是为了让首尾猫体与普通 CAT1 位置一致，不能退化为普通 `100% object-fit:contain`。`stroke` 在安装前用同一固定平移对齐了默认 CAT1 的首尾可见形象，无需运行时特殊 layout；其余 11 份素材同样使用标准 `512×512 / normal` 布局。

### 8.3.4 CAT1 OIIA 独立动作

`window.NekoCatIdlePresentation.requestCat1Oiia()` 是 OIIA 的显式入口，也可通过 CAT1 自动随机池触发。动画 WebP 成功载入后连续播放三轮，每轮 `1.96s`，合计 `5.88s`。每轮首帧静止 `510ms` 期间预载音乐，开始旋转时播放一次 `1.40s` 的 WAV。音乐服从猫形态音频开关；静音或播放失败时，动画仍可播完。正常结束恢复待机表现，拖拽、返回、切换形态等既有清理入口同时终止动画和音乐。自动抽中时，由 `cat1_idle_random` 记录共享 cooldown；直接调用只播放动作和配乐。

OIIA 使用 `512×512` 画布。首尾为默认 CAT1 待机姿势，分别停留 `510ms` 和 `50ms`，合计约占整轮 `29%`。中间保留原来的 `40` 帧旋转画面及其逐帧时长，共 `1.40s`。

### 8.3.5 CAT1 独立 WebP 动作

表中的动画 WebP 各自在 `window.NekoCatIdlePresentation` 下有独立入口。素材加载成功后按注册表时长播放一轮，共用 CAT1 独立动作的互斥、中断和恢复。香蕉与忍术沿用抓鼠的宽画布居中布局，其余使用方形画布。这组动作仅播放动画。

| 素材 | 显式入口 | 单轮时长 | 布局 |
| --- | --- | ---: | --- |
| `cat-idle-cat1-banana.webp` | `requestCat1Banana()` | 5.04 秒 | `wide-centered` |
| `cat-idle-cat1-catnip-1.webp` | `requestCat1Catnip1()` | 6.04 秒 | `normal` |
| `cat-idle-cat1-catnip-2.webp` | `requestCat1Catnip2()` | 6.04 秒 | `normal` |
| `cat-idle-cat1-sad-2.webp` | `requestCat1Sad2()` | 6.04 秒 | `normal` |
| `cat-idle-cat1-sad-3.webp` | `requestCat1Cry()` | 5.04 秒 | `normal` |
| `cat-idle-cat1-ninjutsu.webp` | `requestCat1Ninjutsu()` | 6.04 秒 | `wide-centered` |
| `cat-idle-cat1-wag-1.webp` | `requestCat1Wag1()` | 5.04 秒 | `normal` |
| `cat-idle-cat1-wag-2.webp` | `requestCat1Wag2()` | 5.04 秒 | `normal` |

### 8.4 自主小移动、吃零食与玩球

普通模式的小移动复用既有 runner：最小化聊天球处于 settled near-chat 时让猫与聊天球一起短距离移动；聊天窗已展开或 compact surface 可用而没有最小化目标时，只让猫在可用空间内小幅移动。上述两种小移动计划都不接管 walk-to-chat。小移动和既有 walk 在真实终态上报路径、持续时间与稳定 `activityId`，由 Cat Mind 一次性结算物理负荷。吃零食沿用原 runner 的声音、需求和情绪、cooldown 与恢复语义，但每次成功启动只随机一次，在原 eat、eat 2、eat 3 三份素材间各以 `1/3` 概率选定并固定到结束；所选动画的实际单轮时长与声音都结束后才完成动作。玩球继续复用既有动画/音频 runner。两者动作互斥，并在结束、取消、拖拽、tier change 和 return 时恢复临时 DOM/窗口状态。

重力中的 CAT1 小移动通过当前物理 owner 判断支撑和安全水平空间，没有合适球时保留 solo，不要求聊天窗已展开或存在 compact surface；近球且双方可控时共同移动。走球和玩球只接受当前会话同一代真实物理球、相同支撑高度及可达水平路径，首帧、暂停、取消和归还遵守 [Playground 合同](/design/cat1-playground-drop-design#自主位移、走球与玩球)。

普通模式玩球开始时可临时隐藏网页或桌面最小化毛线球，结束后只撤销本动作的临时隐藏，不改变聊天窗原本 minimized/compact/bounds 状态。重力玩球只临时隐藏并暂停同一物理球，完成或取消后归还，不移除 body、不展开聊天。

### 8.5 compact 上缘、mirror 与 idle-dock

本节为普通模式的现有表现；重力会话不开放这些行为。旧 dock 在重力接管时只让出所有权，不恢复旧位置或展开聊天，退出重力后也不自动续跑旧任务。

CAT1 可由既有表现链贴到 compact 聊天框上缘，并随聊天窗移动；跟随距离上限为 `200px`，与上缘视觉重叠 `28px`，左右安全 padding 为 `12px`，脱离后需回到 `100px` 内才重新武装。连续 3 次快速移动才触发掉落：速度超过 `1100px/s`，或单步超过 `210px` 且间隔不超过 `240ms`；掉落 `52px / 360ms`，cooldown `900ms`。跨 surface 时 mirror 负责呈现，原 return art 隐藏，避免双猫。

CAT2/CAT3 的 idle-dock 与桌面侧窗口落位保持原职责。Web 端若聊天框未最小化，先调用原最小化，再停到猫左侧；退出时恢复原位置，只在本次 dock 主动最小化时重新展开。Electron `/chat` 保存进入前 surface、bounds、折叠状态，完成折叠后落位；失败回滚，退出时也只展开由 dock 触发的折叠。拖拽降级要求保留当前落点时，不恢复旧 bounds。`/chat_full` 与 legacy-full 是独立隔离窗口，不参与 idle-dock。

compact、mirror 与 idle-dock 都不是 Cat Mind 主动动作，也不允许 Cat Mind 直接移动桌面窗口。

### 8.6 桌面窗口感知、共享重力与 CAT1 独立动作

#### 感知链与平台边界

桌面窗口感知只存在于 N.E.K.O-PC Primary Pet。当前正式 reader 支持 macOS 与 Windows，Linux 不在支持列表；普通 Web 没有 bridge 时，页面 owner、重力和三个窗口动作都直接退化为不存在，不增加轮询或模拟窗口。

唯一数据链如下：

```text
N.E.K.O-PC main（legacy 约 200ms；Playground gravity 约 16ms 投影，原生列表仍缓存）
  -> IPC / preload bridge
  -> app-desktop-window-sensing.js（唯一 session owner）
  -> nekoDesktopWindowSensingContext（只读 current + subscribe）
       -> legacy CAT1 observation consumer（普通猫，仅旧 rect）
       -> Playground gravity（仅 active 时接收完整 scene）
       -> desktop-window selector（上沿蹲守 / 边缘探头）
       -> door walk（只由既有毛线球 walk 查询 current）
```

配套 PC sensing 使用白名单 session mode：默认 `legacy`，只读旧 active-window rect；只有 Playground active 才使用 `gravity`，每 16ms 做本地 scene 投影，原生枚举仍按缓存周期执行。结果统一带 `sessionId`，退出 Playground、退出猫形态、goodbye 清理或页面卸载时 owner 先清共享结果再停止 session，旧 session 和迟到回调不能重新写入，新 session 也不复用旧原生缓存。普通 CAT2/CAT3 不启动 sensing；已进入 Playground 的 CAT2/CAT3 延续同一 gravity session。重力 scene 不进入 Cat Mind observation。

gravity session 的首次原生读取与旧 session 串行时，PC 端只返回带 `sessionId` 的 `pending/busy` 结果并等待真实读取完成，不把空缓存投影成 `no-window`。页面 owner 对这类暂态结果不清理明确的手动拖拽准入；真实 `no-window` 只允许仍在进行的拖动等待，释放后的失败请求必须结束，不能在未来窗口出现时自动重放。这样窗口读取周期与交互手势周期解耦，不因一次异步竞争丢失拖入窗口，也不会把旧手势泄漏到下一次窗口出现。

Electron 正式入口按上述节奏枚举全部可见窗口，保留从前到后的顺序，并筛选与模型所在屏幕相交的矩形，排除屏幕外的最小化窗口和桌面壁纸。`rect` 继续供原窗口演出使用；`windows` 为重力提供完整场景，每项包含会话内稳定的 `key`、`kind: external/app` 和 DIP `rect`，并可带有 `collisionOnly: true`。该标志仅用于始终置顶的 app surface，表示此区域只能参与边界碰撞，不能被选为窗口内重力的容纳窗口；未置顶的 app surface 与普通外部窗口一样可作为容纳窗口。外部窗口不保留该标志。焦点切换不改变同一窗口的 key；窗口退出列表后重新出现会获得新 key。后台窗口单独移动时，即使主 `rect` 不变，也会发布完整列表。PID、native handle、标题和进程路径不通过 IPC 或 preload 对外暴露。

原生列表中的自身窗口按主进程、关联 Electron 进程和已知 native handle 排除，Pet 透明承载窗永不成为碰撞面。其他自身透明窗口只采用碰撞区域 bridge 上报的已绘制可见界面区域，以当前内容窗口坐标投影，包括聊天面板、字幕设置面板和 AgentHUD；没有可靠区域、隐藏、透明度为零、最小化载体、拖拽或捕获期间的整窗输入范围都不回退成整窗碰撞。已知不透明的 `settings` 窗口在尚无区域上报时采用内容边界；显式空上报仍保持为空。保留区域间透明空隙及已知原生层叠顺序；原生列表未列出的置顶浮层按置顶界面处理。

上沿、探头、门式三个动作纳入现有 CAT1 独立动作占用与清理链。上沿和探头注册到桌面窗口候选协调层；门式由毛线球 journey 调用。各动作分别持有自己的目标、阶段、临时 class、RAF/timer 与恢复信息。重力直接订阅共享窗口事实，不注册候选、不占 independent-action 锁、不接管素材；动作的位置更新通过共享物理约束，playground 的猫 body 委托同一物理时钟积分。

| 层级 | 与其他 CAT1 动作的关系 |
|---|---|
| 统一动作框架 | 共用活动态查询、互斥门禁、素材/位置单 owner、拖拽、return、tier/形态、playground 和卸载清理规范 |
| 桌面窗口事实与触发适配 | 只负责把外部窗口事实转换成合法候选，或让既有毛线球 walk 判断穿越；不绕过统一门禁 |
| 各 runner 私有状态 | 只保存本动作的目标、阶段、方向、RAF/timer、裁切和恢复点；不写其他 runner 的内部状态 |
| 共享重力 | 与动作并行，控制下落和四边碰撞；已被窗口约束时不再启动接近窗口的演出 |
| Cat Mind | 把 sensing observation 留作可观测上下文，但不选择、计分或记录这些窗口表现 |

#### 窗口上沿蹲守

上沿蹲守是 sensing selector 的候选之一。CAT1 空闲时计算窗口上沿最近安全落点；猫中心到落点中心不超过 `200px` 才可开始。猫用现有 walking GIF 以约 `82px/s` 走近，左右朝向只由本次实际走向决定；到达后切回 idle 并停在锁定的旧窗口上沿，不持续追踪窗口。

状态为 `idle -> walking -> perched -> dropping -> idle`。walking 时窗口位置、尺寸、身份或可用性变化只取消靠近；perched 时变化或窗口消失只掉落一次（`52px / 360ms`）并结束。真实掉落完成，或用户确实从该表现中拖走猫后，进入桌面窗口表现共同 `30s` 冷却；仅按下未形成真实拖拽不建立冷却。冷却没有独立重试 timer，到期后的下一条合法 sensing 事实才重新比较两个候选。

它只参考 compact 上沿的用户可见效果，不复用 compact journey、mirror、follow、rearm 或 chat surface 状态；修改时不得把它接回 `_scheduleNekoIdleCat1JourneySync()`。

#### 窗口边缘探头

边缘探头是 selector 的另一个候选，只计算窗口左、右、下三条边；顶边已经属于上沿蹲守。它同样要求猫中心到最终安全落点不超过 `200px`，并与上沿候选比较真实距离，距离相同时上沿优先。同一 sensing revision 最多开始一个候选，另一动作同时消费本次机会，不能依赖脚本监听顺序补触发。

状态为 `idle -> walking -> peeking -> leaving -> idle`。左侧隐藏进入窗口内的右半，右侧隐藏进入窗口内的左半，下沿使用倒置构图隐藏上部；三种构图的猫头都朝窗口外，不能受进入前遗留的通用 facing class 影响。到达后首次提示线只出现一次；随后每隔随机约 `6–12s` 做一次 `0.7–1s` 的短促探出和缩回，不在探出位置停留。周期动画只移动按钮表现层并同步裁切，真实 container 始终保留原落点，避免中断时把动画中间帧写回位置。

窗口稳定时不跟随。walking 时窗口变化直接取消；peeking 时窗口移动、缩放、切换或不可用使用统一 `52px / 360ms` 离场一次，再进入与上沿共用的 `30s` 冷却。半隐藏表现必须在拖拽按下时立即解除裁切并完整显示猫；只有之后真的形成拖拽位移才建立冷却。cleanup 不唤醒聊天窗或毛线球 journey。

#### 窗口内重力与弹性碰撞

软件自身窗口通过独立的可见区域 IPC 上报碰撞面，不依赖 Windows/macOS/Linux 各自的鼠标穿透或输入形状缓存。紧凑聊天栏及其独立面板、完整聊天窗、毛线球、字幕使用实际可见组件的矩形；普通不透明设置/点唱窗口使用内容区。排除 Pet 自身、透明承载窗口留白、输入拖拽热区、隐藏组件与折叠后的隐藏聊天载体。组件标识在移动和其他面板隐藏时保持稳定；CSS 布局/动画变化更新区域，原生窗口移动直接叠加最新窗口位置，关闭、导航或渲染进程退出清理区域。

聊天记录按每个可见气泡和独立面板上报，不使用包含阴影留白的历史布局容器；选项按可见按钮分别上报，保留间隙。仅有阴影、没有背景/边框/玻璃效果的透明包裹元素不作为碰撞面。完整聊天窗仍识别伪元素绘制的玻璃背景；隐藏祖先和滚动裁切继续作用于所有子面板。

自身窗口按原生置顶状态区分用途：置顶时仅四边参与碰撞，进入其内部、拖放或失去原承载窗口时都不能把它选作重力容器；不置顶时与普通应用窗口一样，可容纳猫并触发重力。置顶开关随场景实时更新，保留窗口标识。已有重力继续归属于普通窗口，仍会被前方置顶窗口的边缘阻挡、承托和弹起；桌面上的普通移动也会被置顶边缘挡住，但边缘约束本身不启动重力。正在运动的承载窗口改为置顶后，沿用承载窗口消失时的连续过渡。

从 CAT1 进入的 Playground 会话活动时，猫的可见身体才可在明确的手动拖动轨迹中按窗口 scene 选择容纳窗口；普通 CAT1、CAT2、CAT3 不创建桌面 gravity session。拖动中可跨入/跨出窗口，抛掷不跨窗口边界；场景更新、焦点变化或猫恰好完全落在窗口内都不能自动认领窗口。手动拖动结束时若已在有效 scene 容器内，按层叠顺序选择并跟踪该窗口的稳定 key，焦点改变不释放重力。重力只移动现有猫容器，保留动作素材、朝向和气泡；不移动外部窗口、聊天框或毛线球。普通动作共用按 idle GIF 可见像素并集计算的稳定身体边界，playground 沿用其猫 body 的可见边界。

下落、抛出、回弹和滑行未结束时不启动走路或带聊天栏的小移动；已经进行的移动按中断结算，取消待执行的移动计时，按当前阶段与空中资源恢复表现。吃东西、伸懒腰、玩球等共用动作也须落稳才可开始，失稳时沿原取消链结束；被动物理不唤醒或降级睡眠阶段。落在窗口底部或可见支撑边框，且速度与碰撞形变归零后，才重新检查移动条件；稳定窗口心跳不重复检查。共享位置方法仅在落稳后接受动作的水平位移，垂直位置由物理积分决定；走路目标投影到窗口内的可达水平位置，避免原目标在窗外时永远走不到。过期的小移动计划不能覆盖空中的位置与速度。playground 内只有猫委托窗口重力，保留玩具碰撞、拖拽抛出速度；其他 body 继续使用原有物理。进入窗口约束后清理门式裁切，落稳后再恢复走路，避免把猫传送出物理边界。

重力运动不暂停、不重置挂机计时，也不改变 CAT1/CAT2/CAT3。Playground 在三个阶段之间持续运行；切换阶段保留物理对象、速度、持按输入和毛线球恢复所有权，阶段清理与表现恢复复用共用入口。三个阶段拖动时按各自原有素材池和手势内缓存选图；空中姿态按对应资源槽选择，缺失时回退当前阶段默认素材。物理仅在猫的落地/离地事实变化时通知表现更新，不在每帧写回默认图，合法当前动作和 hover 的播放周期保留。Playground 的猫拖拽已复用普通模式的声音、rapid、阶段降级和 Cat Mind 手势事实；按下只进入 pending，超过相同轴向门槛才打断并播放拖拽反应。有效释放沿用 CAT2 一次、CAT3 两次的降级规则，取消不成功降级；真实路程和互动按手势起始形态结算一次，长拖不丢失快速拖甩或打断反馈。物件拖动与被动物理不冒充猫互动。当前猫可见且落稳、无真实拖拽/碰撞/过渡时，hover、自然声音和普通气泡/ZZZ 可复用原流程；仅按下保留已有回应，新启动仍受阻，真实拖动或失稳会取消，稳定后只恢复调度资格。其他物件持续运动不永久封禁猫。落稳时也可运行 CAT1 进食、伸懒腰/聊天哈气与三个阶段现有视觉动作；重力中等实际首帧/入场提交后开始原有动画和声音周期，保留进食双完成、伸懒腰末帧停留、OIIA 三轮和声音偏移。随机组和气泡后续复用既有入口，不改变候选、概率或冷却。情绪反应由本次有效交互触发，静置不触发伤心。换图及结束恢复同步当前物理几何，不启动普通 journey、compact 或镜像位置流程；失稳、拖动、切阶段和退出按原取消链收口，旧加载/声音回调不能复活动作。CAT1 落稳时可沿原 Cat Mind 小移动入口单独走动：目标受当前支撑和窗口/物件边界约束，坐标只经物理 owner 提交，按实际自主路程结算；首帧失败不开始，持按冻结，真实拖动、失稳、切阶段和退出取消，旧帧不回写。普通模式原移动与配对流程保持不变。重力中可复用走向当前会话毛线球、玩球及猫球共同小移动：猫和球须落稳、在相同支撑高度且水平路径可达；高处猫不能跨空隙走向地面球。走球保留原启动延迟及到达后局部选择；玩球等真实首帧开始原 GIF/声音周期，临时接管同一物理球，完成或取消归还，不展开聊天。近球且双方安全时共同移动，否则保留单猫小移动；compact/dock、边缘和桌面窗口演出仍关闭。Web 与 Electron 旧 dock 在重力接管后失效，迟到的提交、重试和回滚不能移动聊天球或展开聊天，也不改 Playground 恢复所有权；catOnly 同样受保护，跨窗会话事实与桌面提交边界见 [Playground 桌面合同](/design/cat1-playground-drop-design#桌面边界)。落稳本身不写 Cat Mind、idle baseline、tier 或 return episode；只有满足原条件的已适配行为重新取得资格；CAT2/CAT3 不会被窗口运动唤醒。静止窗口心跳不重新启动物理；物理只在 Playground active 生命周期内发布窗口事实。

重力为 `1440px/s²`，四边回弹系数为 `0.52`，速度上限 `1800px/s`。碰撞按猫与移动边界的相对速度计算，水平窗口移动还通过底部摩擦带动猫。碰撞时短暂压缩猫的外观，随后恢复；空气阻尼、地面摩擦和低速落稳让回弹逐渐停止。窗口事实与 RAF 共用单调的物理时钟，先结算旧边界下的经过时间，再应用新边界；高频窗口消息不会丢掉下落时间。物理使用最多 `1/120s` 的子步，一帧最多结算 `50ms`；超过 `800ms` 的感知间隔只修正边界，不把后台恢复或迟到数据算成猛烈晃动。

其他窗口的四条边也参与碰撞。边框先减去前方可见窗口覆盖的线段，避免不可见边框形成隐形平台；猫可以落在露出的上沿，也会从侧边和下沿回弹。使用猫体跨越线段的连续检测，处理高速动作位移和窗口在两次读取间跨过猫体的情况。第二个窗口移动也能带来碰撞冲量；窗口遮挡、关闭或移走使支撑失效后继续下落。已关闭窗口的边框在积分待处理帧之前移除，不追加一次幽灵碰撞；关闭其他窗口也不凭空削减猫的水平速度。多个窗口挤压至无可用间隙时，以原容纳窗口边界作为最终位置约束。透明区域和显式空窗口列表不会为尚未进入重力的猫启动整屏重力。

落稳后停止物理 RAF，仍允许其他动作启动；相同窗口场景的心跳不重新启动物理，也不持续注入速度。窗口列表、层叠、几何或猫容器尺寸变化时更新碰撞边界并唤醒。窗口部分移出屏幕时使用可见范围；窗口小到容不下猫、读取失败或 session 清空时退出。承载窗口关闭时保留位置、速度、碰撞形变和物理时钟，优先转入能容纳当前位置的剩余窗口，不把新旧窗口边界差当作晃窗冲量。没有窗口承接，或明确收到 `no-window` / `no-window-on-model-display` 时，仅让正在进行的物理运动继续到屏幕底部落稳，再释放重力控制；途中仍能碰到剩余可见边框或转入新窗口。按住时关闭窗口保持指针优先，return/退出形态/卸载仍立即终止衔接。减少动态效果偏好会关闭回弹和压缩外观，保留下落。

Playground 按下准备拖拽时由指针控制位置，未移动松开则继续；真正拖走后，拖动中的每个位置都可让猫跨入或跨出有效窗口，松手只完成当前 owner 的交接，不继续寻找新窗口。毛线球未移动松开是恢复聊天框的短点击，不进入投掷路径；恢复后仅移除本轮毛线球 body，猫与问号方块仍由 Playground 持有。聊天在同一会话内再次最小化时创建全新的重力毛线球，允许反复展开/最小化；上一轮迟到确认不能影响新一轮。拖拽使用松手前 `120ms` 的屏幕坐标估算水平、垂直抛出速度，沿甩动方向继续运动；抛掷不能跨越窗口边界，已在窗口内的抛掷仍受该窗口边框碰撞。DOM、Windows carrier 和 Playground 共享同一 release velocity 采样，不重复叠加冲量。Playground 毛线球使用独立无尾圆形素材；地面/墙面接触和滚动半径使用素材真实可见圆球边界，body-body 仍使用改造前的 AABB inset。落地和水平拖动按实际位移滚动，空中沿用通用角速度。问号方块的固定角度归正与毛线球的圆形滚动是互不共享可变状态的形状策略，已有线性物理保持不变。普通猫拖拽不接入 gravity。return、呼吸球、容器移除和卸载清理 RAF、观察器和压缩样式，保留实际落点；窗口场景和被动物理运动不改变三项需求、cooldown 或 return episode，猫受到的有效冲击单独结算情绪；用户手势与既有自主动作仍按各自 observation 和活动合同处理，Playground 的猫手势共用普通模式的生命周期与一次性反馈，普通模式松手后的边缘探头、journey 和旧桌面位置桥接不在重力路径执行。

Playground 碰撞形变是 body 级显式能力，默认关闭；每个 body 的强度和渲染目标独立，碰撞求解只报告事实，不能按猫、毛线球或问号方块 id 决定表现。body-body 只在一对物体首次形成接触时报告撞击；持续承托产生的约束冲量不重复启动形变，分离后重新接触才算下一次撞击。猫显式保留既有完整强度，网页内毛线球和桌面毛线球镜像统一使用猫的一半强度，问号方块保持无形变默认值。旋转图片位于形变层内部，因此毛线球形变不能覆盖自身滚动旋转；到期清理由形变模块自身兜底，不依赖物体继续运动或物理 RAF 持续运行。

毛线球短点击通过每轮独立的 `activationId` 串联 renderer、本地页面 relay、Electron preload/main 和 Compact Chat；BroadcastChannel 与 IPC 的重复送达只允许一次恢复。surface 事实按时间戳优先、同一时间戳内再按生命周期序号排序，renderer 重载后序号从低值重新开始不能屏蔽更新。`RESTORE_COMPLETE` 只结束本轮激活事务，Electron 的 Playground desktop bridge lock 保持到整个 Playground 的最终出口；成功展开同时消费“入口主动最小化”的恢复所有权，用户之后再次最小化不属于 Playground。renderer 重载、恢复失败和有界超时保留当前可重试毛线球；转发失败不能释放会话锁。聊天 surface 的素材由聊天模块根据 Playground 会话中的 `yarnEnabled` 选择，只有猫的 Visit Cat World 会话不得换成 Playground 毛线球素材，物理模块不能直接写入 React 所有的 `src/srcset`。

Windows 仅在 Playground 玩法活动期间，让猫形态的四种模型统一沿用页面内连续拖拽，保持原生承载窗口大小与可见性，松手同一事件内提交位置并继承速度；不再经过原生缩窗、隐藏、恢复窗口和双 RAF 等待。以 Playground 的 active 生命周期作为切换条件，玩法退出后恢复原生拖拽；仅启用设置但未进入玩法、普通 CAT1/CAT2/CAT3 和呼吸球都保留原生窗口移动路径。Windows 多窗口模式在创建返回按钮时就注册页面拖拽，包括初始隐藏或呼吸球形态，确保之后进入玩法时已有处理器接手；玩法外的鼠标和触摸仍由原生捕获监听器独占。其他平台继续原有路径，Niri 的裁剪确认与最终帧等待仍保留。

松手后的 `data-neko-return-click-suppressed` 只拦截拖拽产生的误点击，不阻止重力接管、速度继承或后续物理帧。重力单独判断 `data-neko-model-cat-transitioning="cat-to-model"` 与正式 return 清理事件；松手后立即右键达到哈气条件时，可以直接替换上次右键的随机表现。仅本次哈气可跳过同一只猫的防误点检查，仍不能抢占真实拖动或返回模型的过渡。其他动作沿用原判断。

#### 门式行走

门式行走不属于 sensing selector 候选，也不使用上沿/探头的 `200px` 邻近条件或 `30s` 演出冷却。它只装饰既有 CAT1 “走向最小化毛线球” journey：journey 已经决定原起点和原目标后，每个普通 walking frame 都可用当前感知窗口重新判断；第一次未形成合法穿越时保持原走路，后续帧或窗口事实改变后仍会重判。随机小移动、compact 上沿移动、Cat Mind pair move 和其他走路不接入。

只有原路线确实穿过窗口且入口外、出口外都有合法站位时才接管。路线可以斜向，入口与出口由原线段实际穿过的窗口边决定，支持左、右、上、下四边之间全部 12 种有向组合。完整表现为：沿原 walking 走到入口门外，垂直进入并逐渐裁切；完全隐藏后才把同一猫容器换到出口门内；再垂直走出、解除裁切，最后由原 journey 继续走向原毛线球目标。动作不新建目标、不绕路、不复制猫，也不改 walking 素材与原 journey 最终状态。

门进行中窗口移动、缩放、切换或不可用时，按是否已经完成隐藏换边，在入口外或出口外恢复完整猫，然后把控制权交回仍有效的原走路；原 journey、目标或形态已经失效时只清门和裁切，不恢复旧目标。拖拽按下会立即完整显示；若最终没有形成真实拖拽，仍有效的原走路恢复一次，真实拖拽则由原拖拽链接管。门式自身没有表现 cooldown，也不消费另两个动作的 sensing opportunity。

#### 共同中断、方向与维护约束

- return、真实拖拽、tier/形态变化、playground、容器移除和页面卸载都必须幂等释放各自动作拥有的 RAF、timer、门节点、裁切、旋转和素材接管；新 owner 接管时不能用旧动作的恢复坐标覆盖它。
- 上沿的左右 facing、探头的左/右/下固定构图、门式的入口边/出口边是三组不同方向语义。修一组时要分别跑完整方向矩阵，不能增加一个全局镜像规则修单边。
- 猫动画有透明边。容器矩形、素材画布和肉眼可见猫体不是同一边界；不能仅凭容器与窗口相交就断言画面重叠，也不能为通过几何测试静默改变已经验收的视觉落点。涉及安全站位或门式拒绝原因时，必须结合当前素材可见边界和 Electron 实画复核。
- 上沿、探头、门式与其他 CAT1 独立表现共用 independent-action hard gate 和清理入口。重力作为共享物理约束与动作并行，不进入该互斥判断。这些独立表现不参与 Cat Mind 主动动作调度，不发完成奖励，不登记 Cat Mind cooldown、短时意图或 return episode。即使中途取消，已走过的实际自主路程仍结算饱腹与体力消耗。窗口被动位移不计入路程，也不得把外部窗口事件转换成对话框/毛线球启动信号。

### 8.7 问号入口与 playground

CAT1 默认态监听 `↑ ↑ ↓ ↓ ← ← → → B A B A`；输入焦点在可编辑控件时忽略。完整输入后在猫上方显示问号 `10s`。点击问号进入独立 physics playground：猫、毛线球、问号方块等成为可碰撞/拖拽的表现对象，并接管 return-ball 拖拽、journey、edge、compact、dock 及未适配 Cat Mind runner 的表现能力，避免多个系统同时写位置或素材。落稳后开放的 hover、自然声音、气泡、原地动作和 CAT1 位移仍走原有共用行为与单一物理 owner，当前范围和长期合同见 [Playground 设计](/design/cat1-playground-drop-design)。

playground 会话本身不是 selector 候选，不另写动作 cooldown 或 return episode；其中已适配动作仍按原 Cat Mind 协议结算。点击猫退出并走原 return；点击问号方块退出并恢复进入前猫形态。三个猫形态阶段之间切换时保留会话；退出猫形态、容器消失或 return 时释放临时对象和能力锁，恢复原位置、素材和现有链路。

### 8.8 Web 与 Electron

首页 React chat host 与 Electron `/chat` 可以使用不同桥接入口，但发布给猫形态的核心事实一致：模式、屏幕矩形、可见性和目标变化。桌面桥接失败时应退化为不联动，不得阻塞 return。

### 8.9 资源与双向过渡

| 用途 | 当前资源 |
|---|---|
| CAT1/2/3 默认 | `cat-idle-cat1.webp` / `cat-idle-cat2.webp` / `cat-idle-cat3.webp` |
| CAT1/2/3 hover | `cat-idle-cat1-click.webp` / `cat-idle-cat2-click.webp` / `cat-idle-cat3-click.webp` |
| 拖拽与快速甩动 | `cat-idle-cat-move-1.webp` 至 `cat-idle-cat-move-5.webp` |
| journey 走路/hover | `cat-idle-cat4-1.gif` / `cat-idle-cat4-3.gif` |
| CAT1 独立伸懒腰 | `cat-idle-cat4-2.gif` |
| CAT1 生气待机 | `idle.cat1.angry` → `idle/cat-idle-cat1-angry.webp`，5 秒循环 |
| CAT1 生气悬停 | `click.cat1.angry` → `click/cat-idle-cat1-click-angry.webp`，单轮 5 秒 |
| CAT1 伤心待机 | `idle.cat1.sad` → `idle/cat-idle-cat1-sad.webp`，5 秒循环 |
| CAT1 伤心悬停 | `click.cat1.sad` → `click/cat-idle-cat1-click-sad.webp`，单轮 5 秒 |
| CAT1 交互哈气 | `action.cat1.hiss` → `action/cat-idle-cat1-hiss.webp`，6.75 秒，音效 `cat1.hiss` |
| CAT1 独立开心 | `cat-idle-cat1-happy.webp` |
| CAT1 独立主动接触 | `cat-idle-cat1-touch.webp` |
| CAT1 独立 cosplay 1 | `cat-idle-cat1-cos-1.webp` |
| CAT1 独立 OIIA | `cat-idle-cat1-oiia.webp`、`cat1-voice-oiia.wav` |
| CAT1 独立 WebP 动作 | 见 [8.3.5 素材表](#835-cat1-独立-webp-动作) |
| CAT1 其余视觉-only 独立动作 | `cat-idle-cat1-change.webp`、`cat-idle-cat1-cos-2.webp`、`cat-idle-cat1-eat-2.webp`、`cat-idle-cat1-eat-3.webp`、`cat-idle-cat1-laugh.webp`、`cat-idle-cat1-lion_dance.webp`、`cat-idle-cat1-love-1.webp`、`cat-idle-cat1-mouse.webp`、`cat-idle-cat1-wave.webp`、`cat-idle-cat1-sad-1.webp`、`cat-idle-cat1-scared.webp`、`cat-idle-cat1-wagging.webp` |
| 玩毛线/吃零食 | `cat-idle-cat-play-1.webp` / `cat-idle-cat1-eat.webp`、`cat-idle-cat1-eat-2.webp`、`cat-idle-cat1-eat-3.webp` |
| 气泡 | `cloud-thought-bubble.gif` / `cloud-thought-bubble-pop.gif` / `sleeping-zzz.gif` 与独立内容 PNG |
| 双向模型切换遮罩 | `cat_model_change.gif` |

模型到猫、猫到模型共用全局互斥过渡，不能被同向或反向重复点击重启。猫初始位置取模型屏幕矩形；模型恢复位置取点击时猫的矩形；goodbye 按钮只可在模型 bounds 不可用时兜底。遮罩只负责掩盖切换，既有 goodbye/return 事件仍立即推进业务恢复。Live2D、VRM、MMD、PNGTuber 使用同一真实猫 return、一次性摘要和回归问候语义。

### 8.9.1 资源组选择与资源审计

NEKO-PC 设置页“启动与形态”最后一项为“猫形象”，当前只允许 `开发猫` 和 `YUI` 两个值。配置键为 `catResourceGroup`，值为 `dev_neko` 或 `yui_neko`，默认值为 `dev_neko`。桌面壳在 Pet preload 阶段同步注入当前组别，运行中切换通过同一 IPC 通道通知页面并只重载一次；这是低频设置变更，重载后 Cat Mind 按冷启动建立，不承诺保留上一页的运行态。正式资源注册表用同一个组别读取 appearance 和 voice，不能把图片与声音跨组拼接。

两个组的注册槽位保持相同：CAT1/2/3 默认、click、drag、movement、eat、play-yarn、playground，以及 8.3.1 至 8.3.5 的全部独立动作都沿用同一套 slot 名。当前开源仓库只保留 `yui_neko` 的逻辑槽位和 manifest，资源路径暂回退到 `dev_neko`，不携带尚未定稿的 YUI 二进制或未登记的 `move-6`。正式 YUI 资源可在授权和分发方式确定后通过独立资源包接入。

按外观清单中的实际文件路径去重统计，大小不含清单文件。

| 组别 | 已注册外观动画 | 外观占用 | 声音 | 声音占用 |
|---|---:|---:|---:|---:|
| `dev_neko` | 51（3 GIF + 48 animated WebP） | 58.39 MiB | 12（11 MP3 + 1 WAV） | 1.71 MiB |
| `yui_neko` | 51 个逻辑资源，当前回退到 `dev_neko` | 0（本仓库不携带正式 YUI 二进制） | 逻辑槽位沿用 `dev_neko` | 0（本仓库不携带正式 YUI 二进制） |

正式 YUI 资源的文件大小、声音独立性、画布宽高比和透明边，需在资源包确定后重新审计。标准资源用 `object-fit: contain` 放入固定猫容器；`mouse` 和 `lion_dance` 例外，分别使用 `wide-centered` 与 `tall-bottom` 图盒校正，但仍保持素材自身等比缩放。主猫是 flex 容器，不能把 compact mirror 的显式 `left/top` 偏移原样重复到主猫。透明边和图盒布局都会改变肉眼可见猫体的位置。定位、毛线接触和窗口互动相关的判断必须继续以真实 DOM、画布相对坐标和实机画面共同复核，不能把文件像素尺寸或静态 alpha bbox 单独当成最终证据。

## 九、动作生命周期

标准链路：

```text
request -> accepted -> started -> done | failed | cancelled | interrupted
```

- `accepted`：adapter 接受，并绑定唯一 runId；尚不写 cooldown。
- `started`：runner 已实际起效；此时写本动作 cooldown、重置共享节奏、清除上一轮拖拽中断恢复状态并消费对应动作意图。
- `done`：runner 在恢复完成后报告；此时结算完成反馈，并可写 return episode。
- `rejected`：provider 或 adapter 未启动；不写 cooldown、结果或经历。
- `cancelled / failed / interrupted`：不得当成完成经历；small move 或既有 walk 取消时只结算已经发生且可去重的物理路程。中断原因是生命周期元数据，本身不再追加一份数值反馈；拖拽、tier 或 return 的源 observation 已各自拥有唯一的状态反馈，避免同一事实双计。只有 active action 被拖拽中断时会启用更深的共享节奏恢复底部；它不修改三项需求，下一次真实 started 会清除该状态。

一个 active action 未终结时，selector 不再启动另一个动作。动作进行期间的高频用户触发会合并保留；动作结果只释放调度并排入一次下一轮判断，不在结束回调里同步连播。严格结果必须匹配 `actionId + requestId + runId`；终态早于 started 只作为协议失败释放 request，不能结算需求和情绪、cooldown 或 episode。

与 Cat Mind 动作对应的短时意图只在 `started` 时消费；journey 局部玩球则只在真实 `done` 时消费同一毛线意图。provider reject、`accepted` 或启动前失败都保留它，让暂时不满足 near-chat、音频播放或表现锁的真实意图可以在后续合法判断中继续参与评分；它仍会按时间自然衰减，不能永久挂起。

## 十、结构化经历与回归对话

### 10.1 经历归并

Cat Mind 不扫描 recent events 写故事，而是维护一个有界 accumulator：

- CAT1 四个自主动作只有严格 `done` 才进入当前活动段；
- 同一活动段重复同类动作只保留一次类型；混合动作使用泛化活动，不选假主线；
- CAT2/CAT3 严格睡眠反馈结束当前活动段，形成“活动后休息”或单独“休息”；
- 休息后的新活动覆盖旧休息，休息后的用户互动会阻止旧休息被误用于本次 return；
- window、presentation、tier、legacy journey play、失败/取消/打断都不写经历。

最终只可能输出：`activity`、`rest_after_activity`、`rested`，以及可选的单一 highlight。

### 10.2 return 附件

摘要包含停留时长、进入方式、最终 tier；有可信完成经历时再带 episode。后端会用本次 return 的顶层时长、tier 和自动/手动事实覆盖摘要同名字段。

少于 3 分钟时统一静默，无论动作是否 started 或 done。动作结果只在达到门槛后通过严格 done episode 补充真实经历，不能缩短或绕过等待。

### 10.3 独立路由

猫形态问候使用专用触发和 prompt 路由，`time_hint` 留空，不调用普通时段/餐食提示。它不替代模型恢复，不绕过 voice/takeover/busy/session guard，也不与午饭等 greeting 拼接。

## 十一、调试入口

debug 默认不显示，仅影响观察：

- 临时打开：URL 加 `?cat_mind_debug=1`；
- 临时关闭：URL 加 `?cat_mind_debug=0`；
- 持久调试：localStorage `neko.catMind.debug=true`；
- 面板内“隐藏”只隐藏本次页面的面板和刷新，不停止 Cat Mind。

URL 参数优先于全局变量和 localStorage，方便单次排查后用 `0` 明确关闭。关闭 debug 时不派发完整 snapshot/state-change 调试数据，动作运行语义不变。

调试模式还会保留最近 `600` 条结构化时间线，并以 `[CatMindTrace]` 输出到 DevTools。记录覆盖 observation、需求和情绪、30 秒时钟、决策分数、request、started 和 terminal 生命周期；detail 只采用物理距离、时长、阶段、reason 和运行 ID 等允许字段，不保存聊天文本。复现前可调用 `window.nekoCatMind.clearDebugTimeline()` 清空，复现后调用 `window.nekoCatMind.exportDebugTimeline()` 得到可复制的 JSON。

## 十二、验证与完成标准

### 12.1 自动验证

1. 修改 Cat Mind 或 avatar split 后，所有相关脚本通过 `node --check`。
2. Cat Mind 静态 Node harness 覆盖 observation、去重、异步 scheduler、provider、生命周期、cooldown、数值反馈、短时意图、物理活动一次性结算、动作分数与 return episode；avatar harness 另覆盖毛线阶段兼容、只读几何、重复 terminal、active/settling gate、后台 RAF fallback，以及各拖拽/走路/取消终态的稳定物理事实。
3. 短时矩阵必须按生产事实覆盖从不交互、一次 hover、普通拖拽、单次 rapid drag 和短时多轮交互；fake clock 与事件时间一致，每轮拖拽分别经过 drag-pending、drag-active、return-pending 和 settled 步骤，并覆盖 settled near-chat / far-chat、真实各 runner 时长、拖拽对 active runner 的取消、连续六次普通拖拽不会在首次响应后形成逐次 started，以及 started 前终态。它不替代真实桌面几何验收，也不把所有 runner 伪装成统一时长。
4. 交互梯度按可验证区间验收：从不/少量交互持续平均约 `3–5` 分钟一次，正常交互在短时和一段时间内比无/少更早且更多；短时间大量交互在 gate/provider 可用时应在数秒到数十秒内出现首个真实 started，并在前几分钟拉开数量和动作种类。高频输入停止后逐步回到普通节奏，不能留下永久高频。最小化聊天球 near-chat、展开/compact 的 solo small move、以及确实没有移动/玩球能力的场景必须分开验证；测试只验证相对包络，不锁死具体动作顺序、精确分钟序列或单一真人节奏。
5. return 测试覆盖大量交互并完成动作、正常互动并完成动作、无用户交互但有自主完成动作、只有互动没有完成动作、短时 started/done 仍静默、失败/取消/打断、一次性消费及无 socket/send failure。
6. 后端测试覆盖 enum allowlist、canonical 覆盖、非法组合、独立 cat greeting 路由和 prompt 格式化。
7. 普通/重力三阶段与 Visit catOnly 共用行为回归覆盖稳定准入、手势去重、实际首帧与完整周期、声音资格恢复、物理 owner 位移、同代球归还和旧 dock 异步接管；移除必要能力时只拒绝受影响动作，不增加完成反馈。具体合同、CI 入口和命令见 [Playground 验证](/design/cat1-playground-drop-design#验证)。

### 12.2 运行时验证

至少观察：

1. 默认页面不显示 debug；query 打开后面板可见且可隐藏。
2. 真实 runner 的 accepted、started、done 顺序；音频 autoplay 拒绝时不能出现 started/cooldown。
3. Web 和 Electron 各进入猫形态一次，确认页面内 Cat Mind 都产生需求和情绪状态，并在 provider 合法时走同一条 action request；Electron 桌面壳只提供安全桌面事实和窗口桥接，需要进入 Cat Mind 的部分由页面 consumer 产生 observation，不存在第二套 selector 或 request producer。两端各验证一次有完成 episode 的回归、无 episode 的正常回归，以及不受 started/done 影响的短时统一静默。
4. 在桌面真实拖拽、聊天窗移动、compact/dock、毛线球隐藏恢复下确认窗口和命中安全；分别验证 far→near 强邀请、猫旁重复递球、拖离清除，以及 active/settling 期间不抢跑。
5. N.E.K.O-PC Primary Pet 在 macOS/Windows 各验证一次正式窗口 fact；普通 Web 与 Linux 验证无 bridge/reader 时安全退化。确认移动未最小化对话框不会启动或恢复四个外部窗口动作，也不会唤醒普通 Cat Mind decision。
6. 上沿蹲守分别从左、右接近并在窗口变化时只掉落一次；边缘探头分别验证左、右、下的落点、隐藏侧、猫头朝外、周期探出—缩回和拖拽按下立即完整显示。两者在 `200px` 内只选择最近候选、同距上沿优先，掉落/离场和从动作中真实拖走后共享 `30s` 冷却。
7. 门式行走只用真实“走向最小化毛线球”入口验证，不用测试专用目标代替最终验收。覆盖四边之间 12 种有向组合，确认入口门方向、裁切方向、完全隐藏后换边、出口门方向、继续原目标、首次拒绝后续帧重判，以及窗口变化/return/拖拽各阶段都只留下完整猫。
8. 窗口内重力验证四边回弹、晃窗、缩放、落稳、拖放、按住时晃窗、多屏坐标和窗口关闭。覆盖 hover、走路、小移动、吃东西、伸懒腰、玩球、小睡、熟睡与过渡期间的支撑丢失和持续下落；playground 不重复施加重力，仍保留玩具冲量。确认不满足稳定条件的动作和气泡按原取消链结束，被动物理不改变睡眠阶段；落稳后只恢复资格，不立即补播，猫与其他物件都静止后物理 RAF 停止。相同窗口心跳不注入速度，return/退出形态不残留资源。
9. 多窗口验证后台窗口容纳、焦点切换保持原窗口、第二个窗口边框碰撞和高速扫过、遮挡/关闭后支撑释放、自身透明承载层排除、可见 UI 区域与区域间空隙。通过真实 Electron 窗口检查层叠与反馈延迟，确认主进程、preload 和 renderer 均保留场景并剥离原生身份信息。

浏览器页面测试可以确认 debug、事件和普通 Web 链，但不能代替 Electron 原生窗口、透明覆盖层和 Live2D canvas 拖拽验收。

## 十三、实施位置

桌面仓路径以当前分组为准。核对 [PC #693 的源码](https://github.com/Project-N-E-K-O/N.E.K.O.-PC/tree/6cd61734a019d6525e7e5cadab20697908af1156/src/) 时，窗口感知和可见区域模块仍位于 `src/main/`，Pet 桥接文件仍位于 `src/preload/bridges/`。两种布局共用 `src/desktop-window-scene-contract.js` 的场景字段约束。

| 能力 | 当前实现位置 |
|---|---|
| Cat Mind、评分、episode | `static/app/app-cat-mind.js` |
| 猫形态本地文字接收、request 去重、哈气彩蛋选择与 observation 提交 | `static/app/app-react-chat-window/cat-local-chat.js` |
| 普通猫叫与哈气彩蛋词元 | `static/app/app-react-chat-window/cat-local-chat-lexicon.js` |
| debug 面板 | `static/app/app-cat-mind-debug.js` |
| N.E.K.O-PC 原生窗口读取、候选过滤、串行刷新与 session IPC | N.E.K.O-PC `src/main/capture/desktop-window-sensing.js`、`src/main/capture/desktop-capture-controller.js`、`src/main.js` |
| N.E.K.O-PC Primary Pet preload bridge | N.E.K.O-PC `src/preload/bridges/pet/pet-desktop-window-sensing-bridge.js` |
| Electron 猫形态桌面窗口 session owner 与 CAT1 observation consumer | `static/app/app-desktop-window-sensing.js` |
| 桌面窗口互动 selector、共同表现冷却与门式行走 | `static/avatar/avatar-ui-buttons/idle-desktop-window-interactions.js` |
| 桌面窗口上沿蹲守 runner | `static/avatar/avatar-ui-buttons/idle-desktop-window-top-edge.js` |
| 桌面窗口边缘探头 runner | `static/avatar/avatar-ui-buttons/idle-desktop-window-edge-peek.js` |
| 桌面窗口内共享重力、晃窗与弹性碰撞 | `static/avatar/avatar-ui-buttons/idle-desktop-window-gravity.js` |
| 原生窗口场景、会话稳定标识与主进程 IPC | `N.E.K.O.-PC/src/main/capture/desktop-window-sensing.js` |
| 自身窗口排除与可见 UI 区域 | `N.E.K.O.-PC/src/main/capture/desktop-window-surfaces.js` |
| 主进程与 preload 的场景字段约束 | `N.E.K.O.-PC/src/desktop-window-scene-contract.js` |
| 窗口内重力与既有窗口动作回归 | `tests/frontend/desktop_window_gravity.test.cjs` |
| 毛线球 journey 对门式行走的目标/续走适配 | `static/avatar/avatar-ui-buttons/idle-journey-and-presentation.js` |
| 桌面窗口动作共同互斥、拖拽/return/形态清理入口 | `static/avatar/avatar-ui-buttons/idle-actions-and-audio.js`、`idle-drag-and-subactions.js`、`methods-return.js` |
| 桌面窗口动作裁切、朝向、门和周期表现 | `static/css/index.css` |
| 桌面窗口动作自动回归 | `tests/frontend/desktop_window_interactions.test.cjs`、`desktop_window_top_edge_perch.test.cjs`、`desktop_window_edge_peek.test.cjs`、`desktop_window_door_walk.test.cjs` |
| N.E.K.O-PC 感知与 IPC 自动回归 | N.E.K.O-PC `test/desktop-window-sensing.test.js`、`desktop-window-sensing-active.test.js`、`desktop-window-sensing-ipc-active.test.js`、`pet-desktop-window-sensing-bridge.test.js` |
| avatar 只读毛线 observation adapter | `static/avatar/avatar-ui-buttons/idle-cat-mind-observations.js` |
| renderer adapter 与 CAT1/CAT2/CAT3 runner | `static/avatar/avatar-ui-buttons/` 的拆分脚本 |
| 自动 goodbye 与 return 附件消费 | `static/app/app-auto-goodbye.js` |
| WebSocket 发送 | `frontend/app-shell/src/websocket/startup-greeting.ts` |
| 后端规范化 | `main_routers/websocket_router.py` |
| 独立猫问候调用 | `main_logic/core/greeting.py` |
| return prompt 与 scene | `config/prompts/prompts_proactive.py` |

avatar 实现已经拆为 `core.js`、`idle-assets-and-question.js`、`idle-playground.js`、`idle-actions-and-audio.js`、`idle-drag-and-subactions.js`、`idle-journey-and-presentation.js`、`idle-cat-mind-observations.js`、`idle-desktop-window-interactions.js`、`idle-desktop-window-top-edge.js`、`idle-desktop-window-edge-peek.js`、`idle-desktop-window-gravity.js`、`methods-setup.js`、`methods-buttons.js`、`methods-return.js`、`methods-state-and-cleanup.js`；后续修改继续落在对应职责文件，不恢复旧大文件，也不恢复旧数字前缀文件名。桌面窗口上沿与边缘探头继续使用各自 runner，协调和门式行走留在互动模块；不要再按表现相似度把三者合并成一个动作文件或把门式拆成额外生产脚本。
