# 01 运行时登记表

> 状态：草案（2026-12-21）。[总览](00-overview.md) 第 5.1、5.2 节的展开。代码位置都是 `main` 的 `ccb241e5e3` 上核过的。
> 2026-12-21 已定：默认内置（第 7 节，总览的第 6 件）；点名要的种类起不来时记成卡住，并给一个「改用家里的办」的按钮（第 6.4 节，总览的第 10 件）。
> 使魔自己怎么点种类（第 10 节，总览的第 11 件）2026-12-21 已定：按「登记了同伴」，做法见 [06](06-cross-kind-delegation.md) 第 4 节，放在第 5 个 PR。第一个 PR 只做宿主一侧的通路，不做第 10 节，不改给模型看的任何内容。

> 第 3 到 9 节由第 1 个 PR（#5141）做完，里面的「现在」指做之前。

## 1. 这份讲什么

把「内置加一个可选」的运行时登记改成任意多个，把宿主里按名字写的判断改成读能力表，让会话建立时就定下它是哪一种，让派子使魔可以点种类，把「装了 dsh 就默认走 dsh」改成默认内置。

不讲的：外部 agent 怎么接（[02](02-acp-runtime-and-catalog.md)），界面怎么读记录（[03](03-session-journal-and-stream.md)）。

做完这一份，系统里仍然只有内置和 dsh 两种，但加第三种不用再改宿主。

## 2. 现在的样子

| 事 | 现状 | 位置 |
|---|---|---|
| 登记 | `Runtimes` 里有 `_drivers` 字典，但构造时只收一个 `driver`，另存成单数的 `installed_driver` | `nekopower/host/runtimes.py:61,75-82` |
| 唯一的可选驱动从哪来 | `installation_driver()` 里写死 `DshDriver` | `nekopower/runtime_drivers.py:162-168` |
| 认不出名字时的能力 | 只有 `dsh` 拿到 dsh 的能力表，其余一律当内置 | `runtime_drivers.py:138-147` |
| 锁 | 一把 `_driver_lock`，选可选驱动和停掉它共用 | `runtimes.py:84,181,242` |
| 退避 | `last_error`、`_failed_at`、`_preference_probe_failed` 各一份，不分驱动 | `runtimes.py:85-87,140-143` |
| 选哪个 | `owner = begun_in or parent_runtime`；没装可选的、或 owner 不是它，就内置；否则看 `wanted()`（已装且偏好是 `auto`） | `runtimes.py:195-222`，`nekopower/dsh/install.py:74,227-229` |
| 偏好 | 两档 `auto`、`builtin`，默认 `auto`，存在 dsh 安装目录的 `settings.json` | `install.py:74,208-225` |
| 谁能指定 | 没有人。召唤使魔、派子使魔的工具、派发接口都没有这个入参 | `app/agent_server/api_console.py:1078-1104`，`config/prompts/prompts_nekopower_tools.py:604` 起 |
| 子使魔 | 从台账读父委托的 `runtime` 当 `parent_runtime` | `nekopower/host/task_agents/manager.py:1315-1321` |
| 能力表 | 8 个字段 | `runtime_drivers.py:49-66`，dsh 的取值在 `nekopower/dsh/provider.py:49-58` |

宿主里已经有约 14 处改成了读能力表，还有守卫测试盯着（`tests/unit/nekopower/test_runtime_drivers.py`）。剩下按名字写的见第 5 节。

## 3. 登记表改成什么样

### 3.1 结构

`Runtimes` 构造时收一组驱动，不再有 `driver`、`dsh`、`dsh_factory` 三个入参里的单数含义。

| 现在 | 改成 |
|---|---|
| `installed_driver`（单个或 None） | `optional_drivers()`：除内置外登记的全部，按登记顺序 |
| `optional_name` | 删掉。原来用它的三处各自知道自己说的是哪一个（见第 5.2 节） |
| `driver_for(name)` | 保留这个名字和语义（内置返回 None），实现改成查字典 |
| `last_error`、`_failed_at`、`_preference_probe_failed` | 每个驱动一份，收进 `_DriverState`；`refused(name, reason)`、`last_error_of(name)` |
| `_driver_lock` 一把 | 每个驱动一把。选 A 种和停 B 种互不相干 |
| `retire(in_use, then, clear=)` | `retire(name, in_use, then, clear=)` |
| `installation_driver()` 返回一个 | `shipped_drivers(...)` 返回一组：dsh，加上种类目录里的各家（02） |
| `recorded_capabilities(name)` 只认 dsh | 查一张「名字 → 能力表」的静态表，由各驱动模块登记；不需要驱动已安装 |

`recorded_capabilities` 对认不出的名字现在返回内置的能力（`runtime_drivers.py:147`），意思是「宿主读得到它的记录」。有了外部种类以后这不对：一种被卸掉的外部种类留下的会话，宿主读不到。改成三种情况：

- 空或 `builtin`：内置的能力。
- 静态表里有：它登记的能力。
- 其余：`UNKNOWN_CAPABILITIES`，`owns_transcript=True`，别的能力全关。

这会改变一种现有情形：台账里 `runtime` 是个认不出的名字的旧会话，以前被当成内置能读，以后显示「读不到」。台账里当时只可能有 `builtin` 和 `dsh` 两个值，所以实际不受影响。现在还有种类目录里各家的名字，它们没装也查得到能力（`shipped_capabilities`）。

### 3.2 锁和并发

现在那把锁保证的是：一件委托选中 dsh 并把自己记成 dsh 的使用者之前，卸载不会把 dsh 的程序换掉（`runtimes.py:229-252` 的说明）。分成每个驱动一把以后这条保证不变，要守住的只有一点：`choose` 返回以后、调用方把 `session.runtime_name` 记上之前不让出控制权。现在就是这样写的（`nekopower/host/task_agents/scheduling.py:1247` 的注释「Uninstall/replace must see this commission before … yields」），改的时候这一段不动。

`manager.stop_dsh` 和 `service._end_dsh_for_its_plugins` 改成按名字的 `stop_runtime(name, …)`，见第 8 节。

## 4. 能力表补哪些位

现有 8 个字段不动。新加的每一位都取「内置是什么」当默认值，这样内置的能力表仍然是 `RuntimeCapabilities()`。

| 新字段 | 默认（内置） | dsh | 意思 | 宿主哪里读 |
|---|---|---|---|---|
| `native_tools` | `False` | `True` | 工具是运行时自己的，宿主只听说，不替它执行 | `callbacks.py:432`、`:695` |
| `redirect` | `True` | `False` | 能软打断当前这一轮并马上换方向 | `steering.py:840` |
| `ephemeral_ask` | `True` | `False` | 能做零工具、不留记录的旁问 | `steering.py:901`、`:1065` |
| `steer_mid_turn` | `True` | `False` | 插的话能在这一轮下一次请求模型前送到（否则排到这一轮结束） | `delegation.py:1966`（优雅收尾） |
| `host_compacts` | `True` | `False` | 宿主可以叫它压缩：闲置压缩、换模型前预压缩、压缩命令 | `idle_compact.py:393`、`scheduling.py:1253` |
| `images` | `True` | `False` | 派活时能带图片 | 目前只有种类页读；给使魔派活还不传图 |
| `gateway` | `True` | `True` | 给它的会话递宿主的网关（插件、MCP 服务、设备），并在给它的说明里提到这些。第 4 个 PR 补的：外部种类这一期不递网关（[02](02-acp-runtime-and-catalog.md) 第 6.2 节），填 `False`，宿主就不发网关令牌、说明里也不提，免得告诉它有它拿不到的工具 | `scheduling.py` 准备网关的那一处 |
| `resume` | `True` | `True` | 进程没了以后还能接上原来的对话 | `scheduling.py:1493` |
| `usage` | `"full"` | `"full"` | 报什么用量：`full`（每次请求的 token）、`context`（只有上下文占用）、`none` | 用量上限、看板（02 第 8 节） |
| `asks_before` | `"every_tool"` | `"every_tool"` | 哪些操作会先来问：`every_tool`、`writes_and_commands`、`none` | 界面和召唤时的说明。宿主只在一处看它：请同伴做只读的活时，工具是自己的、又什么都不先问（`none`）的种类不请（`partner_work.py` 的 `_keeps_to_reading`） |
| `model_route` | `"host"` | `"forwarded"` | 模型请求谁发：`host`（我们的模型层）、`forwarded`（它发、经我们的本机转发）、`own`（它自己的账号） | 额度、`unsupported_reason`、界面 |

四点说明：

- 「能不能分叉」不单加一位，仍然读 `owns_transcript`：分叉靠宿主复制记录，记录不在宿主手里就不能（`delegation.py:1389`、`forks_beside.py:417,1429` 已经这样写）。
- `tried`（2026-12-24 加）：在真机上试没试过。没试过的，`asks_before` 只是照它的文档填的，界面写「还没试过」，不写它会先问。
- `asks_before` 是如实告知，不是开关。dsh 靠守卫插件做到每个工具都问，所以是 `every_tool`。这里问的是宿主，不是用户：工作目录里的读写宿主默认直接放行（写 `.git/hooks` 这类高风险的地方例外，每次都问），界面上不能写成「每一步都先问你」。
- 内置的能力表要补一个 `has_transcript`（查 `transcript.jsonl` 在不在）。现在只有它没有这个探测，所以 `types.py:1034-1035` 得按名字单写一支。

`usage`、`asks_before`、`model_route`、`resume` 这四位在这一份里只有内置和 dsh 两组取值，真正分出差别是接进外部种类以后。先在这一步加，是为了界面和 02 有地方读。

### 4.1 先补位，再放开

dsh 驱动的方法签名比 `AgentRuntime`（`nekopower/runtime/core.py:46-130`）窄：

| 方法 | 协议里的签名 | dsh 现在 | 位置 |
|---|---|---|---|
| `prompt` | 有 `images` | 没有这个参数 | `nekopower/dsh/driver.py:1677-1679` |
| `abort` | 有 `keep_queue`、`spare_background_jobs` | 只收 `session_id` | `driver.py:1706` |
| `fork` | 有 `pending_tool_call_id` | 没有 | `driver.py:1731-1733` |
| `compact` | 有 `sidecar`、`expires_at` | 只收 `session_id` | `driver.py:1738` |
| `redirect`、`ask_ephemeral`、`cancel_ephemeral` | 有 | 整个方法没有 | — |

现在不出错，是因为宿主在调用前按名字挡住了。顺序必须是：

1. 能力表加字段，内置和 dsh 各填上。
2. dsh 驱动把签名补齐到协议的样子。不支持的参数收下不用；不支持的方法照 `fork`、`compact` 现在的做法，回一个 `error` 事件（`driver.py:1736,1740`）。
3. 宿主里按名字的判断逐处换成读能力（第 5 节）。
4. 登记表改成多个（第 3 节）。
5. 加显式指定（第 6 节）。

第 2 步做在第 3 步之前，换判断时哪怕漏了一处，得到的也是一条被拒的事件，不是 `TypeError`。

## 5. 按名字写的地方，逐条怎么改

### 5.1 名字分支

`nekopower/host/task_agents/` 里带 `RUNTIME_BUILTIN` 的行，去掉 import 以后我数到 20 行（调研报告写的是 22 处，差在怎么数同一段里相邻的两行）。

| 位置 | 现在 | 改成 |
|---|---|---|
| `callbacks.py:147-150` | 不是内置就当没有活着的会话；是内置就伸手进 `_core._sessions` 看后台任务 | 运行时提供 `live_view(session_id)`（见 5.3），没有这个方法的返回 None |
| `callbacks.py:432` | 不是原生调用、又不是内置、又不是 `web_fetch`，就不准 | `caps.native_tools` |
| `callbacks.py:695` | 内置走 `check_builtin`，其余走 `check_native` | `not caps.native_tools` 走前者 |
| `steering.py:840` | 不是内置就不改向 | `caps.redirect` |
| `steering.py:901` | 不是内置就报「旁问只在内置里有」 | `caps.ephemeral_ask`；报错文字不提名字 |
| `steering.py:1065` | 活着且是内置才用旁问 | `caps.ephemeral_ask` |
| `steering.py:1450-1454` | 伸手进 `_core._sessions` 拿上下文分项 | `live_view(session_id)` |
| `delegation.py:1570` | 没记运行时或是内置，就按老收据探 | `not caps.owns_transcript` |
| `delegation.py:1966` | 是内置才做优雅收尾 | `caps.steer_mid_turn` |
| `forks_beside.py:1558` | 副本一律记成内置 | 记成来源会话的运行时。能走到这里说明来源的记录在宿主手里，今天只有内置 |
| `idle_compact.py:393` | 不是内置就不做闲置压缩 | `caps.host_compacts`（按台账里记的名字查能力） |
| `manager.py:903` | `_runtime` 属性返回内置实例 | 留着，改名 `_builtin_runtime`。这是「取内置」，不是分支 |
| `manager.py:912` | 还没在哪开过的会话，对内置说话 | 留着。这是默认值 |
| `manager.py:1314` | `builtin_only` 时直接返回内置 | 并进选择规则（第 6.3 节） |
| `scheduling.py:1253` | 这次在内置、上次也在内置，才做换模型前的预压缩 | `caps.host_compacts and begun_in == runtime_name` |
| `scheduling.py:1487` | 可选的没开成，换内置当场接手 | 留着，写成 `self._runtimes.fallback()`。兜底的是哪一种只在登记表里定 |
| `types.py:1034-1035` | 是内置就查 `_in_builtin` | 删掉这一支；内置补了 `has_transcript` 以后，上面那支通用的就管它 |
| `runtime_events.py:1584` | 事件里写死 `"runtime": RUNTIME_BUILTIN` | 写这件委托现在所在的运行时名字 |

`nekopower/host/runtimes.py` 和 `nekopower/runtime_drivers.py` 里的：

| 位置 | 改成 |
|---|---|
| `runtimes.py:96` `optional_name` 缺省返回 `dsh` | 删 |
| `runtimes.py:199-205` | 见第 6 节 |
| `runtime_drivers.py:143` | 查静态表（第 3.1 节） |
| `runtime_drivers.py:156` `legacy_transcript_reason` 只探 dsh 的收据 | 留着。它管的是「台账里没写归属的老会话」，老会话只可能是这两种 |
| `runtime_drivers.py:166-168` | `shipped_drivers()` |
| `runtime_drivers.py:189` `plugin_command_owner` | 留着。能解析这种命令的只有 dsh，这是 dsh 自己的产品面 |

### 5.2 「只有一个可选驱动」的写法

| 位置 | 现在 | 改成 |
|---|---|---|
| `callbacks.py:372`、`:701` | `driver_for(session.runtime_name)` | 不用改，`driver_for` 的实现改了就行 |
| `callbacks.py:646-650` | 装了可选驱动才查插件命令归谁 | 去掉「装了才查」那个条件，直接 `driver_for(owner)` |
| `manager.py:926` `dsh_runtime` | `get(optional_name)` | `runtime_instance(name)` |
| `manager.py:937` `stop_dsh` | 按 `optional_name` 停 | `stop_runtime(name, …)`；`stop_dsh` 留成一行转调 |
| `scheduling.py:1213` | 拿唯一的可选驱动算 `builtin_only` | 按「这次打算去的那一种」的能力算（第 6.3 节） |
| `scheduling.py:1249` | `driver_for(runtime_name)` | 不用改 |
| `scheduling.py:1449` | `"wanted": begun_in or optional_name` | 先由 `destination` 定出去哪、凭什么定的，再交给 `choose`；写 `destination` 给的名字 |

### 5.3 两处伸手进内置运行时内部的地方

`callbacks.py:149-150` 和 `steering.py:1450-1452` 都是 `getattr(builtin, "_core", None)` 再取 `_sessions`。一处要知道「这个会话还有没有活着的后台任务」，一处要「此刻精确的上下文分项」。

收口办法：运行时实例可以有一个可选方法 `live_view(session_id)`，返回一个只读对象，上面有 `background_activity()` 和 `context_breakdown()`。内置的进程内运行时实现它，把现在那两段读内部字段的代码搬进去；别的运行时没有这个方法。宿主统一写成 `getattr(runtime, "live_view", None)`，拿不到就走现有的慢路径。不加能力位：有没有这个方法本身就是答案。

## 6. 选哪一种

### 6.1 顺序

| 先后 | 依据 | 说明 |
|---|---|---|
| 1 | 会话已有归属 | 台账的 `sessions.runtime` 加会话目录里的收据（`runtimes.py:109-123`）。有就回原处，不看别的 |
| 2 | 显式指定 | 新加的 `sessions.wanted_runtime`（见 6.2） |
| 3 | 父使魔的 | 子委托没有显式指定时，跟父委托所在的那一种（现状，`manager.py:1315-1321`） |
| 4 | 默认 | 用户设置里的「新活默认给谁」，默认 `builtin`（第 7 节） |

`sessions.runtime` 现在的意思是「上次在哪跑的」，没说过话的会话这一列不算数（`types.py:1022-1036`）。所以「用户选了哪一种」要另存一列，不能借它。

### 6.2 显式指定从哪进来

| 入口 | 改哪里 | 给谁看的东西变不变 |
|---|---|---|
| 召唤使魔 | `POST /console/familiars` 的请求体加 `runtime`（后来又加了 `account`、`partners`，见 07、06）（`api_console.py:1078-1104`）→ `host.open_session(…, runtime=)`（`nekopower/host/service.py:2256`）→ 建会话时写 `wanted_runtime` | 不变 |
| 职能模板绑定 | 模板加一个可选字段 `runtime`（`nekopower/host/templates.py:195-229`），按这个职能建会话时当作显式指定。用户在召唤时另选了的，以用户的为准 | 不变 |
| 派子使魔 | 见第 8 节 | 变，见第 10 节 |
| 她派活 | 不加。她的派发工具仍然不带这个参数；任务大脑把活交给哪只使魔照旧，那只使魔是哪一种由它的会话决定 | 不变 |

「她派活时能不能点种类」不做的理由：总览定了不改她和任务大脑之间的派工方式；她记不住种类名，和记不住委托号是同一个道理。

### 6.3 `builtin_only` 的两条规则并进来

现在有两条把会话钉在内置的规则（`scheduling.py:1212-1231`）：

- 职能限了请求数（`max_requests`），而可选驱动不会数请求。
- 用户给这个职能单配了模型，而可选驱动不支持每个会话各用各的模型。

两条都是拿「唯一的可选驱动」的能力算的。改成对「这次打算去的那一种」算：

- 打算去的那一种是按第 3、4 条（跟父、默认）得来的：不满足就落到内置，不记原因。和现在一样。
- 打算去的那一种是显式指定的：在指定的那一刻就拒掉，把原因告诉指定的人。召唤使魔时，界面上这种职能配不上的种类不可选，旁边写为什么；派子使魔时，工具当场报错。

### 6.4 起不来怎么办

现在的规矩是可选驱动起不来就由内置接手，台账记一条 `runtime_fallback`（`scheduling.py:1445-1450,1478-1492`）。分两种情形：

| 情形 | 起不来时 |
|---|---|
| 隐式得来的（跟父、默认） | 照旧：内置接手，记原因。只是没装的不记 |
| 已有归属、原来那种没了 | 照旧：内置从头办，记原因（总览 5.1） |
| 显式指定的顶层会话 | 不换种类。这件委托记成卡住，原因写明是哪一种起不来 |
| 显式指定的子使魔 | 工具当场报错，父使魔自己决定是自己做还是换一种 |
| 卡在账号上的（要重新登录、账号没了、额度用完，或分不清是没登录还是断网） | 不管种类怎么得来的，都记成卡住，不换内置 |
| 接着办用户在别处开的会话 | 不换种类，记成卡住 |

显式指定的两行是这份设计新定的：用户点名要某一种，换成别的再办一遍，花的是另一份钱，结果也不是他要的。负责人不同意的话，把那两行改成和第一行一样即可，不影响别处。最后两行是接进外部种类和多账号时加的。

## 7. dsh 从「装了就替代」改成「可选的一种」

> 已定（2026-12-21）：默认内置。

| 事 | 现在 | 改成 |
|---|---|---|
| 偏好的意思 | 「新任务用哪个运行时」：`auto`（装了 dsh 就用）或 `builtin` | 「新活默认给哪一种」：值是一个运行时的名字，默认 `builtin` |
| 存哪 | dsh 安装目录的 `settings.json`（`install.py:208-225`） | 宿主自己的设置里。卸掉某一种不该连默认值一起带走 |
| 旧值 | — | 读到 `auto` 当 `builtin`；读到 `builtin` 还是 `builtin`。不写迁移代码，旧文件留着不读 |
| `wanted()` | 已装且偏好是 `auto` | 没有了：默认给谁由 `Runtimes.default_name` 读，装没装在 `choose` 里看 |
| 已经在 dsh 上的会话 | 接着在 dsh | 不变（第 6.1 节第 1 条） |
| 想用 dsh 的 | 装了就是 | 召唤使魔时选 dsh，或者把默认值改成 dsh |

界面文案要改的：`frontend/plugin-manager/src/i18n/power/zh-CN.ts:215-218`（「新任务用哪个运行时」那一组）、`:223`（「可选的第二个运行时」）、`:235`、`:241`，以及另外七种语言的同名键。运行时页从「dsh 的安装页」变成了「一张种类的列表」（`components/power/runtime/RuntimeKinds.vue`）。

对已经装了 dsh 的用户，这是一次行为变化：更新以后，新开的委托回到内置，直到他自己选 dsh。发版说明里要写。

**负责人要保留现状的话**：默认值那一档保留 `auto` 的语义，只对 dsh 生效（「装了 dsh 就用 dsh」），其余各种仍然要显式选。改动只在 `default_name` 一处。

## 8. 派子使魔跨种类

机制不变：子使魔是宿主建的一件子委托加一个会话，结果作为一条消息回到父使魔（`nekopower/host/task_agents/delegation.py:1434-1505`，回传在 `runtime_events.py` 的 `_tell_parent`）。

| 步骤 | 改什么 |
|---|---|
| 工具 | 见第 10 节的两个做法 |
| 宿主回调 | `_cb_subagent_start`（`delegation.py:1350` 起）读到种类名后先核对：这一种登记了、装了、配得上要的职能（6.3）。不满足就抛给模型看的错误 |
| 记账 | `_start_child` 现在把选中的职能放进随委托建立的 `preset` 事件（`delegation.py:1467-1488`）。种类同样放进去，建会话时读出来写 `wanted_runtime` |
| 选择 | 第 6.1 节第 2 条先于第 3 条，所以点了种类的子使魔不再跟父 |
| 回传 | 不变。父在内置时，结果在它这一轮的间隙就能送到 |
| `fork: true` | 和点种类互斥。带着对话的只读副本只能是父自己那一种 |

上限都不变：子使魔不能再派（`delegation.py:1360-1361`）；项目老大名下同时在干的不超过 `TEAM_MAX_WORKING`（`delegation.py:1370-1379`）；全局同时干活的上限照旧。

**父是外部种类时**：它一轮中途收不到话（`steer_mid_turn` 为假），子使魔的结果要等它这一轮结束才到。dsh 现在就是这样（`nekopower/dsh/host_tools.py:42-45`）。外部种类当父还要它能用我们的工具，放到 02 定；这一份只保证宿主这一侧不拦。

## 9. 接口和服务层的 dsh 专名

| 现在 | 改成 | 旧的留不留 |
|---|---|---|
| `NekoPowerHost.dsh_status/install_dsh/uninstall_dsh/set_dsh_preference/dsh_plugins`（`service.py:2093-2117`） | `runtime_status(name)`、`install_runtime(name)`、`uninstall_runtime(name)`、`set_default_runtime(name)`；`dsh_plugins` 不泛化（只有 dsh 有插件） | 旧方法留成一行转调，等控制台换完再删 |
| `/console/runtime`、`/console/runtime/preference`、`/console/runtime/dsh/*`（`api_console.py:276-380`） | 新增 `/console/runtimes`（列出每一种：名字、装没装、版本够不够、能力表、最近一次起不来的原因、有几个会话在里面、有几个账号）、`/console/runtimes/{name}`、`/console/runtimes/{name}/install` 等、`/console/runtimes/{name}/accounts` 一组（07）、`/console/runtimes/default` | 旧路由留着，等前端换完再删。喵能力没上线前不留长期兼容 |
| `manager.dsh_error`、`dsh_runtime`、`stop_dsh`（`manager.py:915-938`） | `last_error_of(name)`、`runtime_instance(name)`、`stop_runtime(name)` | 同上 |
| 构造参数 `dsh`、`dsh_runtime_factory`（`manager.py:152-153`，`runtimes.py:62-63`） | 一个 `drivers` | 测试里大量在用，留着当便捷写法，内部转成 `drivers` |

能力表通过 `/console/runtimes` 整张交给前端。前端「不是 builtin 就当 dsh」的两处（`FamiliarsPane.vue`）已改成读这张表。

## 10. 消耗

这一份不新增模型调用。会改变给模型看的内容的只有一处：让使魔能点种类。两个做法：

| | 甲：`subagent` 工具加一个参数 | 乙：放进「用到才加载」的 `agents` 组 |
|---|---|---|
| 做法 | 工具定义里多一个字符串参数 `runtime` 和一句说明 | `more_tools` 的 `agents` 组里加一个工具，参数是种类加上原来那几项 |
| 每次请求多带 | 约 45 token（估，实现时量），所有带 `subagent` 工具的会话都付 | 0 到约 10 token（这一组那行介绍里多几个词，估） |
| 用的时候 | 不多一次请求 | 第一次用要先读这一组的说明，多一次模型请求 |
| 可用的种类名怎么让它知道 | 两种做法一样：写进这件委托开头的那条消息，只在装了别的种类时才写，每种一行（约 15 到 25 token，估）。工具定义本身不随安装变化，不破坏已有会话的缓存 | |

建议乙。跨种类派活是偶尔用的，照「给使魔加工具默认按用到才加载想」的规矩办。两种做法都要负责人点头才动（给模型看的内容变了）。实现时把定下来那种的前后 token 数量出来写进 PR。

没装任何别的种类的用户：甲多付那约 45 token；乙多付那行介绍里的几个词，委托开头的消息不变。

## 11. 测试

**断言会变的**

- `tests/unit/nekopower/test_host_runtimes.py`（17 条）：`choose` 的选法。「装了且没关就走 dsh」那几条改成「默认值是它才走它」。
- `tests/unit/nekopower/test_host_dsh_wiring.py`（50 条）：凡是靠「装了就走 dsh」把委托送进 dsh 的，改成先把默认值设成 dsh 或者显式指定。子使魔跟父的那几条不变。
- `tests/unit/nekopower/test_dsh_install.py`：偏好的读写挪了地方。
- `tests/unit/nekopower/test_runtime_drivers.py`：可选驱动「可替换」的那几条，改成「可以同时登记两个」。

**新加的**

- 登记两个可选驱动：各自的退避互不影响；停一个不挡另一个的选择；一个起不来不影响另一个。
- 选择顺序四级各一条，加上 6.3 的两种拒绝、6.4 的四种起不来。
- 认不出的名字拿到 `UNKNOWN_CAPABILITIES`。
- dsh 补齐签名后，每个它不支持的命令回的是 `error` 事件。
- 子使魔点种类：记账、不跟父、和 `fork` 互斥、配不上职能时报错。

**守卫测试怎么扩**

原来两条盯的是个别文件。后一条扩成了 `test_the_host_goes_by_what_a_runtime_can_do_and_not_by_its_name`，对 `nekopower/host/task_agents/` 整个目录扫源码：除了一张写明理由的名单（`manager.py` 取内置实例的那两处、`forks_beside.py` 的副本、`runtimes.fallback()`），不许出现和 `RUNTIME_BUILTIN`、`RUNTIME_DSH` 的相等比较。名单只减不加。

## 12. 设计稿里要跟着改的句子

`docs/design/nekopower-rewrite.md`：

| 位置 | 现在写的 | 要改成 |
|---|---|---|
| 第 2 节，`:45` | 运行时两个；dsh「装了就替代内置的」 | 任意多种；内置必有；别的都是可选的一种 |
| 第 4 节结构图，`:107-110` | 只画了内置驱动和 dsh 驱动 | 画成登记表 |
| 第 9 节，`:729` | 「装了就替代内置运行时」 | 同上 |
| 第 9.1 节，`:743` | 登记内置驱动和「一个可选驱动」，「暂不做第三方驱动发现」 | 登记任意多个；目录见 02 |
| 第 9.1 节，`:761` | 新委托在装了 dsh、偏好是 `auto` 时用 dsh | 按第 6.1 节的四级 |
| 第 9.1 节，`:765` | 子使魔跟派它的那只用同一个运行时 | 没点种类时跟，点了按点的 |
| 第 10 节 `:849`、第 4 节 `:112` | 「两个运行时都用 MCP 客户端连它」「两个运行时共用」 | 去掉「两个」 |
| 第 15 节，`:2075` | 待定：装了 dsh 以后可以不卸载就选回内置 | 这一份定了，从待定里划掉 |
| 第 17.7 节，`:2752` | `subagent` 的 `preset`「两种运行时都能点职能」 | 补上点种类的那一段 |

行号是调研报告给的，改设计稿时再对一遍。

## 13. 没验证的

- 所有结论都来自读代码，没有跑过任何测试。
- 第 5.1 节的表是按 grep 的结果逐处读上下文写的；实现时以「把常量名改掉以后哪里编不过」为准再对一遍，别只信这张表。
- 给 `prompt` 传图片的调用点没有列全。
- 第 10 节的 token 数都是估的。
- 每个驱动一把锁以后，`service.py` 里跨「停运行时」和「改插件」的那几条路径（`_end_dsh_for_its_plugins`）有没有隐含地靠同一把锁排队，没有逐条走过。
- 职能模板里 `runtime` 写了不合法的名字，读模板时报 `TemplateError`；用户怎么在界面上看到这个错，没有逐处看过。
