# 喵能力事务所与多种使魔

给使魔做一个完整的 agentic 前端（事务所），并让别家的 agent 以运行时或子使魔的身份接进喵能力。

> 状态：第一期已定、已开工（2026-12-21）。定了什么、还有什么没定，见 [总览](00-overview.md) 第 8 节。

| 文档 | 讲什么 |
|---|---|
| [00 总览](00-overview.md) | 要做什么、现状、总体结构、五个设计要点、分期、等定的事、风险 |
| [01 运行时登记表](01-runtime-registry.md) | 从「内置加一个可选」到任意多个；能力表；选择规则；派子使魔跨种类 |
| [02 通用 ACP 运行时和种类目录](02-acp-runtime-and-catalog.md) | 一个驱动接所有讲 ACP 的 agent；权限、模型和账号、安装；八家各自的情况 |
| [03 会话日志和推送](03-session-journal-and-stream.md) | 跨运行时的统一会话记录；读接口；推送通道；直接派活 |
| [04 事务所界面](04-agency-ui.md) | 版面、会话栏、对话、提问、输入框、看板、召唤使魔、动效 |
| [05 分期和 PR 计划](05-plan.md) | 每个 PR 做什么、谁来做、怎么验证、先后 |
| [06 跨种类的联动](06-cross-kind-delegation.md) | 不同种类的使魔之间怎么派活：同伴怎么登记、结果怎么回来、上限、权限、改动怎么隔离 |

相关：喵能力本身的设计在 [`../nekopower-rewrite.md`](../nekopower-rewrite.md)，界面规范在 [`../ui-overhaul/00-design-language.md`](../ui-overhaul/00-design-language.md)。
