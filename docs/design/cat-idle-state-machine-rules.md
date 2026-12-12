# Cat Mind 数值、动作与返回提示词规则

## 一、用途与口径

文档状态：当前契约（以现行代码和测试为准）。本文记录当前代码实际使用的精确数值和提示词规则，作为调参、测试和 review 的共同口径。数值变更必须同时更新代码、相关断言和本文。

本规则由 Web 主页面和 NEKO-PC 的 Pet renderer 页面内同一套 Cat Mind 执行。NEKO-PC 桌面壳只提供安全的桌面事实与能力，其中需要进入 Cat Mind 的部分由页面 consumer 转换为 observation；它不持有五维、短时意图、cooldown、pending/active action 或 episode，不运行 selector，也不发 action request。因此下列数值、provider、生命周期和摘要规则在两端完全共用，不存在桌面专用评分分支。

猫形态资源选择属于表现层配置，不改变本规则定义的 Cat Mind 评分和动作语义。NEKO-PC 的 `catResourceGroup` 只允许 `dev_neko`（开发猫，默认）和 `yui_neko`（YUI）；正式资源包中的外观与声音必须使用同一组。当前切换通过重载 Pet 页面重新建立静态 URL 注册，因此按低频设置变更处理，Cat Mind 运行态会按冷启动重新建立，不宣称跨重载保留 observation、cooldown、动作结果或 return episode，也不能伪造旧状态。资源画布比例与透明边属于渲染资产事实，涉及接触点、窗口边缘和可见体量的校准仍需结合正式资源和实机画面验证。

资源注册表的 `stateAppearances` 集中登记平常（`normal`）、喜（`happy`）、怒（`angry`）、哀（`sad`）、累（`tired`）。新增状态时在这张表中登记一项，按 `cat1`、`cat2`、`cat3` 分别填写 `idle`（默认形象）或 `hover`（悬停形象）的资源槽位。每项独立覆盖，未配置或当前资源组缺少该槽位时，由 `resolveStateAppearanceUrl` 调用原有平常选择逻辑。默认状态为 `normal`，五个档案的六个槽位目前均为空。CAT1 待机图的选择已经经过 `resolveStateAppearanceUrl`：只有 3.3 的骚扰哈气会把当前状态设为 `angry`，从哈气 runner 开始持续到结束后 `6s`（正常播完或被拖拽打断时保留这段尾巴；return、tier 变化等其他取消立即结束），尾巴到期时仍显示 `angry` 待机图的猫图同步回平常待机图。`angry` 槽位为空时，这段时间显示的仍是平常形象；以后只需在本表填 `angry.cat1.idle`。悬停图暂不经过状态槽：尾巴到期时只同步待机图，悬停图接入需另行补同步。其余状态尚未接入触发。

五维在代码内部保存为 `0–1`，本文统一换算为 `0–100`。所有加减值均经过 `0–100` 截断。动作公式中的变量也使用 `0–100` 显示值。

## 二、初始值与时间流

### 2.1 进入猫形态的初始值

| 进入方式 | 食欲 | 困意 | 精力 | 社交需求 | 刺激需求 |
|---|---:|---:|---:|---:|---:|
| 手动 | 22 | 12 | 75 | 22 | 28 |
| 自动（含启动默认猫形态） | 32 | 22 | 66 | 32 | 42 |

### 2.2 每分钟自然变化

| tier | 食欲 | 困意 | 精力 | 社交需求 | 刺激需求 |
|---|---:|---:|---:|---:|---:|
| CAT1 | +0.55 | +0.45 | -0.45 | +2.40 | +3.20 |
| CAT2 | +0.45 | +1.35 | -0.80 | +1.00 | +0.65 |
| CAT3 | +0.30 | +0.85 | -0.35 | +0.55 | +0.30 |

时钟名义间隔为 30 秒，实际增量为“每分钟变化 × 真实经过分钟数”。后台暂停恢复不会补发大量离散动作判断，但会按真实 elapsed 结算五维。

### 2.3 社交与刺激 overflow 回落

自然时间流仍按 2.2 增长。只有社交需求或刺激需求高于当前 tier 的舒适带时，超出部分才按半衰期泄漏；舒适带以下不做均值回归，保留原来的自然增长：

```text
pre = current + rate_per_minute × elapsed_minutes
next = comfort + (pre - comfort) × 0.5^(elapsed_minutes / half_life),  pre > comfort
next = pre,                                                           pre <= comfort
```

| tier | 社交舒适带 | 社交半衰期 | 刺激舒适带 | 刺激半衰期 |
|---|---:|---:|---:|---:|
| CAT1 | 52 | 4 分钟 | 60 | 3 分钟 |
| CAT2 | 48 | 5 分钟 | 42 | 5 分钟 |
| CAT3 | 36 | 6 分钟 | 30 | 6 分钟 |

这条泄漏只处理密集交互留下的高位 overflow，使短时高频回应集中在互动附近；它不是 interaction mode，也不把无/少交互的普通需求强行拉回某个固定值。

### 2.4 tier 边界

| tier 变化后 | 强制边界 |
|---|---|
| CAT1 | 精力至少 45 |
| CAT2 | 困意至少 55；精力至多 45 |
| CAT3 | 困意至少 78；精力至多 25 |

## 三、Observation 的五维反馈

### 3.1 用户互动

社交/刺激的正向互动不是直接加法，而是把表中的 dose 通过同一有界合并式写入当前值。公式内部使用 `0–1`，下表仍以 `0–100` 展示 dose：

```text
next = current + dose × (1 - current) × (1 + 0.8 × current)
```

| 事件/手势阶段 | 食欲 | 困意 | 精力 | 社交 dose | 刺激 dose |
|---|---:|---:|---:|---:|---:|
| `cat_hover_reaction` | 0 | 0 | -0.1 | 0.6 | 1.8 |
| `cat_local_text_received` | 0 | 0 | 0 | 10.0 | 10.0 |
| `drag_start` | 0 | 0 | 0 | 1.0 | 3.5 |
| 普通 `drag_end` | 见 3.2 | 见 3.2 | 见 3.2 | 2.5 | 26.0 |
| `drag_cancelled` | 见 3.2 | 见 3.2 | 见 3.2 | 1.2 | 1.6 |
| 本手势首次 `rapid_drag` | 0 | 0 | 0 | 8.0 | 40.0 |
| rapid 手势的 `drag_end` | 见 3.2 | 见 3.2 | 见 3.2 | 3.0 | 12.0 |

一段拖拽最多结算一次 start、一次 rapid immediate 和一次 terminal。出现 rapid 后，terminal 使用 `3/12`，不再叠加普通结束的 `2.5/26`；重复 rapid 帧不重复计分，同一 `activityId` 的重复/别名 terminal 也不重复结算社交、刺激或物理负荷。未结算的手势状态超过 `10s` 后，收到下一条手势事实时会先重建，防止遗留状态把两次真实手势合成一次。实际位移产生的食欲、精力和困意只由 3.2 的终态物理事实结算。普通 `drag_end` 的刺激 dose 已连同后续既有伸展落位反馈和真实物理负荷一起校准：单次完整普通拖拽只提前自然回应，两次短时连续完整拖拽可以进入较及时的统一评分回应，不需要伪造 `rapid_drag`。

`cat_local_text_received` 只由猫形态本地聊天的 canonical 处理页在首次接受 request 后产生；既有 `requestId` 同时作为跨窗口去重事实和 Cat Mind observation identity。同一 request 不重复计分，同一毫秒内两个不同 request 仍分别计分。observation 不携带用户文字、关键词、情绪或本地猫叫内容；本地回复即使在 Cat Mind 不可用时也独立完成。

点击活动气泡不是正向证据，而是按当前剩余需求满足一部分：

```text
social_need      *= 0.72   # 满足 28%
stimulation_need *= 0.82   # 满足 18%
```

所有气泡统一在 `540ms` 戳破收尾点隐藏，并停止仍在淡出的关联声音。自然播完的声音仍按 `done` 结算，收尾点主动停止的声音按既有 `cancelled` 协议结算。气泡只发一次 `thought_bubble_pop`。CAT1 的玩具老鼠与小鱼饼干在收尾后可按现有门禁接上 `cat1_mouse` 和吃零食 runner，手动表现不写额外五维反馈、cooldown 或 return episode。

普通 hover、本地文字、拖拽和 rapid drag 都只修改五维，不直接指定 social、eat、move 或 play，也不创建 interaction level。hover 很容易因指针经过而频繁触发，所以只作为低权重背景证据；本地文字是一条明确但不读取内容的互动事实；完整拖拽和 rapid 还提供更明确的活动反馈与物理负荷。合并式和 2.3 的 overflow 泄漏共同形成“真实高频输入越多、短时回应越明显，但不会随输入数量线性爆发”的连续曲线。

`nekoCatMind.getState().recentCatInteractionTimes` 返回本次猫形态中最近三次有效互动的毫秒时间戳，按时间从旧到新排列。悬停按既有 `1.5s` 窗口合并，一次实际拖动按终态记一次，有真实位移的取消也计入。本地猫聊天、戳气泡和符合玩球意图条件的递球同样计入。普通页面活动、窗口事件、自主动作和 3.3 的 CAT1 右键戳（`cat1_body_poke`）不计入；退出猫形态时清空。这个属性供读取近期互动使用，现有评分、冷却和伤心计时不读取它。

### 3.2 真实物理活动

return-ball 拖拽、CAT1 既有 walk、compact 上缘落位和自主 small move 只在结束或取消等终态携带物理事实：非空且稳定的 `activityId`、实际 `pathDistancePx` 和 `durationMs`。同一个 `activityId` 只结算一次；start、move、rapid 等中间帧只表达交互阶段，不重复计算路程。没有稳定 `activityId` 或没有有效正路径时都不产生物理负荷，避免重复别名被多次收费。

普通与重力模式共用上述反馈和去重。Playground 猫手势通过 `source: cat1-playground` 的既有手动移动事实进入同一 Cat Mind 链，路程取猫 body 的真实运动，不按越界光标路径放大，也不把释放后的惯性、碰撞、窗口位移或其他物件拖动记为新互动。取消只结算已经发生的合法运动，不领取成功降级或完成奖励。

Playground 自主小移动、走球和猫球共同移动也只结算猫的实际自主路程一次，时长扣除图片加载、hover 和持按暂停；无 RAF 的持按时间同样不计。两体共同移动不分别收取两份负荷，目标变化或取消不按原计划距离报完成，被动位移不追加到当前自主活动。物理模块不另写五维、冷却或 episode。

```text
d = clamp(pathDistancePx / 160, 0, 1)
t = clamp(durationMs / 2200, 0, 1)
L = S(0.8d + 0.2 × min(d, t))

食欲 += 4L
精力 -= 4.5L
困意 += 2L
```

`durationMs` 不可用时先读取 small move 的 `plannedDurationMs`，仍不可用则令 `t=d`；距离候选按实际 path、distance、moved distance、displacement 的既有兼容顺序取首个有效正值。物理负荷只修改现有五维，不创建“运动量”第六维，也不选择动作。

### 3.3 聊天窗和既有表现

| 事件 | 食欲 | 困意 | 精力 | 社交需求 | 刺激需求 |
|---|---:|---:|---:|---:|---:|
| `chat_minimized_visible` | 0 | 0 | 0 | 0 | 0 |
| `chat_minimized_moved_far` | 0 | 0 | 0 | 0 | 0 |
| `chat_compact_surface_visible` | 0 | 0 | 0 | 0 | 0 |
| `chat_idle_docked_near_cat` | 0 | 0 | 0 | 0 | 0 |
| `chat_expanded` | 0 | 0 | 0 | 0 | 0 |
| `cat1_walk_done_near_chat` | 见 3.2 | 见 3.2 | 见 3.2 | +5.0 | -4.0 |
| `cat1_stretch_done_near_chat` | 0 | +2.0 | -3.0 | 0 | -4.0 |
| `cat1_compact_top_edge_done` | 见 3.2 | 见 3.2 | -3.0 并见 3.2 | +4.0 | -6.0 |
| `cat1_compact_top_edge_drop` | 0 | 0 | -2.0 | 0 | +4.0 |
| `edge_peek_after_drag` | 0 | 0 | -2.0 | 0 | +4.0 |

聊天窗形态和几何是 provider、near/far 与安全判断事实，不等同于用户需求，所以不直接改五维；它们仍进入 recent events 并排入下一轮异步判断。相同最小化状态和相同窗口矩形只记一次。聊天球中心移动至少 `24px` 才从后续最小化通知归类为 `chat_minimized_moved_far`，poll/heartbeat 不重复记录。`cat1_walk_done_near_chat` 的社交/刺激只属于成功到达；携带 `completed=false` 或 `cancelled=true` 时跳过这部分语义反馈，仅按 3.2 结算已经走过的真实路程。compact 上缘成功落位同时结算既有表现反馈和真实路程。

CAT1 本地文字的 `5%` 哈气彩蛋只通过哈气专用窄入口请求既有独立伸懒腰表现，不是 selector 动作。runner 拒绝时回退普通猫叫；确认启动后，同一次回复显示哈气文字和专用对话表情包，并播放服从猫形态音频开关的本地哈气音效。音效附着在伸懒腰状态上，沿用其结束与中断清理；文字和表情包则保留到当前猫形态聊天周期结束。该条文字已按 3.1 的 `cat_local_text_received` 结算一次；彩蛋完成不追加五维、不写 cooldown、严格 action result 或 episode，也不冒充只属于 journey near-chat 的 `cat1_stretch_done_near_chat`。

`cat1_happy` 是视觉-only 的 CAT1 独立表现 runner，不属于六个五维评分动作。它提供显式 presentation API；直接调用本身不生成 observation、五维反馈、动作 intent、cooldown、严格 action result 或 return episode。它同时是 `cat1_idle_random` 统一随机动作的一个表现成员；只有经该统一入口启动时，才由统一动作承担 Cat Mind 生命周期和硬 cooldown。重复请求不重启 active runner，其互斥、中断和恢复仍遵循统一独立表现生命周期。

`cat1_touch` 与 `cat1_cosplay_1` 也是视觉-only 的 CAT1 独立表现 runner，分别提供 `requestCat1Touch()` 与 `requestCat1Cosplay1()` 显式 presentation API。显式 API 本身不绑定键盘、本地文字、定时器或五维反馈；其中 `cat1_touch` 同时是下述 `cat1_idle_random` 的表现成员，`cat1_cosplay_1` 不进入自动调度。两者分别按已核验的 `6.04s` 和 `4.04s` 播放一轮后直接恢复；与 `cat1_happy` 共用互斥、中断和恢复内核，但保留各自的资源、能力、API 和终态原因。

同一视觉-only 内核还注册 `cat1_change`、`cat1_cosplay_2`、`cat1_eat_2`、`cat1_eat_3`、`cat1_laugh`、`cat1_lion_dance`、`cat1_love_1`、`cat1_mouse`、`cat1_wave`、`cat1_sad`、`cat1_scared`、`cat1_stroke` 与 `cat1_wagging`。这些显式 presentation API 本身不生成 Cat Mind 结果、声音、五维或 cooldown；其中 `touch`、`laugh`、`love_1`、`wagging` 与 `happy` 仅在 `cat1_idle_random` 统一入口中成为自动表现成员，`sad` 只由下述 `cat1_inactive_sad` 自动入口复用，其他单个 profile 不注册独立 Cat Mind action。`eat_2`、`eat_3` 的素材同时作为正式 `cat1_eat_snack` runner 的表现变体，直接 API 与业务动作入口不能混淆。其余文件名带 `play` 等字样的 profile 不复用 selector 动作。每个 profile 独立声明资源、能力、API、布局和终态原因；animated WebP 的单轮时长由注册表提供，保留在 `movement/` 的 GIF 才回退到 GIF 解析，共享的只有门禁、互斥、计时、取消与恢复机制。`cat1_mouse` 的 `wide-centered` 和 `cat1_lion_dance` 的 `tall-bottom` 是为保持首尾 CAT1 锚点而声明的资源布局，不创建新的动作状态；主猫与 compact mirror 按各自 flex/非 flex 上下文只补偿一次。

此外，`cat1_banana`、`cat1_catnip_1`、`cat1_catnip_2`、`cat1_cry`、`cat1_ninjutsu`、`cat1_wag_1`、`cat1_wag_2` 和 `cat1_sad_2` 各有一个显式表现入口。它们共用独立动作的门禁、占用和恢复，读取注册表的已核验时长，动画 WebP 成功加载后播一轮。戳破 CAT1 猫薄荷袋气泡后，等概率调用猫薄荷 1 或猫薄荷 2。戳破 CAT1 玩具老鼠气泡后调用抓老鼠。自动伤心 `cat1_inactive_sad` 使用 `sad` 实现。

正式 `cat1_eat_snack` 每次成功启动时，在 `action.cat1.eat`、`action.cat1.eat_2`、`action.cat1.eat_3` 中按等宽随机区间各以 `1/3` 概率选定一份，并在本次 runner 生命周期内固定使用该 URL。三份素材共用原 eat 的声音、Cat Mind action ID、五维结算、8 分钟 cooldown、互斥、中断和恢复；结束时间仍等待所选动画一整轮与声音都完成。能力预检要求三份素材和原 eat 声音全部可用，不做缺失素材降级，以免破坏三等分。

为逐个验收其余素材，当前 CAT1 猫本体右键使用无状态加权随机：`stroke` 独占 `50%`，cosplay 1、change、cosplay 2、lion dance、wave 平分剩余 `50%`，各为 `10%`。每次合法右键独立抽取一次，不保存顺序或上次结果；runner 门禁拒绝也不产生待续下标。`scared` 已从 CAT1 右键池拆出，只保留给下述 CAT2/CAT3 降级入口。`sad` 只由 `cat1_inactive_sad` 自动调度，`eat 2`、`eat 3` 只由正式 eat 的三等分素材池选中。该适配器只是人工验收入口，不改变 selector、Cat Mind、五维、声音或 cooldown 设计。

CAT2/CAT3 猫本体右键不进入上述 CAT1 随机池，而是直接请求原第 6 项 `scared` 并把视觉 tier 正式降回 CAT1。降级会把 tier 推进基准重放到累计 `10m`，因此下一次自动 tick 不会按旧的全局 `15m/18m` 立刻弹回睡眠形态，之后仍按标准再过 `5m` 进入 CAT2。入口复用现有 `820ms` tier 双图层渐变：旧 CAT2/CAT3 art 直接淡出到 `scared`，不额外闪现 CAT1 idle；渐变完成、主 art 重新从首帧载入后才开始计算 scared 的完整单轮时长，正常结束再利用其 CAT1 对齐尾帧直接恢复 CAT1 idle。该人工入口不参与 CAT1 右键概率，也不生成 Cat Mind 动作或五维反馈。

`cat1_idle_random` 与六个五维评分动作争夺同一个 Cat Mind 动作槽，但不进入五维评分排序。每个没有用户触发合并的 CAT1 `cat_elapsed` tick，在全局硬门、5 分钟硬 cooldown 和本组资源能力都通过后先掷一次 `20%`；命中则本轮由该动作占用，未命中才继续原有评分候选。统一 runner 再在 `happy / touch / laugh / love1 / wagging / banana / ninjutsu / oiia` 八项间按等宽区间各 `1/8` 抽取一次并锁定到终态。OIIA 沿用独立动作的三轮播放和配乐，随机组校验它的动画和音频资源，声音服从猫形态音频开关。硬 cooldown 只从严格 `started` 开始，期间不做 provider 预检、不消耗概率；直接 API 和右键验收不写该 cooldown。该动作的 done/cancelled/interrupted 只结算生命周期，不修改五维、不生成短时 intent、不写 return episode。

CAT2/CAT3 复用同一随机入口时钟、硬门与唯一动作槽，分别以 `cat2_idle_random`、`cat3_idle_random` 作为形态限定的组动作；并不复用 CAT1 的成员池。每个合格自主 tick 也以 `20%` 争夺动作槽；CAT2 硬 cooldown 为 `1m`，CAT3 为 `5m`，都只从严格 `started` 起算。CAT2 组抽 `turn_1 80% / back1_1 20%`，CAT3 组抽 `turn_2 80% / back1_1 10% / back1_2 10%`，只抽一次并保持到终态。随机未命中时，原 `cat2_nap_feedback` 和 `cat3_sleep_feedback` 继续按各自五维评分、软 cooldown 与音频门禁运行；视觉组不要求音频开启，也不领取睡眠反馈的五维或 return episode。turn 完成恢复原形态，back 完成并成功调用既有视觉降级入口才回 CAT1，这次降级使用单独来源 `cat-sleep-wake-demotion`（#3986）：聊天窗不把它当作用户回来，因 idle dock 自动收起的聊天窗解除贴靠后仍保持收起、不自动展开（网页端与 Electron 两条路径一致），恢复展开留给之后真正的回归；取消和中断只关闭生命周期。

`cat1_harass_hiss` 是 CAT1 被反复骚扰后的确定性哈气动作，与 `cat1_inactive_sad` 一样不进入五维评分、随机库或意图，但占用同一个动作槽。它读取一个只在 CAT1 累计的短时骚扰量（不是五维的第六维，也不改五维）：

| 输入 | 骚扰量 | 去重 |
|---|---:|---|
| 一次有真实位移的完整拖拽（`drag_end`） | +1.0 | 沿用 3.1 的手势/`activityId` 去重，一段手势只记一次 |
| 有真实位移的拖拽取消（`drag_cancelled`） | +0.5 | 同上 |
| 本手势首次 `rapid_drag` | 再 +1.5（一次甩动合计 2.5） | 同一手势只记一次 |
| CAT1 猫本体右键（`cat1_body_poke`） | +1.0 | 每次按下一次；气泡、呼吸球和非右键不算 |
| hover、本地文字、戳气泡、全局页面活动 | 0 | — |

```text
level(t) = min(10, level(t0) × 0.5^((t - t0) / 20s) + weight)
```

阈值为 `5`，半衰期 `20s`，上限 `10`。单次右键（1）、单次拖拽（1）、单次甩动（2.5）都不会触发；按 1 秒一次连续拖拽，第 6 次才越过阈值（前 5 次衰减后约 4.67），间隔 1.5 秒的两次甩动约 4.87 也不够，第 3 次甩动才够；右键约每 0.4 秒一次需要 6 下。停手 1 分钟后骚扰量只剩八分之一，之前的累计基本作废。这些数值的意图是：正常挪位置、偶尔逗一下猫完全碰不到，只有短时间里连续、高强度地拖、甩或戳才会哈气。

每轮判断在硬闸门之后、自主节奏 burst guard 之前先检查哈气：tier 为 CAT1、骚扰量达到 `5`、`90s` 硬 cooldown 已过，再经 provider 只读预检（与 `cat1_inactive_sad` 相同的 CAT1 按钮门禁，并要求 `action.cat1.hiss` 外观和 `cat1.hiss` 声音资源都可用），全部通过才发 request；未达阈值时不做 provider 调用，也不出现在决策记录的候选里。拖拽终态本身会排入一次判断；右键戳只在把骚扰量推过阈值时才排入判断，不为普通右键制造动作机会。右键使哈气到期时，先做一次只读 provider 预检：只忽略本按钮上正在播放的视觉-only 表现（通常是前几下右键启动的抚摸等），其余检查（资源、其他按钮的动作、进食/伸懒腰/玩球、Playground 进入/落下、桌面窗口互动、边缘探头、可见性、猫图、Cat Mind 音频动作）全部照常，另外再看 Cat Mind 自己不在 provider 里的几道运行时闸门（聊天框拖动、毛线球拖动或落定、猫运行时无效）。预检通过时，本次右键不再启动 3.3 前述的右键人工验收表现，并像拖拽一样中止那段视觉-only 表现，把动作槽让给哈气；预检不通过时，右键照常走原有人工验收入口，不会被吞掉，也不中止正在播放的表现。只由右键戳或重试唤起的决策在哈气没被选中时直接结束，不为评分动作或随机组打开新机会。哈气到期但被短暂硬闸门挡住时（例如拖拽松手后约 `120ms` 的点击抑制，或其他正在播放的短表现），每 `400ms` 只重试哈气本身（被同一硬闸门挡住的重试只重新挂定时器，不写决策记录），直到启动、进入冷却或骚扰量衰减到阈值以下；hiss 自身被 provider 拒绝（资源缺失、正在行走等）时不轮询重试，等下一次触发。重试轮次不为六个评分动作或随机组打开新的动作机会：哈气没被选中时，合并进来的用户触发原样延后，右键戳本身只为哈气而来，此时直接丢弃；被忙碌动作槽延后的右键戳也只在哈气仍到期时保留，哈气一旦开始（或骚扰量衰减）就不再留在延后队列里。runner 严格 `started` 时清零骚扰量并开始 `90s` 硬 cooldown，同时按 4.5 的统一规则重置共享节奏；冷却期间骚扰量照常累计，但不会再次哈气，冷却结束后仍在持续骚扰才会再哈一次。provider 拒绝、只 accepted 或启动失败都不清零骚扰量、不写 cooldown，下次判断重试。tier 变化时骚扰量清零。

哈气 runner 复用视觉-only 内核的 `hiss` profile（显式 presentation API `requestCat1Hiss()`），播一轮 `action.cat1.hiss` 外观，并在首帧播放 `cat1.hiss` 音效（音量 `0.12`，服从猫形态音频开关，关闭时不出声）。该外观槽目前登记为既有伸懒腰 GIF（`movement/cat-idle-cat4-2.gif`，单轮 `3.5s`，GIF 解析得出），与本地聊天哈气彩蛋用的是同一组素材；以后有专门的哈气素材时，只改注册表和两份外观 manifest 里的 `action.cat1.hiss`（动画 WebP 另在 `appearanceDurationsMs`、`appearanceBounds` 登记单轮时长和可见范围），不改逻辑。资源缺失时 provider 预检拒绝，猫保持原状，不报错。哈气期间的拖拽、return、tier 变化、Playground 失稳等沿用视觉-only 内核的互斥、中断和恢复；被拖拽打断按 `interrupted` 结算并照常启用 4.2 的拖拽中断恢复底部。done/cancelled/interrupted 只关闭生命周期，不改五维、不生成短时意图、不写 return episode。CAT2/CAT3 的拖拽、甩动和右键不计入骚扰量，仍按原有降级和 `scared` 入口处理。

`cat1_inactive_sad` 是独立的确定性 CAT1 时序动作，不进入五维评分、随机库或 cooldown。自动离开进入 CAT1 时，它沿用全局标准 inactivity 的原始 `lastInteractionAt`，所以通常在全局无交互第 13 分钟获得资格，而不是从第 10 分钟 CAT1 出现后再等 13 分钟；它先于 `cat1_idle_random` 检查并占用同一动作槽。只有 runner 严格确认 `started` 才把本轮 inactivity episode 标为已触发；provider 拒绝、仅 accepted 或启动失败均在下一自主 tick 重试。CAT1 存续期间的标准全局 pointer/key/touch/wheel、消息/语音活动，以及既有猫交互 observation，只重置该动作的计时锚点和已触发标记，不改视觉 tier 的 15/18 分钟时钟；再次持续 13 分钟且届时仍为 CAT1 才可再次触发。done/cancelled/interrupted 不改五维、短时 intent 或 return episode。

### 3.4 控制与边界 observation

| 事件 | 直接五维变化 | 作用 |
|---|---:|---|
| `desktop_occlusion_or_layer_change` | 0 | 更新桌面层级/遮挡事实；`source=desktop-window-sensing` 的正式原生窗口流只记录，其他来源仍排入下一轮异步判断 |
| `return_click` | 0 | 冻结一次性 return 摘要并结束本轮 Cat Mind |
| `tier_changed` | 仅施加 2.4 的 tier 边界 | 切换当前合法动作池 |
| `tier_demoted_by_drag` | 由随后 `tier_changed` 施加边界 | 记录既有拖拽降级表现，不成为主动候选 |

这些事件不创建第六个需求字段，也不直接映射动作。`return_click`、tier 变化与动作结果仍遵守异步边界，不能在旧入口同步启动下一动作。

Electron 桌面窗口感知在普通猫形态只覆盖 CAT1，并使用默认 `legacy` session 提供旧 active-window rect；普通 CAT2/CAT3、return、呼吸球切换、猫形态失效或页面卸载时停止。进入 CAT1 Playground 后切换为 `gravity` session 并接收完整窗口 scene；随后 CAT1/CAT2/CAT3 阶段切换保留同一会话和物理对象。Playground 退出立即清理 gravity scene，再按当前阶段恢复普通感知规则。这里复用 CAT1/Playground 的进入与退出生命周期，不是把窗口读取改成 Cat Mind 的 30 秒 tick。该 sensing bridge 是 Primary Pet renderer 的通用桌面能力；`source=desktop-window-sensing` 的正式原生窗口事实只保留在 recent events 和 debug 中，不排入 Cat Mind decision。其他页面功能可以订阅同一正式 session，但不能再次启动 session 或复制读取周期。Web 页面没有桌面 bridge 时无动作。页面 session owner 不创建第二窗口目标或 Cat Mind action request。

桌面窗口重力的交互准入不属于 Cat Mind：Playground 内猫的手动拖动在任意位置都合法，拖动期间窗口重力不按起点或路径准入、碰撞或限制位置；只在松手时按最终位置选择窗口。释放后的抛掷不会在后续 scene 到达时重新认领窗口；窗口读取的 `pending/busy` 暂态保留这次释放的位置等待结果，真实 `no-window` 消费失败请求，不能在未来窗口出现时重放。毛线球短点击只恢复对话框并结束毛线球 body，猫 body 仍由 Playground 持有；恢复链路的去重和 Electron 锁释放遵循 `cat1-playground-drop-design.md`，不新增 Cat Mind observation、需求值或动作 owner。

### 3.5 动作完成和中断

| 结果事件 | 食欲 | 困意 | 精力 | 社交需求 | 刺激需求 |
|---|---:|---:|---:|---:|---:|
| `social_ping_done` | 0 | 0 | -1 | -34 | 0 |
| `small_move_done` | 见 3.2 | 见 3.2 | 见 3.2 | 0 | -18 |
| `small_move_cancelled` | 见 3.2 | 见 3.2 | 见 3.2 | 0 | 0 |
| `eat_done` | -34 | -1 | +14 | 0 | +2 |
| `play_done` | +7 | +5 | -8 | 0 | -28 |
| `cat1_local_play_done` | +7 | +5 | -8 | 0 | -28 |
| `sleep_feedback_done` CAT2 | +2 | -30 | +16 | 0 | +2 |
| `sleep_feedback_done` CAT3 | +2 | -38 | +20 | 0 | +2 |
| `action_interrupted_by_drag/return/tier_change` | 0 | 0 | 0 | 0 | 0 |
| 其他 failed/cancelled | 0 | 0 | 0 | 0 | 0 |

只有严格匹配当前 active action 的结果才能结算。`started` 只写 cooldown，不提前写完成反馈。`small_move_done` 的 `-18` 刺激是动作完成语义；它比原值多满足少量刺激需求，避免短时密集交互下小移动完成后立刻仍以近似满刺激参与排序。取消时不领取这部分完成反馈，但已经发生的实际位移仍按同一终态的 3.2 物理事实结算。

`interrupted` 先按动作自身终态处理，例如 small move 仍可结算已经发生的真实路程；随后生成的 drag/return/tier interruption observation 只是生命周期元数据，五维全部为零。拖拽本身已经通过 3.1 和 3.2 结算，不能再由中断事件重复收费。

journey 到达聊天球后选择的局部 `25%` 玩球和独立伸懒腰都不是 selector 动作。局部玩球只有真实 done 时才使用上表的 play 完成反馈并消费尚未满足的毛线意图；伸懒腰只有独立 runner 真实 done 时才使用上表的 stretch 完成反馈；两者 cancelled 均不结算完成反馈。它们都不写 Cat Mind cooldown、严格 action result 或 return episode。伸懒腰完成只有在仍保留新鲜 intent 且此前被 provider 阻塞时，才可按 4.5 的规则唤醒一次重新 dry-run，不能单独制造动作机会。

## 四、动作分数

### 4.1 基础分公式

| 动作 | 基础分 |
|---|---|
| `cat1_social_ping` | `12 + 社交×0.55 + 刺激×0.08 + (100-困意)×0.04` |
| `cat1_small_move` | `10 + 刺激×0.40 + 精力×0.34 + 社交×0.06 - 困意×0.12 - 食欲×0.05` |
| `cat1_play_yarn` | `5 + 刺激×0.48 + 精力×0.36 + 社交×0.12 - 困意×0.18 - 食欲×0.08` |
| `cat1_eat_snack` | `18 + 食欲×0.55 + (100-精力)×0.06 + 困意×0.04 + 社交×0.06 - 刺激×0.05` |
| `cat2_nap_feedback` | `20 + 困意×0.55 + (100-精力)×0.22 - 刺激×0.08 + 食欲×0.03 - 社交×0.04` |
| `cat3_sleep_feedback` | `32 + 困意×0.55 + (100-精力)×0.22 - 刺激×0.08 + 食欲×0.03 - 社交×0.04` |

小移动和玩球把精力作为主要正向驱动。高频交互把精力耗尽后，即使刺激需求很高，这两个分数也应回落，而不是持续循环。

### 4.2 统一评分层

六个五维评分动作全部使用同一套最终分结构，不设置气泡硬间隔、不按连续次数禁用动作，也不到时间强制指定动作；三个形态各自的 `idle_random` 使用上一节单独定义的概率与硬 cooldown，`cat1_inactive_sad` 使用确定性 inactivity 门槛，`cat1_harass_hiss` 使用确定性骚扰量门槛与 `90s` 硬 cooldown，它们都不进入本节分数公式。

曲线形态采用“短时激活、有界饱和、同动作习惯化后恢复”的统一思路：普通互动通过五维同时提高多个合法候选，避免事件直接指定动作；真正 started 后只建立对应动作的 cooldown 排序位，让其他已达到资格的动作优先接替，而不降低该动作的资格分或造成全局沉默。具体数值以本项目的真实 runner、30 秒 tick、provider、动作终态和场景 harness 校准为准。

公共响应曲线是归一化三次 Hermite S 曲线：

```text
S(x) = x² × (3 - 2x),  x = clamp(x, 0, 1)
```

它在 `0` 和 `1` 两端斜率为零，输入连续变化时不会在阈值附近突然跳分。固定采样为：

| x | 0 | 0.25 | 0.5 | 0.75 | 1 |
|---:|---:|---:|---:|---:|---:|
| `S(x)` | 0 | 0.15625 | 0.5 | 0.84375 | 1 |

第一步把不同阈值的动作换成可比较的需求余量。负余量保留 `14` 点的平滑决策带；正余量先用 `8` 点响应带到达 `78`，再用指数尾部渐近 `98`：

```text
need_surplus = base_score - threshold

need_contribution = need_surplus                         , need_surplus <= -14
need_contribution = -14 × S(abs(need_surplus) / 14)      , -14 < need_surplus < 0
need_contribution = 78 × S(need_surplus / 8)             , 0 <= need_surplus <= 8
need_contribution = 78 + 20 × (1 - exp(-(need_surplus - 8) / 8)), need_surplus > 8
```

明显低于阈值的负余量保留原值，不会被节奏分无条件救起。`0..+8` 保留及时响应，高于 `+8` 后仍能区分多个强需求动作，但新增收益越来越小且永远不超过 `98`，避免高互动时所有动作都卡在同一个 `78` 平台。更深的共享节奏底部压住无/少交互，高余量则可以通过同一曲线越过它，因此真实密集交互会提前回应，但没有单独的“高互动模式”。需求曲线采样：

| 原始余量 | -20 | -14 | -10.5 | -7 | -3.5 | 0 | +1 | +2 | +4 | +6 | +8 | +12 | +16 | 很高 |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 计入余量 | -20 | -14 | -11.8125 | -7 | -2.1875 | 0 | 3.3516 | 12.1875 | 39 | 65.8125 | 78 | 85.8694 | 90.6424 | 渐近 98 |

第二步，所有动作共享同一个连续节奏曲线。`t` 是距最近一次 runner 真实 `started` 的分钟数；本轮还没有 started 时，从进入猫形态算起。完整恢复窗为 `4.85` 分钟，即 `291` 秒。普通状态使用 `-58` 底部；如果最近的 active action 被下一次真实拖拽中断，由于该动作没有 `done` 完成反馈，恢复底部临时加深为 `-98`，直到下一次动作真实 `started`。两种情况都使用同一条连续曲线，不增加拖拽硬间隔：

```text
p = clamp(t / 4.85, 0, 1)
floor = -98，最近 active action 被拖拽中断且尚无下一次 started
floor = -58，其他情况
cadence = floor + (18 - floor) × S(p)
```

| 距真实 started | 0 | 0.5 分 | 1 分 | 1.5 分 | 2 分 | 2.425 分 | 3 分 | 4 分 | 4.85 分及以后 |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 普通节奏分 | -58 | -55.74 | -49.64 | -40.69 | -29.89 | -20 | -6.74 | +11.82 | +18 |
| 拖拽中断恢复节奏分 | -98 | -94.56 | -85.24 | -71.58 | -55.09 | -40 | -19.76 | +8.56 | +18 |

这是连续评分，不是 3 分钟 gate 或 5 分钟强制触发。当前参数由项目的 30 秒 tick、五维自然流、runner 真实终态和完成反馈共同校准：无/少交互的持续平均目标仍是约 3–5 分钟一次，高需求可以更早产生首次响应；但如果这次响应又被下一次拖拽打断，残留的高需求不能让随后每次松手都启动一个动作。拖拽中断恢复只影响共享节奏，不补写动作完成反馈、不修改五维，也不改变 provider 和 cooldown 语义。

第三步加入对应动作的短时意图贡献。意图是选择器上下文，不是第六维，也不直接启动动作。证据合并采用饱和式累积；`current` 和 `strength` 均限制在 `0–1`：

```text
next = current + strength × (1 - current)
```

每条证据先完整保留 `30s`，之后以 `90s` 为半衰期连续衰减：

```text
level(age) = level(updated_at)                                      , age <= 30s
level(age) = level(updated_at) × 0.5^((age - 30s) / 90s)             , age > 30s
intent_curve = S(level(age))
intent_contribution = 84 × intent_curve
```

意图贡献上限为 `84`。强度 `0.90` 的新鲜 far→near 邀请贡献 `81.648`；强度 `0.62` 的单次猫旁递球贡献约 `56.830`，两次饱和合并后的 level 为 `0.8556`、贡献约 `79.251`。它比普通五维波动更明显，但仍通过统一资格分竞争。当前证据强度：

| observation | 对应动作 | strength | 条件与语义 |
|---|---|---:|---|
| 毛线从 far 拖到 near | `cat1_play_yarn` | 0.90 | 用户主动、结束在猫旁，且起点在 far、起终点直接接近量达到有效移动阈值 |
| 猫旁再次递毛线 | `cat1_play_yarn` | 0.62 | 用户主动、结束在猫旁，且直接接近量或完整路径达到有效移动阈值；重复递球按饱和公式增强 |

普通 hover、拖拽和 rapid drag 只通过五维影响所有动作，不生成 action-specific intent。用户把毛线明显拖离猫时会清除 `cat1_play_yarn` 的未消费意图。provider reject、`accepted` 和启动前失败都不消费意图；对应 Cat Mind runner 真实 `started`，或 journey 局部玩球真实 `done`，才清除这份邀请。这样暂时受 near-chat 或表现锁阻断的意图仍能在后续合法判断中生效，但会自然衰减，不会永久等待。

毛线证据来自 avatar 侧只读 observation adapter。它兼容显式 start/move/end、缺失 start 的首个 move、Wayland/self-ball stop/cancel/blur、嵌入式 minimized chat 拖拽和重复 terminal 通知，只汇总一段真实用户手势，不调用会写入 journey approach side 的目标函数。拖拽期间 `yarnDragActive=true`，终态后先进入 `yarnSettling=true`；正常路径等待既有 journey 的双 RAF 几何同步，后台 RAF 暂停时由带 sequence guard 的 `250ms` fallback 释放，随后才派发 `chat_yarn_drag_completed`。这两个阶段都使本轮 selector 输出 `quiet`，避免原始 move/end 帧在落位前抢跑，也不会永久锁住 gate。意图分只能提高合法候选，`cat1_play_yarn` 的 settled near-chat 与毛线隐藏/恢复能力仍是 provider 硬条件。

第四步处理本动作自己的软 cooldown。它只是候选排序维度，用于让更久没执行的合法动作优先出现；它不参与动作实际分数，也不决定动作能否进入候选。

六个动作共用 `1.9` 次恢复曲线。`p` 是本 cooldown 已经过的比例；只有该动作有明确意图时，才按同一个 intent curve 最多减轻一半排序位：

```text
p = clamp(elapsed_ms / full_cooldown_ms, 0, 1)
cooldown_curve = 1 - p^1.9
intent_relief = 0.5 × intent_curve
cooldown_sort_rank = cooldown_curve × (1 - intent_relief)
eligibility_score = need_contribution + cadence + intent_contribution
final_score = threshold + eligibility_score
```

`cooldown_sort_rank` 的范围为 `0–1`：新鲜 cooldown 为 `1`，越接近到期越接近 `0`，未处于 cooldown 的动作也是 `0`。通过资格的候选先按这个排序位从小到大排列，再按实际资格分排列。因此有多个合法候选时，刚执行过的动作会让位；只有一个动作达到资格时，它即使排序位为 `1` 也仍然可以执行。cooldown 没有额外重复 gate，不会输出禁止原因，也不会把已达到资格的动作变回 idle。

### 4.3 阈值与软 cooldown 时长

| 动作 | 阈值 | cooldown | started 排序位 | 已过 25% | 已过 50% | 已过 75% | 到期 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `cat1_social_ping` | 36 | 480 秒 | 1 | 0.9282 | 0.7321 | 0.4211 | 0 |
| `cat1_eat_snack` | 40 | 480 秒 | 1 | 0.9282 | 0.7321 | 0.4211 | 0 |
| `cat1_small_move` | 51 | 480 秒 | 1 | 0.9282 | 0.7321 | 0.4211 | 0 |
| `cat1_play_yarn` | 52 | 600 秒 | 1 | 0.9282 | 0.7321 | 0.4211 | 0 |
| `cat2_nap_feedback` | 54 | 600 秒 | 1 | 0.9282 | 0.7321 | 0.4211 | 0 |
| `cat3_sleep_feedback` | 50 | 720 秒 | 1 | 0.9282 | 0.7321 | 0.4211 | 0 |

六个评分动作的软 cooldown、三个形态视觉随机组和 `cat1_harass_hiss` 的硬 cooldown 都只在 runner `started` 后建立，同时重置共享节奏时钟。`cat1_inactive_sad` 不建立 cooldown，只在 `started` 后写本轮 inactivity episode 的一次性标记。provider reject、accepted 后启动失败都不写 cooldown、一次性标记，也不重置节奏。

阈值是各动作基础公式的校准基线，不是按交互档位分支。social/eat 的基础输出区间低于移动/玩球，而且它们是在没有移动/玩球 provider 时仍可执行的两个 CAT1 动作；`36 / 40` 让正常和大量交互在能力受限时仍能提前得到回应。动作真实 started 后只建立自己的 cooldown 排序位，对应意图同时被消费；需求与节奏分不被改写。

### 4.4 候选顺序

只有通过 hard/tier/provider gate 且 `eligibility_score >= 0` 的动作进入候选。候选先按 `cooldown_sort_rank` 从小到大排序，再按 `eligibility_score` 从大到小排序；两者都相同时按固定顺序。CAT1 贴边半隐藏、毛线拖拽 active 或毛线几何 settling 时都是环境 hard gate，整轮输出 `quiet`；即使状态快照与边缘 class 短暂不同步，provider 也会拒绝 CAT1 动作。固定顺序为：

1. `cat1_social_ping`
2. `cat2_nap_feedback`
3. `cat3_sleep_feedback`
4. `cat1_small_move`
5. `cat1_eat_snack`
6. `cat1_play_yarn`

无候选输出 `stay_idle`；hard gate 或已有 request/action 输出 `quiet`。两者都不是失败。

### 4.5 请求、runner 与终态

```text
queued decision
  -> DOM-free request
  -> rejected | accepted(runId)
  -> started(runId)
  -> done | failed | cancelled | interrupted
  -> post-action settle
  -> one queued reevaluation
```

- provider `dryRun` 必须只读。provider 拒绝发生在 request 之前；adapter 也可对已发 request 回 `rejected`。两者都不写 cooldown、done/failed/result、五维完成反馈或 episode，也不消费意图。
- request 没有 ack 时的租约为 `5s`；accepted 后没有 started 时的租约为 `12s`。deadline 到达时由独立 timer 异步释放 pending 并记录协议失败；pending 期间若合并了用户触发，只排入一次后续判断，无输入时不自动重发 request，也不伪造终态或在 timer 回调里同步启动 runner。
- `accepted` 必须带唯一 `runId`，只绑定 request；`started` 必须匹配同一个 `actionId + requestId + runId`。只有 started 才建立本动作 cooldown、重置 cadence、清除上一轮拖拽中断恢复状态，并消费对应 Cat Mind 动作意图。
- 音频 runner 必须等 `audio.play()` 成功才报告 started；创建 `Audio`、选择素材或显示准备态都不算 started。
- Playground 中依赖图片的 runner 必须等主图实际加载/入场提交成功后才确认 started 并开始原周期；减少动态效果或跳过渐变也不例外。请求或启动确认已失效时立即取消，不在持按松手后补执行，持按不延长 accepted 的 `12s` 租约。各动作仍保留原动画/声音完成条件，不增加重力版本的计时或完成奖励。
- 严格终态只接受 `source=cat_mind` 且完整匹配 active 三元组的 `done/failed/cancelled/interrupted`。不匹配的 legacy/presentation 结果只留作调试，不结算。
- accepted 后若终态先于 started，释放 request 并记录 `result_before_started`，但不写 cooldown、五维完成反馈、episode 或 started 观察标记。
- done 结算动作完成反馈，并把 CAT1 活动或 CAT2/CAT3 休息写入有界 episode accumulator；其他终态永远不是完成经历。interrupted 先执行动作自身取消语义，再追加零五维的 interruption 元数据；若 active action 明确被拖拽中断，则启用 `-98` 的连续节奏恢复底部，防止未领取完成反馈的残余高需求形成逐次拖拽连播。
- pending/active 期间到达的用户触发按 observation type 合并保存。终态后的第一轮只完成 post-settle，随后用 `setTimeout(0)` 排入一次新判断；wakeup、observation 和 action result 都不能在旧同步栈里连播。
- 有新鲜明确意图但 provider 暂不可用时保留 `providerRecheckNeeded`。既有 walk/stretch 的完成只可唤醒一次重新 dry-run，仍不是 selector 候选。
- 桌面层级/遮挡 observation 是 provider 事实，不是自主时钟。连续窗口移动可高频更新 recent events 和调试状态，但不能绕过 30 秒 tick 在动作完成后立刻唤醒下一动作；仅当仍有新鲜明确意图且 `providerRecheckNeeded` 为真时才可触发一次可用性重试。

## 五、交互强度验收包络

固定节奏只用于构造可复现包络，不等于真实用户画像。真实使用还包含不规则 hover、拖拽取消、连续快速甩动、窗口变化、near/far 切换、tier 变化和 return，不能用单一机械节奏概括产品体验。所有表格只统计 adapter 确认的真实 `started`；provider reject、accepted 但未 started 和普通 observation 都不计数。

### 5.1 场景分层

验收至少覆盖四种持续程度，而不是把“有交互”合成一个 profile：

| 场景 | 输入语义 | 主要观察目标 |
|---|---|---|
| 从不交互 | 只有真实时间流 | 仍有克制生命感，不永久静止 |
| 少量交互 | 偶尔 hover 或单次短拖拽 | 不退化为气泡单循环，整体仍接近安静节奏 |
| 正常交互 | 间歇 hover、完整拖拽、偶尔气泡点击 | 短时和一段时间内比无/少更早、更多，但不连续轰炸 |
| 短时间大量交互 | 数秒到数分钟内多次真实 hover/拖拽，包含可选 rapid | 互动附近显著提前首响并增加多种动作，停止后逐步回落 |
| 持续大量交互 | 长时间重复真实手势 | 仍受精力、完成反馈、overflow、节奏和本动作 cooldown 约束 |

短时样本必须按生产链压缩事实：一次 `mouseenter` 只是一条 hover；一段连续拖拽只有一组 start/terminal；rapid 在同一手势至多一次。pointer-down 的 pending 不取消 runner，只有真实位移后的 active 才能中断；每个 runner 使用自己的实际 started/terminal 时机，不使用统一假时长，也不把 request 或 accepted 统计成动作。

场景夹具要区分真实 provider，而不是只用 near/far 两个名字概括：普通模式最小化聊天球 settled near-chat 时验证 CAT1 四动作完整竞争；聊天窗已展开或显示 compact surface 时，既有 solo small move 合法、玩毛线不合法；既没有最小化目标也没有可用展开/compact surface 时，只有 social/eat 合法，`small_move / play_yarn` 必须为零。Playground 则按物理支撑、路径和真实球控制条件分别验证 solo、走球/玩球及 pair，catOnly 无球仍可有合法 solo。强毛线意图不能为满足测试而主动 walk-to-chat。不同合法动作池不能用同一动作总量硬比较。

### 5.2 产品包络

| 指标 | 可验证目标 |
|---|---|
| 无/少交互持续节奏 | started 的长期平均间隔约 `3–5` 分钟；允许采样边界波动，不要求每个滑窗完全同数 |
| 动作自然度 | near-chat 的约 15 分钟普通观察窗内通常有 `3–5` 次 started，并覆盖多种合法动作；允许一两次重复，不允许长期只刷同一种 |
| 正常交互梯度 | 首响和前段 started 数应高于无/少交互；差异来自五维累积和统一评分，不来自档位分支 |
| 短时大量交互首响 | gate 与 provider 已可用时，应在数秒到数十秒内出现首个真实 started，而不是仍等待普通 3–5 分钟 |
| 短时大量交互前段 | 前几分钟的 started 数和动作种类应与正常、无/少拉开；near-chat 应有机会覆盖多种 CAT1 动作，不锁定固定顺序 |
| burst 回落 | 高频输入停止后，社交/刺激 overflow、动作完成反馈和 cooldown 使节奏逐步回到普通区间，不留下永久高频模式 |
| 重复抑制 | 同动作新鲜 cooldown 仍显著；气泡点击是额外满足而非唯一防刷机制，不能依赖气泡硬间隔 |

这些是区间和相对关系，不锁死具体动作顺序、精确分钟序列或单一真人画像。调参时必须同时看短时首响、3/10/15 分钟累计、60 分钟分布、动作种类、连续重复、终态类型和最终五维；任何一项变好都不能以破坏其他项为代价。

### 5.3 生命周期与场景独立验收

1. 从不交互时自然时间流能产生少量动作，不永久静止。
2. provider reject 不产生 cooldown、done、failed、result 或 return episode，也不消费尚在衰减的短时意图。
3. accepted 不等于 started；音频播放失败时无 cooldown，意图仍保留；只有真实 started 同时建立 cooldown、重置节奏并消费对应 Cat Mind 动作的意图。未确认 request 的 `5s` 租约、accepted 未 started 的 `12s` 租约到期后只释放调度，不伪造结果。
4. done-before-started 记录协议失败并释放 request，但不产生 cooldown、五维完成反馈、episode 或 started 观察标记。
5. drag end/cancel、walk done/cancel、compact top-edge done、small move done/cancel 的物理负荷只按非空终态 `activityId` 结算一次；取消只结算已发生的位移，不领取成功到达或动作完成反馈；drag/return/tier interruption 元数据不重复修改五维。
6. 六个五维评分动作使用同一套 `eligibility score / cooldown sort rank` 结构；cooldown 不修改实际分数或出现资格，只对已达到资格的候选排序。只有一个合法评分候选时，新鲜软 cooldown 也不得阻止它执行。三个形态的视觉随机组是明确例外：仅在各自形态的 30 秒自主 tick 以 `20%` 争夺动作槽，CAT1/CAT3 使用 5 分钟、CAT2 使用 1 分钟硬 cooldown。没有证据的动作 intent 为 0，CAT2/CAT3 只开放本形态的随机组和原睡眠反馈。
7. 毛线拖拽 active/settling 时保持 quiet；玩毛线仍要求 settled near-chat。普通模式的小移动在最小化聊天球 near-chat 时移动猫与球，在聊天窗已展开或 compact surface 可用时沿用既有 solo 模式只移动猫；两者都不可用时 provider hard reject。Playground 的 solo 按当前物理支撑和安全空间准入，不依赖聊天 surface；pair 和玩球另要求当前会话同一代真实球及各自控制条件，catOnly 不造球。强毛线意图不能主动 walk-to-chat 或越过 provider；provider-ready 的 walk/stretch 只可唤醒被保留的意图，不得自己成为 selector 候选。
8. active action 期间的大量用户触发必须去重合并，并在终态恢复后只排入一次异步 reevaluation；不得同步连播，也不得把这段交互全部丢失。
9. journey 局部玩球 done 只结算 play 五维并消费毛线意图；不写 cooldown、严格 result、started 观察标记或 episode。cancelled 不领取完成反馈。
10. 更换 runner、tick、五维反馈、意图或动作公式时必须用真实 runner 时长和终态重新模拟，不能只改文档、debug 展示或固定断言。

## 六、return summary 规则

### 6.1 前端摘要结构

```json
{
  "duration_seconds": 900,
  "entry": "manual",
  "final_tier": "cat1",
  "episode": {
    "kind": "activity",
    "highlight": "played_yarn"
  }
}
```

其中：

- `duration_seconds`：本次猫形态真实停留秒数；
- `entry`：`manual` 或 `auto`；
- `final_tier`：`cat1 / cat2 / cat3`；
- `episode.kind`：`activity / rest_after_activity / rested`；
- `episode.highlight`：仅 `played_yarn / ate_snack / small_move / social_ping`，`rested` 禁止 highlight。

后端丢弃未知字段、开放文本、数组、错误类型、非有限数和非法 kind/highlight 组合。顶层 return 的 duration/tier/was_auto 是 canonical 事实，会覆盖 summary 同名语义。duration 限制在 `0–7 天`。

### 6.2 episode 归并

活动顺序固定为 social、eat、small move、play，仅用于去重与确定是否是单一 highlight，不作为对话中的动作清单。

- 活动段只有一种完成动作：`activity + 对应 highlight`。
- 活动段混合多种完成动作：`activity`，无 highlight。
- 活动后严格完成 CAT2/CAT3 睡眠反馈：`rest_after_activity`，单一活动可保留 highlight。
- 没有活动但严格完成睡眠反馈：`rested`。
- 休息后有新活动：优先新活动。
- 休息后只有新用户互动、没有新完成动作：返回无 episode，不能复用旧休息。
- failed、cancelled、interrupted、window、presentation、legacy journey、tier-only、interaction-only 都不产生 episode。

### 6.3 时长分档

| 行为 | 默认静默线 | 长时分界 |
|---|---:|---:|
| awake / CAT1 | 180 秒 | 900 秒 |
| nap / CAT2 | 180 秒 | 1800 秒 |
| sleep / CAT3 | 180 秒 | 1800 秒 |

所有 `<180s` 的猫形态 return 统一静默，无论是否有严格 started 或 done episode。只有 `>=180s` 时才按最终 tier、时长档、entry 和 episode 选择提示词。

### 6.4 一次性投递链

1. return 时 Cat Mind 冻结本轮短摘要；Live2D、VRM、MMD、PNGTuber 的真实猫 return 使用同一份一次性草稿规则。
2. return 消费者读取后立即清空草稿，再派发专用 `cat_greeting_check`；无 WebSocket、发送失败或重复 return 都不能把旧摘要带到下一轮。
3. WebSocket 只在停留 `>=180s` 时发送；动作开始或完成都不能绕过这条统一等待线。
4. 后端以消息顶层 `cat_duration_seconds / tier / was_auto` 为 canonical，只从摘要读取 allowlist episode；摘要中的 duration、entry、final tier 和其他字段不成为第二事实源。
5. 服务端把合法 enum 映射为自己持有的 scene 文案，通过独立 `trigger_cat_greeting` 生成一次 ephemeral prompt；摘要不写数据库、长期 memory 或角色设定。
6. 该路由继续受 goodbye silent、voice、takeover、session、主动消息状态机和写锁约束。`time_hint` 固定为空，不调用或拼接早餐、午饭、晚饭、深夜等普通 greeting。

## 七、返回提示词

以下列出中文实际文案结构。其他 locale 使用同一枚举、分档和约束，英文作为 fallback。`{master}`、`{elapsed}`、`{reason_hint}`、`{cat_form_scene}`、`{episode_return_tone}` 在服务端格式化；猫形态 return 的 `{time_hint}` 固定为空，不注入早餐、午饭、晚饭、深夜等提示。

### 7.1 进入原因

- 自动：`刚才{master}忙着没顾上你，`
- 手动：`刚才{master}请你去一旁歇着，`

### 7.2 没有 episode 时的六组基础提示

清醒·短：

```text
{reason_hint}你就变成猫咪的样子在旁边待了{elapsed}，一直醒着等{master}。现在{master}把你叫回来了。
你心情轻松，想随口跟{master}打个招呼，可以提一句刚才变成猫咪等着的事。
用符合你性格的方式直接说出来，简短自然即可，不要生成思考过程。
```

清醒·久：

```text
{reason_hint}你就变成猫咪的样子在旁边醒着待了{elapsed}，一直没人理，都快憋坏了。现在{master}总算把你叫回来。
你带着等久了的小情绪，想跟{master}撒娇或抱怨几句一个人待了这么久。
用符合你性格的方式直接说出来，简短自然即可，不要生成思考过程。
```

打盹·短：

```text
{reason_hint}你就变成猫咪的样子眯了{elapsed}，没睡多沉，随便打了个盹。{master}把你叫回来了。
你懒洋洋地伸个懒腰，没什么大不了地跟{master}打个招呼就行。
用符合你性格的方式直接说出来，简短自然即可，不要生成思考过程。
```

打盹·久：

```text
{reason_hint}你就变成猫咪的样子打盹打了{elapsed}，睡得有点迷糊。{master}把你叫醒、叫回来了。
你还有点没睡醒的慵懒，迷迷糊糊地跟{master}打个招呼。
用符合你性格的方式直接说出来，简短自然即可，不要生成思考过程。
```

熟睡·短：

```text
{reason_hint}你就变成猫咪的样子小睡了{elapsed}。{master}把你叫回来，你迷糊一下就醒了。
没什么负担，你睡眼惺忪地跟{master}打个招呼就好。
用符合你性格的方式直接说出来，简短自然即可，不要生成思考过程。
```

熟睡·久：

```text
{reason_hint}你就变成猫咪的样子蜷成一团睡了{elapsed}，睡得很沉。{master}把你叫醒、叫回来了，你刚醒还迷迷糊糊，但有点“终于等到你”的想念。
你带着这份刚睡醒又想念的心情，跟{master}打个招呼。
用符合你性格的方式直接说出来，简短自然即可，不要生成思考过程。
```

### 7.3 episode scene 映射

| kind | highlight | 中文 scene |
|---|---|---|
| `activity` | 无 | 刚才以猫的样子活动了一会儿。 |
| `activity` | `played_yarn` | 刚才以猫的样子自己玩了会儿毛线。 |
| `activity` | `ate_snack` | 刚才以猫的样子自己吃了点零食。 |
| `activity` | `small_move` | 刚才以猫的样子小小活动了一下。 |
| `activity` | `social_ping` | 刚才以猫的样子轻轻回应过。 |
| `rest_after_activity` | 无 | 刚才活动了一会儿，后来安静歇了歇。 |
| `rest_after_activity` | `played_yarn` | 刚才玩了会儿毛线，后来安静歇了歇。 |
| `rest_after_activity` | `ate_snack` | 刚才吃了点零食，后来安静歇了歇。 |
| `rest_after_activity` | `small_move` | 刚才小小活动了一下，后来安静歇了歇。 |
| `rest_after_activity` | `social_ping` | 刚才轻轻回应过，后来安静歇了歇。 |
| `rested` | 无 | 刚才以猫的样子安静歇了歇。 |

### 7.4 episode 的回归语气

| 最终状态 | 时长档 | 中文语气 |
|---|---|---|
| awake | short | 心情可以轻松些，顺着这段经历自然地打个招呼。 |
| awake | long | 这段时间已经有些久了，语气可以带一点软软的撒娇或小情绪。 |
| nap | short | 语气可以放松、轻柔，顺着这段经历自然地打个招呼。 |
| nap | long | 语气可以懒洋洋、放慢一些，顺着这段经历自然地打个招呼。 |
| sleep | short | 语气可以安静柔和，顺着这段经历自然地打个招呼。 |
| sleep | long | 这段时间较久，语气可以柔软、带一点想念，顺着这段经历自然地打个招呼。 |

### 7.5 有 episode 的标准 wrapper

```text
{reason_hint}你变成猫咪待了{elapsed}。刚才作为猫真实经历的是：{cat_form_scene}现在{master}把你叫回来了。
{episode_return_tone}
这段真实经历是本次猫形态经过的唯一事实，回归时必须自然带出它。可以自然提到等待和被叫回来，但不能把刚才说成全程只有等待、什么也没做，或擅自说成打盹、熟睡、刚醒。不要逐项报动作、次数或过程，也不要把它归因于对方。
用符合你性格的方式直接说出来，简短自然即可，不要生成思考过程。
```

所有实际模板外层还有环境提示起止标记。有合法 episode 时，episode 是本次猫形态活动事实的唯一来源，tier 和时长只决定回归语气，不能覆盖 episode 或再声称另一段未经完成动作证明的经历。没有 episode 且停留达到 `180s` 时，保留原有按最终 visual tier 生成的清醒/打盹/熟睡基础提示；这是既有视觉层基线，不等同于严格 `sleep_feedback_done` 事实。scene 不能解释成“和用户一起完成”，不能推演用户意图、缺席原因或关系结论。

## 八、全链路验收

至少覆盖下列 return 场景：

1. 大量交互并完成多个动作：只输出最后一个可信自然段；混合动作不伪造单一 highlight。
2. 正常或少量交互并完成单一动作：输出相应 activity/highlight。
3. 只有交互、没有严格完成动作：无 episode；达到 180 秒时走基础 tier 提示，短时统一静默。
4. 从不交互、无动作完成：不凭时间流虚构经历。
5. 活动后严格休息：输出 `rest_after_activity`，保持先后顺序。
6. 单独严格休息：输出 `rested`，不声称睡眠深度和时长。
7. failed/cancelled/interrupted/provider reject：不进入 episode。
8. `<180s` 时无论是否 started 或 done 都保持静默；动作不能绕过统一等待线。
9. 摘要消费一次；无 socket、发送失败、重复 return 不泄漏到下一轮。
10. 后端 instruction 不含 raw JSON、动作 ID、次数、坐标、分数、五维或未知文本。
11. cat greeting 的 instruction 不调用普通时间提示，不混入午饭、晚饭、深夜等问候。
12. voice、takeover、busy、用户抢占和 session 启动失败继续保持原静默/中止语义，不为了说经历强行发送。
