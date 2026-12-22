# 02 通用 ACP 运行时和种类目录

> 状态：草案（2026-12-21）。[总览](00-overview.md) 第 5.2、5.3 节的展开，建立在 [01](01-runtime-registry.md) 之上。
> 我们这边的代码位置是在 `main` 的 `ccb241e5e3` 上核过的。各家 agent 的事实来自 2026-12-21 的公开资料调研，**没有在真机上连过任何一家**；凡是没查到的都标了「未核实」。
> 标「待定（第 N 件）」的地方按总览第 8 节的建议写。

## 1. 这份讲什么

一个驱动接所有讲 ACP（Agent Client Protocol）的 agent，加一张目录记每一家的差别。做完以后，接一家新的 agent 是往目录里填一条记录，最多再写几十行这一家特有的启动配置。

首批八家：OpenCode、Claude Code、Codex、Qwen Code、Kimi Code、CodeBuddy、Qoder 七家在 ACP 官方登记表上；ZCode 不在，单独处理（第 11 节）。

## 2. 现有的东西哪些能直接用

| 模块 | 行数 | 结论 | 依据 |
|---|---|---|---|
| `nekopower/dsh/acp.py` | 550 | 整个搬走。它只管起子进程和按行收发 JSON-RPC，模块说明自己写着「knows nothing of dsh」 | `acp.py:15-33` |
| `nekopower/dsh/driver.py` | 1815 | 约一半通用。下表按段标 | 调研 02 第 4.2 节，逐段抽查过 |
| `nekopower/dsh/host_tools.py` | 392 | 把宿主工具包成 MCP 服务，通用 | `host_tools.py:15-48` |
| `nekopower/dsh/endpoint.py` | 467 | 本机回环监听。`/model/v1`、`/tools/mcp` 通用，`/internal/plugins` 是 dsh 的 | `endpoint.py:58-63` |
| `nekopower/dsh/forward.py` | 547 | 本机模型转发。做法通用，但只转一种模型接口 | `forward.py:81-93` |
| `nekopower/dsh/download.py` | 124 | 按大小和 SHA-256 校验的下载，通用 | 调研 02 第 6 节 |
| `nekopower/dsh/profile.py`、`plugins.py`、`pnpm.py`、`plugin_command.py`、`install.py` | — | dsh 自己的：守卫插件、插件管理、安装布局 | — |

`driver.py` 分段：

| 段 | 行 | 去向 |
|---|---|---|
| 事件分发、汇报、进程没了的处理、闲置回收 | 419-435、500-516、742-805 | 通用驱动 |
| 会话的开、关、忘、排队、发话、叫停 | 1204-1323、1440-1500、1560-1815 | 通用驱动 |
| `_open` 里的 `session/resume`、`session/new`、挂 MCP 服务 | 1325-1418 | 通用驱动 |
| `_on_notification` 里对 `agent_message_chunk`、`tool_call`、`tool_call_update` 的处理 | 819-926 | 通用驱动，改成读标准字段（第 5 节） |
| 会话对照文件的读写 | 258-302 | 通用驱动，文件里不再写 dsh 的版本号 |
| 握手 | 679-699 | 通用驱动重写（第 4 节） |
| 守卫插件相关：`_on_stderr`、`_on_request` 里的保留调用号、`_decide` 按 dsh 工具名归类 | 734-740、1013-1111、1113-1200 | 留在 dsh |
| 转发相关：`_on_usage`、`_on_local_reply`、`_on_window`、按槽位绑模型名 | 437-498、1344-1357、1423-1428 | 留在 dsh，接口抽出来给以后「走我们转发」的种类用 |
| 按窗口大小分进程、认 dsh 的报错文字 | 242-255、305-313 | 留在 dsh |

## 3. 包结构

```
nekopower/acp/
  connection.py     从 dsh/acp.py 原样搬来
  driver.py         通用驱动：实现 AgentRuntime 的全部方法
  handshake.py      协商版本，把对面声明的能力读成能力表
  updates.py        session/update 的每一种 → 运行时事件
  permissions.py    工具归类，权限请求怎么答
  bridge.py         标准输入输出 ↔ HTTP 的 MCP 转接小进程
  catalog.py        种类目录：数据和读它的函数
  provider.py       每条目录记录 → 一个 InstalledRuntimeDriver
nekopower/dsh/
  driver.py         继承通用驱动，只留守卫、转发、槽位那几样
  acp.py            留一行从新位置再导出，旧的 import 不断
```

**怎么保证 dsh 的行为不变**

- 通用驱动里凡是 dsh 现在有而别家没有的步骤，都做成可以被覆盖的方法：起进程前写什么配置、握手后等不等守卫、权限请求先过哪些特例、怎么归类工具、开会话后设不设模型选项。dsh 的驱动覆盖这些方法，默认实现是通用的做法。
- 先搬再改：第一步只挪位置、拆方法，`tests/unit/nekopower/test_dsh_driver.py`（88 条）、`test_dsh_grant_wire.py`、`test_dsh_device_compaction_wire.py` 一条断言都不改、全绿，才开始写通用驱动自己的逻辑。
- dsh 的握手要求（必须有续接、关闭、HTTP 挂工具，必须等到守卫报到，`driver.py:688-699`）留在 dsh 的覆盖里，一条不放松。

## 4. 握手

`initialize` 时声明协议版本 1。我们不替 agent 读写文件、不给它终端，和现在一样（`driver.py:683`）。

对面在回答里声明的能力，读成 01 的能力表和驱动内部用的几项：

| 对面声明 | 读成 | 没有时 |
|---|---|---|
| `sessionCapabilities.resume` | `resume=True` | 看有没有 `loadSession`；都没有就 `resume=False`：进程一没，这个会话接不上，下一件事从头开 |
| `loadSession` | 驱动内部：续接时用 `session/load`，回放的历史不当成新事件（第 10 节） | — |
| `sessionCapabilities.close` | 关会话时发 `session/close` | 不发。回收靠关进程 |
| `sessionCapabilities.list` | 驱动内部：能列出它自己的历史会话（总览第 8 节第 3 件用） | 不能 |
| `mcpCapabilities.http` | 我们的工具用 HTTP 递 | 用转接小进程（第 6 节） |
| `promptCapabilities.image` | `images=True` | `images=False` |
| 回的协议版本不是 1 | — | 这一种不能用，原因记下来给界面 |

不能用的只有两种情形：协议版本对不上；`session/new` 本身失败。别的都是降级。

目录里可以对某一家覆盖读到的能力（比如它声明了却不好用）。覆盖只能往少里改，不能给对面没声明的能力。

## 5. 权限

> 待定（第 4 件）。下面按建议写：尽量让它都来问，并如实告诉用户这一种哪些操作不会先问。

### 5.1 来问的怎么答

现在的写法只认 dsh 的固定选项号 `allow-once`、`reject-once`（`driver.py:107-109,1020-1025`），别家的选项号不叫这个就一律拒。改成按选项的 `kind` 选：

| 宿主的决定 | 选哪个 | 没有这种选项时 |
|---|---|---|
| 允许（本次、本会话、始终，三种在对面看都一样） | `kind` 是 `allow_once` 的 | 拒绝。不替对面选 `allow_always` |
| 拒绝 | `reject_once` 的 | 回 `cancelled` |
| 这一轮被叫停了 | 回 `cancelled` | — |

「始终允许」「仅本会话允许」仍然只记在宿主（`nekopower/host/permissions.py`）。对面每次都来问，宿主查到有效的授权就直接答允许，不打扰用户。从不选对面的 `allow_always`：那样授权就记到了对面，宿主撤不回来。

### 5.2 怎么归类

现在工具名取的是 `tool_call.title`，归类靠 dsh 的八个工具名（`driver.py:851,1125-1131`）。别家的 `title` 是给人看的一句话，这条路不通。改成读标准字段：

| ACP 的 `kind` | 再看 | 宿主的权限类别 |
|---|---|---|
| `read`、`search` | `locations` 里的路径在不在工作目录里 | `workdir_files` 或 `outside_read` |
| `edit`、`delete`、`move` | 同上 | `workdir_files` 或 `outside_write` |
| `execute` | `rawInput` 里的命令（拿得到就给用户看全文） | `run_command` |
| `fetch` | `rawInput` 里的地址 | `other`，问 |
| `think`、`switch_mode` | — | 放行，不问 |
| `other`，或者没给 `kind` | — | `other`，问 |

类别就是宿主现有的五种（`nekopower/host/task_agents/callbacks.py:430`）。没给 `locations` 的读写按工作目录外算：宁可多问。

工具名另外记一份，优先用规范里和标题分开的工具调用名（2026-09 进入 v1），没有才用 `title`。它只用于显示和审计，不参与归类。

### 5.3 不来问的

多数 agent 只在写文件、跑命令时来问，读文件不问。我们拦不了它没来问的操作。能做的两件：

- 每一家启动成它自己最谨慎的模式，目录里写死（下表）。用户不能在我们这边把它调松。
- 能力表的 `asks_before` 如实填（真机验证后才填，验证前按 `writes_and_commands` 对待），界面在召唤这种使魔时写明「它读文件不会先问你」。

| 种类 | 最谨慎的模式怎么设 | 核实情况 |
|---|---|---|
| OpenCode | 不带 `--auto`；权限由 ACP 来问，有允许一次、始终允许、拒绝三项 | 配置文件里的权限项在 2.x 的写法未核实 |
| Claude Code | 默认模式（Manual）；不给 bypass | 适配器里模式的标识未核实 |
| Codex | 沙箱 `workspace-write`，审批不设成自动 | 适配器怎么传沙箱和审批档位未核实 |
| Qwen Code | 审批模式 `default`（另有 plan、auto-edit、auto、yolo） | `--approval-mode` 在 `--acp` 下是否生效未核实 |
| Kimi Code | 不带 `-y`、`--auto`；工具审批和它的「问用户」都走权限请求 | 模式的标识未核实 |
| CodeBuddy | 权限模式用默认档 | 取值未核实 |
| Qoder | 文档写 ACP 下有「默认」和「Bypass Permissions」两档，用默认 | 怎么选档未核实 |
| ZCode | 见第 11 节。它的无头命令默认是全放开的 | — |

**负责人选「不满足全都问的不接」的话**：目录里 `asks_before` 不是 `every_tool` 的种类不登记。按现有资料，八家都不满足，这一期就接不进任何一家。

### 5.4 它自己的工具归不归宿主的原生动作

dsh 有 `native_actions`：守卫让它的自带工具在执行前后各回调一次宿主，宿主因此能审计、能按收据授权（`nekopower/dsh/provider.py:57`）。外部种类没有守卫，`native_actions` 是 None，走的是 `check_native` 不带 `stock_tool` 的那一支（`callbacks.py:697-704`）。结果是：它来问的每一次都记进宿主的审计，没来问的没有记录。这一条写进给用户看的说明。

## 6. 我们的工具怎么递给它

### 6.1 传输

| 对面 | 怎么递 |
|---|---|
| 声明了 `mcpCapabilities.http` | 和 dsh 一样：`session/new` 的 `mcpServers` 里放 `type: "http"` 的条目，带这个会话的令牌（`driver.py:1367-1385`） |
| 没声明 | 放一条标准输入输出的条目，命令是我们的转接小进程，地址和令牌用它的环境变量给 |

转接小进程（`bridge.py`）只做一件事：从标准输入读一行 JSON-RPC，POST 到 `/tools/mcp` 或网关，把回答写回标准输出。它不认识任何工具。怎么让对面起得了它，照 `neko-dsh-plugin` 的现成做法：往一个目录里写一个可执行的小脚本（`nekopower/dsh/plugin_command.py:217` 起）。打包版里这个脚本指向什么，未核实。

我们的 MCP 服务只回 JSON、不发 SSE。各家的 HTTP 客户端认不认，未核实；不认的那一家也走转接小进程。

### 6.2 递哪些

| 工具 | 递不递 | 理由 |
|---|---|---|
| `report` | 递 | 结构化的汇报，交付物也靠它。对面不调也行：这一轮正常结束时最后一段话当结果 |
| `note_lesson` | 递 | 经验进使魔空间，和哪种运行时无关 |
| `web_search` | 递 | 我们的搜索后端，结果格式统一 |
| `web_fetch` | 不递 | 对面有自己的。dsh 那里关掉它自带的再换成我们的，是因为守卫能关；外部种类关不了 |
| 网关（neko 插件、MCP 工具、键鼠、浏览器） | 这一期不递 | 网关的工具有些要等用户点头，对面的调用等不了那么久（6.3）。等统一超时做完再放开 |
| 子使魔那一组 | 这一期不递 | 外部种类先只当子、不当父。当父要它中途收得到子使魔的结果，各家做法不一 |
| `ask_user_question` | 不递 | 和 dsh 同一个理由：对面的调用有时限，人什么时候答不一定（`host_tools.py:33-36`）。要问人就发一条 `waiting` 的汇报 |

### 6.3 调用超时

现在两个数都是 dsh 的：宿主工具单次 50 秒（`config/nekopower_settings.py:2749`），dsh 自己对 MCP 调用 60 秒就断。各家的上限未核实。

统一成一条规矩：目录里每一家写一个 `tool_call_seconds`（查不到就用 50）。一次调用到了这个时间还没完，宿主回一句「还在办，结果随后送到」，办完以后把结果作为一条新消息送进会话。这就是总设计稿第 9.1 节「已知的限制」里写了没做的那个补法，做了以后 dsh 也用它，网关才能放给外部种类。

## 7. 模型和账号

> 待定（第 5 件）。下面按建议写：先用它自己的。

### 7.1 两档

| | 甲：用它自己的 | 乙：走我们的转发 |
|---|---|---|
| 模型和 key | 用户在这一家自己配好、登录好的 | 我们「AI 服务」里配的；key 不交给它 |
| 我们做什么 | 只起它，不碰它的配置 | 用一份只属于我们的配置目录或环境变量起它，把模型地址指到本机转发 |
| 用量 | 只有它愿意报的 | 我们自己读，和内置一样全 |
| 能力表 | `model_route="own"` | `model_route="forwarded"` |
| 什么时候做 | 第二期 | 以后。逐家验证过才开 |

乙档不碰用户自己的全局配置：每一家在我们的数据目录下有一份自己的配置目录，起它的时候用环境变量指过去。这样用户平时在终端里用这一家，和我们起的这一家互不影响。和 dsh 现在的做法一致（dsh 的 home 在我们的目录里）。

### 7.2 逐家

| 种类 | 甲档靠什么 | 乙档可不可行 | 核实情况 |
|---|---|---|---|
| OpenCode | 它自己的 `opencode.json` 和登录 | 可行：配置里能写 OpenAI 兼容的提供方和地址 | 用哪个环境变量指定配置文件未核实 |
| Qwen Code | `~/.qwen/settings.json` 或它的登录 | 可行，最简单：`OPENAI_BASE_URL`、`OPENAI_API_KEY`、`OPENAI_MODEL` 三个环境变量 | 文档有写；没实测 |
| Kimi Code | `kimi login` 或它配的提供方 | 可能：有独立的配置目录 `KIMI_CODE_HOME`，提供方能加自定义地址 | 自定义提供方讲哪种接口未核实 |
| CodeBuddy | 它的登录 | 可能：`models.json` 里能写完整的 `/chat/completions` 地址 | 能不能换配置目录未核实 |
| ZCode | 它的登录或 `provider_config.json` | 可行：`ZCODE_PERSONAL_PROVIDER_CONFIG_FILE` 指到我们的文件，接口类型选 `openai-chat-completions` | 文档有写；没实测 |
| Codex | ChatGPT 登录或 `CODEX_API_KEY` | 现在不行：它讲 Responses 接口，我们的转发只讲 Chat Completions | — |
| Claude Code | 用户自己的登录或 `ANTHROPIC_API_KEY` | 现在不行：它讲 Anthropic Messages，转发不讲（`forward.py:87-88`） | — |
| Qoder | `qoder login` | 不行：自定义模型只能在它的向导里配 | — |

转发加 Responses 和 Messages 两种方言是以后的事，不在这次工程里。

### 7.3 Claude Code 的登录边界

Anthropic 的文档写明：未经批准，第三方产品不能提供 claude.ai 登录或它的订阅限额。所以：

- 我们只起用户自己装好的 Claude Code。它用什么身份，是用户在它那边登录时定的。
- 我们的界面不出现「登录 Claude」的按钮，不读、不存、不转交它的凭据。
- 没登录时，界面只说「这一种还没登录，请在它自己的程序里登录」。

别家的登录也按这个边界做：不经手凭据。

## 8. 用量

| 档 | 拿得到什么 | 来源 |
|---|---|---|
| 内置、dsh、乙档 | 每次请求的输入、输出、缓存读写 | 我们自己的模型层或转发 |
| 甲档，对面报用量 | 上下文占了多少、窗口多大，有的带累计费用 | `usage_update`（`used`、`size`、可选 `cost`） |
| 甲档，对面多报 | 调研说 OpenCode 报 token 和费用、Codex 的适配器报 token 和账户额度 | 各家在标准字段之外的扩展，字段名未核实 |
| 甲档，对面不报 | 什么都没有 | — |

运行时事件里 `usage` 的字段（`nekopower/runtime/protocol.py:585-614`）够用：甲档只填 `context_tokens` 和 `context_window`，别的留 0。能力表的 `usage` 填 `context` 或 `none`。

**每件委托 500 万 token 的上限**对甲档算不了：没有每次请求的数。换成两条量得到的上限，写进目录的默认值：

- 这件委托里宿主发给它的消息条数。
- 这件委托的墙上时间。

到了哪一条都和现在到 500 万时一样：暂停，问用户一次。两个默认数实现时定，定之前不上线。对面报了累计费用的，界面照实显示，不拿它当上限。

界面上甲档的使魔写明：「用量记在你在这一家的账号上，这里只显示它报的数」。

## 9. 种类目录

### 9.1 一条记录

| 字段 | 意思 |
|---|---|
| `id` | 运行时的名字，进台账的 `runtime` 列。定了不改 |
| `display` | 界面上的名字（八种语言里都用原名，不翻译） |
| `launch` | 启动命令和参数。按平台可以不同 |
| `detect` | 怎么找用户已经装好的：在 PATH 里找哪个名字、哪些常见安装位置、怎么问版本 |
| `min_version` | 低于这个版本不用，告诉用户去升级 |
| `install` | 托管安装怎么装（第 9.4 节）。这一期可以空着 |
| `needs_node` | 靠 npx 的写要求的 Node 版本 |
| `cautious` | 启动成最谨慎模式要加的参数、要设的会话选项（第 5.3 节） |
| `capabilities` | 对握手读到的能力的覆盖，只能往少里改 |
| `asks_before` | 真机验证过的填实际值，没验证的不填（按 `writes_and_commands` 对待） |
| `config_home` | 乙档用：哪个环境变量指定它的配置目录 |
| `forward` | 乙档用：怎么把模型地址指到本机转发 |
| `sessions_per_process` | 一个进程能不能带多个会话；要求「工作目录等于进程启动目录」的填一个 |
| `tool_call_seconds` | 第 6.3 节 |
| `known_issues` | 已知问题，给界面在安装和召唤时提示 |
| `verified` | 在哪个平台、哪个版本上实测过，哪天 |

`verified` 为空的种类不出现在召唤使魔的选项里。开发者设置里可以打开「没验证过的也列出来」。

### 9.2 八家

来源是 2026-12-21 的官方登记表和各家文档；「未」表示未核实。

| id | 启动 | 分发 | 续接能力（文档） | 已知问题 |
|---|---|---|---|---|
| `opencode` | `opencode acp` | 单文件，有 Windows x64；npm `@opencode/cli` | 新建、加载、续接、分叉、列出、关闭、删除都有 | 每会话同时只能一个 prompt，忙时再发会报错；Windows 上中日韩标题变问号（旧记录，未复核） |
| `claude-code` | `npx @agentclientprotocol/claude-agent-acp` | npx；登记表上没有 Windows 二进制 | 列出、续接、分叉、加载回放 | Windows 上要用环境变量指到 `claude.exe` 或 `claude.cmd`，要求 Claude Code 2.1.327 以上 |
| `codex` | `npx @agentclientprotocol/codex-acp` | npx，自带对应版本的 Codex | 加载、分叉、回退；支持中途插话 | 会话绑定建立时的模型提供方，换了续接会报错；路径带空格失败（旧记录，未复核） |
| `qwen-code` | `qwen --acp --experimental-skills` | npx `@qwen-code/qwen-code` | 未 | Windows 上 ACP 的图片到不了模型（旧记录，未复核） |
| `kimi-code` | `kimi acp` | npx `@moonshot-ai/kimi-code`；另有安装脚本，要先装 Git for Windows | 加载、续接、列出、分叉、关闭、删除 | 它自己发起的回合进行中再发会被拒；Node 版本要求两页文档写得不一样 |
| `codebuddy` | `codebuddy --acp` | npx `@tencent-ai/codebuddy-code` | 未 | 工作目录要等于进程启动目录（旧记录，未复核） |
| `qoder` | `qoder --acp` | npx `@qoder-ai/qodercli`；安装脚本 | 未 | Windows arm64 不支持 |
| `zcode` | 见第 11 节 | 开源，Windows 怎么装未 | — | — |

### 9.3 放哪，怎么加一家

目录是仓库里的一份数据（`nekopower/acp/catalog.py` 里的一张表），随版本发。加一家：填一条记录；有这一家特有的启动配置（比如要写配置文件）时，在 `provider.py` 里给它写一个小的覆盖；在假服务端的能力开关里加上它的组合（第 12 节）；真机验证后填 `verified`。

**和官方登记表的关系**：官方登记表（`cdn.agentclientprotocol.com/registry/v1/latest/registry.json`，当天 46 条）是我们填目录时的参考，尤其是启动命令和版本。运行时不去读它：启动不依赖它在线，它改了一条也不会悄悄改变我们起什么程序。以后要做「从登记表加一家没验证过的」，是另一个功能，用户明说要才开。

### 9.4 探测和安装

**这一期只探测**：用户已经装好的才用。按 `detect` 找到程序、问到版本、够新，就算装了。找不到时界面给这一家官方的安装说明，不替用户装。

**托管安装放到后面**，取舍如下：

| | 只探测 | 托管安装 |
|---|---|---|
| 用户要做的 | 自己装、自己升级 | 点一下 |
| 我们要担的 | 没有 | 下载源在国内通不通、校验值跟着版本更新、六家要 Node |
| Node | 用户自己有 | 要么要求用户装，要么我们带一份（几十 MB）。dsh 那边有按需下载 pnpm 的先例（`nekopower/dsh/pnpm.py`） |
| 版本 | 用户装的是哪版就是哪版，只卡最低版本 | 我们钉版本，升级跟我们的发版走 |

托管安装做的时候照 dsh 的规矩：按需下载，按大小和 SHA-256 校验，多个源依次试（`nekopower/dsh/download.py`）。要先在真实的国内网络上测一次完整下载。

**Windows 上起 `.cmd`**：npm 装出来的命令在 Windows 上是 `.cmd` 文件。直接当可执行文件起会失败（各家 issue 里的 `spawn EINVAL` 是 Node 一侧的同一个问题）。统一处理：探测时把 `.cmd` 解析成它实际调用的 `node 脚本路径`，起的时候直接起 Node；解析不了的，通过 `cmd.exe /d /s /c` 起，参数按 cmd 的规矩转义，并且不把任何来自模型或用户输入的文字放进命令行。走 npx 的同理。

## 10. 会话和进程

**会话号对照**。每个会话目录里放一份对照文件，记「我们的会话是对面的哪一个」。沿用 dsh 的做法（`driver.py:258-302`），文件名换一个，内容是：运行时的名字、对面的会话号、工作目录、对面的版本、开场那段话交代过没有、以前接不上的旧会话号。能力表的 `has_transcript` 就查这个文件在不在。

**进程**。默认一种一个进程，带多个会话，闲置一段时间自己退（dsh 是 300 秒，`config/nekopower_settings.py:2716`）。目录里标了一个进程只能带一个会话的，按会话各起一个。乙档每个进程一份令牌。进程数受全局同时干活的上限管着，不另设。

**崩了**。对面的输出一断，这个进程里的每个会话收到一条结束事件，原因是运行时进程退出（`nekopower/runtime/protocol.py:709`）。之后和 dsh 一样：有 `resume` 的，下次有事时重新起进程接上；没有的，从头开。连续起不来的按 01 的退避。

**续接和回放的差别**

| | `session/resume` | `session/load` |
|---|---|---|
| 对面做什么 | 把会话接回来，不重发历史 | 把会话接回来，并把历史作为一串 `session/update` 重发一遍 |
| 我们怎么处理 | 直接用 | 请求返回之前收到的更新都是回放，不当成新事件，不记进日志 |
| 优先用哪个 | 这个 | 只有它时才用 |

回放还有第二个用处：把用户在别处开的会话导进来（总览第 8 节第 3 件）。那时回放的内容要记，走的是另一条路，见 [03](03-session-journal-and-stream.md)。

**忙时再发**。有的 agent 在一轮进行中拒收新的 prompt（OpenCode、Kimi）。通用驱动本来就是排队的：一轮没完，后面的话留在我们这边的队列里，等这一轮结束再发（`driver.py:1691-1704`）。所以 `steer_mid_turn` 对外部种类默认是假；Codex 的适配器说支持中途插话，验证过再在目录里打开。

## 11. ZCode

它不在官方登记表上，官方没有 ACP 入口。三条路：

| | 做法 | 代价 |
|---|---|---|
| 直接对它的 `zcode app-server --stdio` | 它的桌面端就是这样驱动命令行的；2026-12-11 读它的仓库时，方法名和通知名和 ACP 对得上 | 协议没有公开文档，握手过不过没验；它升级可能改 |
| 社区的桥 `zcode-acp-server` | 第三方写的 npm 包，把上面那个入口翻成标准 ACP | 作者声明和智谱无关；多一层要跟版本的第三方代码；要 Node 22 |
| 它的无头命令 | `zcode -p … --output-format stream-json`，每次起一个进程，`--resume` 续 | 每一轮都是新进程；没有权限提问的通道，只能事先定模式；带 `-p` 时默认全放开，必须显式指定别的模式 |

建议：先试第一条。通用驱动对着它握手，过了就给它一条目录记录，差的地方在 `provider.py` 里补。过不了再用第三条，并且只让它当子使魔、用只读或它的 guarded 模式。不用第二条：不想在权限这条链上多放一个没人担保的包。

在真机验证之前，ZCode 不进召唤的选项。

## 12. 测试

**假服务端**。`tests/unit/nekopower/fake_dsh.py`（507 行）只用标准库，讲标准的 `initialize`、`session/new`、`resume`、`close`、`prompt`、`cancel`，会去连递给它的 MCP 服务。改成通用的 `fake_acp.py`，用环境变量切：

- 声明哪些会话能力（续接、加载、关闭、列出）。
- MCP 只收 HTTP、只收标准输入输出、都收。
- 权限请求的选项号叫什么、给哪几种 `kind`、哪些工具来问哪些不来问。
- 工具调用带不带 `kind`、`locations`。
- 报不报用量。
- 忙时再发是排队还是拒收。
- 协议版本回几。

dsh 专有的部分（读 patch 文件、在 stderr 报守卫、按槽位的模型名）留在 `fake_dsh.py`，它继承通用的那个。

**要有的测试**

- 握手：每一种能力缺了以后降到哪；版本对不上不能用。
- 权限：选项号换成任意字符串仍然按 `kind` 选对；没有 `allow_once` 时拒绝；从不选 `allow_always`。
- 归类：第 5.2 节的表每行一条；没给 `locations` 的按工作目录外。
- 工具：HTTP 和转接小进程两条路各走一遍；超时后「还在办」和事后送达。
- 会话：回放的历史不产生事件；进程崩了以后续接；一个进程一个会话的种类。
- dsh 回归：第 3 节说的那三个测试文件不改断言全绿。

**真机验证**。要在机器上下载、安装、运行各家的程序，用到各家的账号。这件事要负责人点头（总览第 8 节第 7 件），点头之前不做。每一家验证时记：

- 平台、程序版本、怎么装的。
- `initialize` 回答的原文（能力声明）。
- 走一遍：新建、发一句话、读一个文件、写一个文件、跑一条命令、叫停、关进程后续接。
- 哪些操作来问了、选项的 `kind` 有哪些、选项号是什么。
- 工具调用带不带 `kind`、`locations`、工具调用名。
- 报了什么用量。
- 我们的 MCP 服务它连不连得上（HTTP、转接各试）。
- 忙时再发的表现。
- 最谨慎模式的参数是否生效。

记下来的就是这一家目录记录里 `verified`、`asks_before`、`capabilities` 的依据。

## 13. ACP v2

v2 在 2026-11-20 进预览，没有稳定日期，也没有 v1 的弃用时间表。它会删掉 `session/load`、把会话的几个方法变成必选、把一轮的生命周期改成状态通知。

应对：

- 驱动按 v1 写，握手时只报 1。
- 协议相关的映射集中在 `handshake.py`、`updates.py`、`permissions.py` 三个文件里，驱动的其余部分只和运行时事件打交道。以后加 v2 是加一组并排的映射。
- 哪一家只讲 v2 了，它在目录里标成不能用，直到我们加上。

官方的 Python SDK（`agent-client-protocol` 1.1.0，要求 Python 3.10 以上）不当运行时依赖：我们已经有自己的传输层，子进程的收尾、Windows 的处理都在里面。它的类型定义可以在测试里拿来核对假服务端讲的话对不对，这一点实现时再定。

## 14. 消耗

这一份不改变内置和 dsh 的任何模型调用。

外部种类的模型调用发生在对面，不经过我们（甲档）：

| | 我们这边 | 对面 |
|---|---|---|
| 调用次数、token | 不增加 | 由它自己的循环决定，我们只看得到它报的 |
| 给它的开场话 | 和 dsh 一样，角色说明和工具提醒放进第一条消息（能力表 `preset_in_message`） | 算在它的上下文里 |
| 我们递的工具定义 | `report`、`note_lesson`、`web_search` 三个 | 每次请求多带这三个定义，大小实现时量 |

用户在各家账号上的花费我们量不全。报消耗时写明这一点。

## 15. 设计稿里要跟着改的句子

`docs/design/nekopower-rewrite.md`：

| 位置 | 现在写的 | 要改成 |
|---|---|---|
| 第 8.4 节，`:612` | 内置工具的名字、参数照抄 dsh，「换运行时不用换提示词」 | 只对内置和 dsh 成立；外部种类用它自己的工具 |
| 第 9.1 节「权限」，`:787-799` | 守卫插件的做法；`:796`「驱动不认识的工具归到其它，默认放行」 | 这是 dsh 的；外部种类按 `kind` 归类，认不出的要问 |
| 第 9.1 节「已知的限制」，`:843` | 经网关的一次调用最长 60 秒，补法没做 | 第 6.3 节做了 |
| 第 9.1 节，`:845` | 宿主的工具一次调用最长 50 秒 | 改成按种类的 `tool_call_seconds` |

行号是调研报告给的，改设计稿时再对一遍。

## 16. 没验证的

- 没有在真机上连过八家里的任何一家。第 5.3、7.2、9.2 节里关于各家的每一条，都要以真机验证为准。
- 各家的 HTTP MCP 客户端认不认只回 JSON 的服务端。
- 各家对 MCP 调用的超时。
- 转接小进程在打包版里怎么起。
- Windows 上把 `.cmd` 解析成 `node 脚本` 的办法对每一家的安装方式都行不行。
- dsh 的驱动拆成「通用加覆盖」以后，守卫那一套的时序会不会变。第 3 节的办法是先只搬不改、靠现有测试兜，但那些测试对着的是假服务端。真 dsh 的回归要另跑。
- 第 8 节两条替代上限的默认数。
- ZCode 的 `app-server` 握手过不过。
- 各家在标准字段之外多报的用量，字段叫什么。
