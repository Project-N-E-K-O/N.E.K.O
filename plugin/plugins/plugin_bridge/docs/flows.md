# flows.toml 字段说明

流程表是普通 TOML，插件读的时候用 `tomllib` 严格校验：**未知字段直接报错**，
不会因为拼错一个键就静默用默认值。

## 文件位置

1. `<插件数据目录>/flows.toml` —— 优先，改完下次调用即生效（按修改时间重读，不用重装插件）；
2. `<插件包>/flows.toml` —— 没有用户文件时用包内自带的；
3. 都没有 → `list_flows` 返回 `exists = false`，`flows_file` 给出应该创建的路径。

`list_flows` 的返回里，`source` 是当前生效文件名，`user_file` 表示是不是数据目录里那份。

## 顶层

```toml
version = 1        # 可选，仅作标记
[flows.<flow_id>]  # 至少一条
```

顶层只允许 `version` 和 `flows`，其他键会报 `FLOW_CONFIG_INVALID`。

## flow

```toml
[flows.demo]
name = "演示"                 # 可选，默认用 flow_id
description = "一句话说明"     # 可选

[flows.demo.args]             # 可选：调用时能传的参数及默认值
limit = 20
topic = "今日"
```

- `flow_id`：小写字母开头，`a-z0-9_`，最长 32；
- `args` 里的每个键都是**声明**：调用 `run_flow` 时传了没声明的键会被 `FLOW_ARG_UNKNOWN` 拒绝，
  这样「参数写错」不会变成「悄悄用默认值跑了一遍」；
- 只允许 `name` / `description` / `args` / `steps` 四个字段。

## step

```toml
[[flows.demo.steps]]
id = "fetch"                          # 必填，本流程内唯一
entry = "source_plugin:list_items"    # 必填，或 ["a:x", "b:y"] 固定多目标
params = { limit = "{{args.limit}}" } # 可选，默认 {}
timeout = 20                          # 可选，默认 10，上限 60
on_error = "stop"                     # 可选，stop（默认）/ continue
each = "{{steps.prev.out.items}}"     # 可选，一对多展开
as = "item"                           # 可选，配 each 用，默认 item
```

| 字段 | 规则 |
|---|---|
| `id` | 小写字母开头，`a-z0-9_`，最长 32；同一条流程内不能重复 |
| `entry` | `插件id:入口id`。字符串是单目标，输出就是该入口的返回值；数组是固定多目标（去重、按书写顺序各调一次，参数相同），**哪怕只写了一个元素也按数组返回结果**。`each` 不能和数组同时用。数组里某个目标失败时，其余目标仍会被调用，整步判失败并把失败项放进 `details.failed_targets` |
| `params` | 表；值可以是字符串（模板）、数字、布尔、数组、表。非字符串原样传给 entry |
| `timeout` | 正数秒；超过 60 会被夹到 60，并产生一条 warning（`list_flows` / `describe_flow` 能看到）。整条流程的预算是 600s（`run_flow` 入口声明的超时），各步 `timeout` 之和超过它时加载期给 warning |
| `on_error` | `"stop"`：该步失败即整轮失败，剩余步骤标 `skipped`；`"continue"`：记错继续，但该步输出不可用 |
| `each` | 必须是**整值模板**（`"{{ steps.x.out.items }}"`），运行期必须解析成数组，否则该步失败 |
| `as` | `each` 展开时当前条目的别名，默认 `item`；不能叫 `args` / `steps` |

步骤按书写顺序执行。**引用只能指向写在前面的步骤**，写反了会在加载期报错，不必真跑一遍才发现。

## 引用

支持两种根：

- `{{args.<key>}}`：调用时传的参数（含 `args` 声明里的默认值）；
- `{{steps.<step_id>.out...}}`：前面某一步的输出。

`each` 步骤内额外支持 `{{<as>.字段}}` 或 `{{<as>}}`；别名只能用在带 `each` 的步骤里，写在别处加载期报错。

写法细节：

- 整个值就是一个模板（`"{{ steps.a.out }}"`）时返回**原始类型**：dict / list / 数字 / 布尔都能直接转发，
  不会被转成字符串；
- 一个字符串里有多个模板时按字符串拼接，非字符串值用 JSON 表示；
- 取值失败（键不存在、下标越界、走到标量上）一律抛 `TEMPLATE_UNRESOLVED`，
  `details.available` 列出那一层能用的键；
- 某一步失败后，它的输出不可读——除了 `{{steps.<id>.ok}}` 能读到 `false`，
  其他取值都会报错，避免用空值凑出一个「通过」；
- 不能整根引用 `{{steps}}`：它会把失败节点的 `out=None` 一起交出去，绕过上面那条检查，
  加载期直接报错。要按步骤取值（`{{steps.fetch.out}}`）。

## 分页查看

`describe_flow` 的摘要会被宿主截到 200 token（约 260 汉字），所以它按页返回：

- `offset` / `limit`（默认 5 步）翻页，摘要末尾会写「还有 N 步：offset=M」；
- `step = "<步骤 id>"` 只看一步，参数给一段；读不完用 `param_offset=<下一段的字符位置>` 接着读；
- 步骤 id 写错返回 `STEP_NOT_FOUND`，`details.available` 列出可用 id。

`list_flows` 同理（`offset` / `limit`，默认 5 条）。

## 读回运行报告

`run_flow` 每次运行都留一份报告在插件内存里（按 `run_id` 索引，保留最近 10 次，插件重启清空），
所以摘要里放不下的内容不用重跑流程：

- `get_run_report(run_id="...", offset=0, limit=3)`：按页看每步的入口、状态、耗时和输出预览；
- `get_run_report(run_id="...", step="<id>")`：单步，输出给一段（`OUT_TEXT_LIMIT` 字符，`output_offset=<下一段的字符位置>` 接着读，直到提示消失）；
- `include_outputs=false` 时报告里只有 `preview`，要完整输出就把它设成 `true`（默认就是 true）；
- 摘要末行会写「……其余用 get_run_report(run_id=..., offset=K) 取」，照着翻即可。

返回给宿主的**永远是有界视图**：只带本页步骤记录（`steps_total` / `offset` / `next_offset`
说明还有没有下一页），每条记录只保留 `id` / `entry` / `status` / `duration_ms`
等元数据，输出换成 `out_chars`（总字符数）、`out_start`（窗口起点）、`out_text`（最多
`OUT_TEXT_LIMIT` 字符的片段）和 `out_next`（下一段的 `output_offset`，没有更多时为缺省）。
错误也换成摘要：`code`、截断后的 `message`、`*_count` 失败条数和最多 2 条样例诊断。

完整报告（完整输出、完整错误 `details`）只留在插件缓存里，按 `step` + `output_offset`
分段取——宿主的控制通道有 4.7MB 上限，超了整份回复会被换成 `RESULT_TOO_LARGE`，那样连
`run_id` 都读不出来。

`run_flow` 因 `on_error="stop"` 失败返回 `Err` 时，错误消息末尾带 `run_id`，同样可以读回：
`Err.details` 是完整报告，`get_run_report` 是给模型看的入口（宿主失败分支只显示消息，
不读 `details`，所以 `run_id` 必须写在消息里）。

`run_id` 超期或插件重启后返回 `REPORT_NOT_FOUND`，`details.kept` 列出还在的 `run_id`。

## 输出形态

`steps.<id>.out` 的形状：

| 情况 | out |
|---|---|
| 单个 entry（字符串写法）、没有 `each` | 该 entry 的返回值本身 |
| `entry` 是数组（含只写一个元素的数组） | 按顺序的返回值数组 |
| 有 `each` | 每条一次调用的返回值数组 |

## 一对多的三种写法

```toml
# 1) 固定多目标：同一份参数投给两个插件
[[flows.demo.steps]]
id = "broadcast"
entry = ["notify:push_text", "archive:save_note"]
params = { text = "{{steps.digest.out.text}}" }

# 2) 按条目展开：列表里每条调一次
[[flows.demo.steps]]
id = "send"
entry = "notify:push_text"
each = "{{steps.fetch.out.items}}"
as = "row"
params = { text = "{{row.title}}" }

# 3) 拆成多步：顺序固定，还能各自设 on_error
[[flows.demo.steps]]
id = "push"
entry = "notify:push_text"
on_error = "continue"
params = { text = "{{steps.digest.out.text}}" }

[[flows.demo.steps]]
id = "save"
entry = "archive:save_note"
params = { text = "{{steps.digest.out.text}}" }
```

`each` 展开时，**每一条都会跑**：某条模板渲染失败（例如 `{{item.title}}` 但这一条没有 `title`）或调用失败，
只记这一条，后面的条目继续调；全部跑完再判整步失败，失败项在 `details.failed_items` 里带 `index`。

## 常见报错

| 报错 | 原因 |
|---|---|
| `未知字段 ['timeou']` | 键名拼错；只允许表里列出的字段 |
| `引用了步骤 'x'，但它不存在或排在当前步骤之后` | 引用顺序写反了，或 id 写错 |
| `each 必须是一个整值模板` | `each` 写成了 `steps.a.out.items`，要包在 `{{ }}` 里 |
| `each 取到的不是数组` | 上游返回的不是列表；先确认字段名 |
| `步骤 'x' 失败了，输出不可用` | 上游步骤 `on_error="continue"` 但失败了，你却读了它的输出 |