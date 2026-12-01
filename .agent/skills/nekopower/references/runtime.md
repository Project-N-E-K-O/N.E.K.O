# agent runtime（`nekopower/runtime/`）里不显然的规矩

接口和机制在设计稿 `docs/design/nekopower-rewrite.md` 第 7、8 节，落地出入在 8.9 节。下面是那里没有的，或者评审里反复被提、已经定过的。

## 移植来的循环尽量不动

- `nekopower/runtime/loop/` 是移植来的核心循环（文件头有来源提交号，目录里留着上游的 LICENSE）。不跟上游；想要上游的某个修复，对着提交手工挑。
- 我们对循环本身的改动只有设计稿 8.2 节那两处（工具运行中的实时进度、只读工具并行）。别的需求在外层做。例子：过程文件末尾半条记录的恢复放在 `nekopower/runtime/session.py` 的 `TranscriptStorage`（`JsonlSessionStorage` 的子类）里，没有去改 `loop/session/`。
- 项目锁在 Python 3.11（`pyproject.toml`）。上游用了 3.12 的 `type` 语句，挑代码时要改写。

## 模型给的东西不能卡住进程

一个运行时进程里跑多个会话，共用一个事件循环。

- 模型写的正则（`grep`、`glob`）一律用 `regex` 包带 `timeout=` 匹配，不用标准库 `re`。`re` 匹配时一直占着解释器锁，一个回溯爆炸的模式会卡住这个进程里的全部会话；`regex` 匹配时放锁，并且能超时。
- ⚠️ 写超时测试用 `(a|aa)+$`。`(a+)+$` 在 `regex` 包里触发不了超时（实测观察）。

## 目录搜索不穿过链接

`glob`、`grep` 按目录搜索时不穿过符号链接和目录联接（junction）：这次调用是按它点名的目录过权限的，链接可以指向任何地方。

判 junction 不能靠 `DirEntry`：Python 3.11 下 junction 的 `is_symlink()` 是 False，`is_dir(follow_symlinks=False)` 是 True。要看 `st_reparse_tag`，而且只认 `IO_REPARSE_TAG_SYMLINK` 和 `IO_REPARSE_TAG_MOUNT_POINT` 两种。不要按「带 reparse point 属性」判，网盘的占位文件、去重文件也带这个属性。见 `tools/search.py` 的 `_is_link_stat`。

## 多个任务等同一个 future

要隔着 `asyncio.shield`。不隔的话，其中一个等待者被取消会把共用的 future 一起取消，别的等待者跟着失败。会话的打开和关闭（`core.py`）都是这样等的；新加「大家等同一件事做完」的地方照这个写。

## 上下文：裁剪、摘要、落盘

四层机制见设计稿 8.5 节。下面几条是定过的取舍，同类评审意见再来按这里回。

- **摘要一替换完对话就落盘，中间不能有 `await`**。`ContextManager.fit` 的 `on_compaction` 回调在「摘要替换掉旧消息」之后、下一个 `await` 之前调用。之后的步骤（再量一次、第二次摘要）可能被取消，那时内存里的对话已经建在摘要上，磁盘上却没有。
- **裁旧工具结果、丢旧图片有意不落盘**。过程文件保留完整结果，只有摘要落盘；被裁的行保留条目 id，摘要引用的 id 一直有效；会话重开后在第一次请求前会重新裁。「让裁剪也能重放」这类建议不采纳。已知代价（按代码推断，没实测）：溢出后强制裁掉的最新一批结果，重开后恢复原样，第一次请求可能再溢出一次再恢复。
- **多块文字的工具结果只分两份**：第一块，和后面所有文字合在一起（`context.py` 的 `first_block_and_rest`）。限长（`cap_tool_result`）和裁旧结果（`prune_result`）都按这两份来。原因：能力网关把「一组内置工具的说明和定义」放在结果的第一块，页面内容跟在后面；并成一段处理，页面一长就把定义裁掉了。两种别的做法都试过，不要改回去：
  - 并成一段：定义会丢。
  - 每块各留一份额度：块数没有上限，总量会失控。
- **单个结果的限长取 `max(result_cap, prune_threshold_tokens)`**：不超过 `prune_threshold_tokens`（2048 token）的结果不限长，窗口再小也整块到。原来的限长是窗口的四分之一，窗口小于 8192 时比 2048 小，单独加载的一组工具会被切。多块时，后文拿第一块剩下的（至少 256 token）；不给后文也保 2048 的底，小窗口下一个结果会到 4096、装不下。
- 网关那边「一组交出去的文字不超过 `GATEWAY_TOOL_GROUP_MAX_TOKENS`」必须不大于 `prune_threshold_tokens`，`tests/unit/nekopower/test_builtin_tool_budget.py` 守着。改这两个数里的任何一个都要看另一个。

## 运行时不认识 neko 的别的子系统

`nekopower/runtime/` 只用 `config`、`utils`（分层守卫里有禁边）。它跑在自己的子进程里，要保持小，也不碰别的子系统的数据。需要插件、记忆、主对话的东西，一律做成宿主回调（`nekopower/runtime/host.py`），实现放在 `nekopower/host/`。没给某个回调，对应的工具就不出现。

## 量 token 时两边要同一个工作目录

工作目录写在 task agent 的系统提示里（`prompt.py` 拼的环境段）。做改动前后的消耗对比时，两组要用同一个工作目录（跑测试脚本时就是同一个 `--basetemp`）。目录不同，每次请求会差几十 token，两组数就不是同一个条件，差出来的请求次数、耗时也不能算到改动头上。

## 会话沿用打开时的工具定义与 Prompt Cache 边界

- 会话打开时把系统提示词和会话级工具定义存进 `system.json`（`nekopower/runtime/snapshot.py`，当前 `_VERSION = 5`），再打开时通常沿用存下的那份，到下一次摘要、改职能后的下一次开工、或**工作目录迁移**（快照里的 `workdir` 与当前工作目录不同时，重开即立刻调用 `_renew_snapshot(REASON_MOVED)`，不等摘要或改职能）才重拼；执行用的一直是现在的实现（`session.py` 的 `_adopt`）。版本不同的快照当作没有，下次打开自动重拼一次。需区分**委托级设备工具**：已加载设备工具组且 `gateway.device_list_dirty` 置位时，运行时会在下一次请求前刷新委托级设备工具定义，不必等待摘要。
- **静态/动态缓存边界（`#4244`）**：`SYSTEM_PROMPT_DYNAMIC_BOUNDARY` 把跨会话不变的全局前缀（身份、工具说明、汇报/记经验/语言规则、网关提示、预设清单与正文）和动态尾部（伴侣名、使魔空间简报、环境段）分开；Anthropic 路径发两块 `system`（静态块带 `cache_control: {"type": "ephemeral", "scope": "global"}`，支持拒绝 `scope` 时降级），OpenAI 兼容和 dsh 剥离哨兵拼接。历史 `notice:usage` 保留在前缀里不就地删改，摘要和 `ask_ephemeral` 透传 `skip_cache_write=True`。
- **截图滞回淘汰（`#4224`）**：`TASK_AGENT_SCREENSHOTS_KEPT = 3`、`TASK_AGENT_SCREENSHOTS_EVICT_AT = 7`——攒到 7 张才一次性裁回最近 3 张，避免每来一张新截图就改写历史破坏 KV Cache。多图请求遭 413 / 图片载荷拒绝时按最旧优先剥离旧图重试，不把多图超限计入 `_picture_refusals` 永久致盲视觉（`#4264`）。
- 产品还没上线，没有要照顾的旧会话：给已有工具加必填参数就照常加，执行时照样强求，不为旧会话留放宽（owner 2026-11-19 定；PR #3760 曾为 `note_lesson` 的 `confidence` 加过放宽，按这个决定去掉了）。上线以后再遇到，先问 owner。

## 流式自愈、压缩升级与暖预压缩（`#4224` / `#4259`）

- **流式看门狗与 5 态断流恢复**：`LLMClientProvider._stream` 带 90 秒流式空闲看门狗（`TASK_AGENT_STREAM_IDLE_TIMEOUT_SECONDS = 90.0`）、最多 `TASK_AGENT_STREAM_MAX_RETRIES = 3` 次流式退避重试（含 404 回退非流式），断流后按已得完整工具调用 / 已得正文 / 半截参数 / 零输出分态恢复；识别 `input + max_tokens > context_limit` 报错时单次预夹紧 `max_completion_tokens` 重试而不误触发整段压缩。
- **3 层摘要重试与熔断**：摘要指令隔离 `<analysis>` 与 `<summary>`（落盘前剥离 `<analysis>`）；遇失败时走 3 层阶梯重试（禁工具重试、`or_drop=True` 时渐进裁头并回调窗口学习器，保留 `or_drop=False` 空闲压缩单请求契约），并带连续快速自压缩熔断器。
- **暖预压缩 Sidecar（`nekopower/runtime/precompact.py`）**：对观测到走缓存的模型，在自学习缓存 TTL 过期前（或活跃运行达 80% 阈值时）异步写入非破坏性 `precompact.json`；热归来丢弃保留热前缀，冷归来零额外 LLM 调用直接消费。换到更小窗口模型且 `context_tokens > new_window * 0.80` 时，先用旧模型尽力预压缩一次（fail-open）。

## 核心工具、交互式编排与安全底线（`#4227` / `#4259` / `#4262` / `#4264`）

- **文件与搜索工具**：`fs.py` 的 `read` 支持 64 MiB 大文件按需流式分页读和纯 Python `pypdf` PDF 分页读（`pages=`），带 `FileStateTracker` 拒绝外部修改后的陈旧写/编及局部读后的盲目覆写，`edit` 支持弯引号归一与 `\uXXXX` 兜底；`base.py` 在校验前执行无损 `coerce_arguments`；`search.py` 的工具入口传 `allow_partial=True` 超时返回已收集部分结果；`SpillStore.save` 对外网工具外溢落盘文件经 `utils/download_safety.py` 清洗文件名并写 Windows NTFS `:Zone.Identifier`（MotW）。
- **Plan 模式（`nekopower/runtime/tools/plan.py`）**：`enter_plan_mode` / `exit_plan_mode` 激活期间由 `runtime/permissions.py` 实施代码级写锁，允许读取其他文件进行只读探索，写入仅限 `<session_dir>/plan.md`；`more_tools` 内部调用按实际工具名判定锁定（`_LOCKED_IN_PLAN_MODE`），支持跨压缩重注和经 `plan_approval` 回调审批。
- **事件流监控 `monitor`（`nekopower/runtime/tools/monitor.py`）**：单会话最多 3 个并发，200ms 批处理、单行 500 / 单批 3000 字符上限、令牌桶限流、持续拥塞 30 秒自动停、nonce 防注入封装 `notice:monitor`，走 `run_command` 权限门控；只读 / leader / fork 默认禁用。
- **按需工具组与子使魔做薄（`#4262`）**：`wait_agent` 已从双运行时移除；`sessions` / `agents` / `goal` / `staff` 四组统一经顶层 `more_tools` 按需读取与调用（`goal` 为运行时本地组）；`session._only_waiting_remains` 允许仅剩等待（`subagent`、`start_team`、`hand_over`、`schedule_wake`、`ask_session`、`hand`、`open`、带回音的 `message_session`）时合法空结束本轮。
- **软重定向、零落盘侧问与目标停止评审（`#4259`）**：`redirect()` 保留局部 `<interrupted-output>` 原地改向不取消委托；`ask_ephemeral` / `cancel_ephemeral` 零工具零落盘侧问；`evaluate_goal_stop` 经宿主 `goal_evaluate` 回调做独立完成度评审。
