# 角色的独立判断

PR05 把三个入口接到同一个角色会话。用户直接提问、业务分区发现问题、本地计时发现冲突，都能单独触发判断。主聊只读取此时已经可用的事实或建议。判断不会发消息、修改作品、增加工时或创建提醒。

## 开关与模型

默认关闭。配置在角色创建前生效，改后重新创建角色或重启服务。

| 设置 | 生效条件 |
| --- | --- |
| `NEKO_ROLE_RUNTIME=1` | 启用角色运行时 |
| `NEKO_DELIBERATION=1` | 允许独立判断，仍须有可用的异步回调或明确选择的文字实例 |
| `NEKO_DELIBERATION_PROPOSALS=1` | 额外允许宿主用 `supervisor.propose` 提交已有证据的表达提议。不开也能直接提问或接收业务观察 |
| `NEKO_DELIBERATION_LIMIT` | 默认 12。按单个主服务进程使用 PR03 共享滚动小时额度。0、无效值或不在 0–3600 内均停用。该额度只用于独立判断 |
| `NEKO_DELIBERATION_SESSION_MODEL` | 可选。填写当前文字会话的准确模型名，明确选择复用该实例。不默认回落到主聊 |
| `NEKO_OFFLINE_REVIEW=1` | 关闭默认模型选择。离线测试只注入合成回调 |

宿主可先调用 `settings.configure_reasoner_factory(factory)`。工厂只返回异步函数，签名为 `async callback(question: str, facts: dict[str, str]) -> str`，在后台任务中返回建议 JSON。工厂本身必须只做本地装配，不随角色创建发起请求。传入 `None` 可以清除工厂。已注册回调优先。

279 的专用后端配置需要宿主提供相应工厂。本批没有移植该后端。设置了旧 `NEKO_DELIBERATION_MODEL` 且缺少工厂时，不会借同名的文字实例发起判断。

主动选择文字实例后，只有当前会话模型名与选择一致时才使用它的 `llm.ainvoke`。该调用单独发送约束与问题事实，不附带旧聊天、工具或角色档案。共用实例仍可能按供应商规则产生实际用量。本地测试用合成对象核对调用参数，没有向模型服务提交内容。原生语音链路无需等待独立判断，不会为迟到结果补一轮语音。

## 如何接入

1. 由组合入口先调用 `expression.install(owner)`，再调用 `supervisor.install(owner)`。一个角色只有一份 `reviews`。关停或缺少后端时返回 `None`。
2. 用户明确问一局能否赶上已说出的时间，如“我还有5分钟就得走，一局要12分钟，还来得及吗？”。本地比较这两个数字，先把当前事实交给表达。其他业务可用 `supervisor.register(owner, name, resolver)` 注册同步识别函数，只对明确问题返回 `Issue`，离开时调用返回的注销函数。
3. 分区通过 `supervisor.offer(owner, issue, source="specialist")` 提交。计时冲突独立使用 `source="brainstem"`。同一角色、同一目的和相同版本的事实合成一票。每份材料须带有效期和本地 `current()`，事件变化后要让旧版本立即失效。游戏换局还应调用 `supervisor.withdraw_game_time(owner, scene_id)`。
4. 角色内核一起创建事实分支和判断分支。后台只在原事实、版本与时限仍有效时发布。读者在构造主聊输入时按版本读回。用户可追问“刚才的建议呢？”或 `/neko advice`。换题、改口、计时切换、作品变更或角色退役会使过期结果不可读。
5. 游戏剩余时限只是一局的上限，不能当成必然耗时。工作阶段的已结算工时、余额和专注时段上限分别计算。休息时新增工时为零，已分配余额保持不变。明确问数字时只给本地计算，询问安排时才允许带上原建议和条件。

判断只接受 `depends_on`、`judgment`、`suggestion`、`tradeoff`、`conditions`、`uncertainty` 和 `ask_user` 七项。工时题必须逐一引用实际提供的原始事实，不能把派生计算当成新证据。缺项、超限、超时和不再有效的结果不能成为建议。忙时不在前台排队。

## 定向验收

- `uv run --offline --no-sync python -m pytest -q tests/unit/test_role_deliberation.py tests/unit/test_role_supervisor.py` 使用本地合成输入检查三路合并、角色隔离、原话改口、过期和实例选择。
- 合入 PR10 和 PR11 后可运行 `uv run --offline --no-sync python -m pytest -q tests/unit/test_review_work_snapshot.py`。本例用临时账本预置已采纳目标和 10 分钟额度，未覆盖首次采纳与设置。切到工作时没有计时，独立判断调用 0 次。工作 1 秒后开始休息，原材料变为还需 899 秒、额度 599 秒、本时段可新增 0 秒。三路合计调用 1 次，数字和策略追问不另计。
