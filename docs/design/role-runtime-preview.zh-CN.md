# 角色运行时的启动、验证与回退

服务端、应用壳和静态脚本应使用同一版本。更新应用壳源码后请运行 `npm run build --workspace=frontend/app-shell`，重启服务并重新加载已打开的窗口。

## 默认行为

- 不设置 `NEKO_ROLE_RUNTIME` 时，角色内核随主服务启动。已有角色仍使用原来的档案、聊天和创作选择。无需先启动独立判断服务。
- 显式设置 `0` 后完整重启，可退回原入口。空串及未识别的值也关闭。删除终端里的变量后，启动器可能再次读取项目 `.env`，回退时请明确填 `0`。
- 以前设置的 `1`、`true`、`on`、`yes` 继续有效。独立判断、研究、网页共看和 GPT-Live 插件仍需显式开启角色运行时及各自开关。普通聊天和原先启用的服务仍可能计费。

默认配置只在工作台相关请求中携带工作状态或回复长度。无关话题不会持续收到工作信息。羽毛球长时间瞄准时不再自动附加新教程，仍尊重禁提示选择。原生语音查进度和调用插件沿用原客户端的打断处理。插件推送沿用原有等待规则。请她陪玩或陪看不会让她停止主动搭话。显式 `1` 保留原先的持续工作背景、自动教程与语音分区。详见[语音查询](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/role-execution-turns.zh-CN.md)。

主服务和记忆服务应使用相同配置并一起重启。建议先用独立测试角色。升级前请停服并备份资料目录。

## 构建与启动

在项目根目录打开 PowerShell。需要 uv、Python 3.11、Node.js 22.12 及以上的 22.x 版本或 24 及以上版本。已有可用的同版环境和前端产物时，可省去安装和构建两步。

```powershell
uv sync --frozen --no-install-project
if ($LASTEXITCODE) { throw '依赖未装齐' }
.\build_frontend.bat
if ($LASTEXITCODE) { throw '模型资源或前端构建失败' }
uv run --no-sync python launcher.py
```

在浏览器中打开启动器显示的首页。若只显示端口，默认地址为 `http://localhost:48911/`，请以本次启动显示的主服务端口为准。若看到资料位置选择，请先确认本次使用的资料目录，等待初始化完成，再打开完整聊天页。选择前即使服务已启动，直接访问 `/chat_full` 也可能返回 409。首次使用请在 `/api_key` 选择模型。真实聊天沿用已有服务，可能计费。单独开启角色运行时不会启用额外的独立判断或研究模型。

如果屏幕空白、聊天不可用，先检查启动时的前端资源提示。源码启动器检查应用外壳、聊天组件与插件管理页的产物，默认发出警告，`NEKO_STRICT_FRONTEND_BUNDLES=1` 时会因检查失败停止启动。请用当前版本源码重新运行 `.\build_frontend.bat`（Linux 或 macOS 使用 `./build_frontend.sh`），构建成功后重启并刷新页面。

## 按顺序试一遍

1. **确认聊天能接续。** 如果是旧档，先打开以前的对话，检查原句，再发一条新消息。要做新旧对照，可以在第一次启动前将开关设为 `'0'`，发一条测试消息并退出，确认项目 `.env` 未设置该项后，清除终端里的该变量并重启，选择同一角色。
2. **让两个角色分别聊天。** 在普通浏览器中打开 `/character_card_manager`，在两张角色卡上分别点“在新窗口打开”，向每页发不同的消息。切换默认角色，两页的回复和历史应各自保留。角色改名后可用含角色编号的地址重开。只保存了旧名字时，请按提示重新选择角色。桌面版窗口不显示这个按钮。浏览器中若没有按钮，请确认已开启角色运行时并重启服务。若点击后没打开窗口，请允许本站弹窗。详见[角色与窗口绑定](role-runtime-host.zh-CN.md)。
3. **一起工作。** 在首页或独立聊天页展开「创作台」，点「一起工作」。也可以输入“一起工作吧”。番茄钟要另发 `/neko focus` 才开始。点「查看原作」或「兴趣册」能读到本地内容。回到休闲，正常退出并重启，再次工作时检查能否接着原稿做。封面和短篇同时有草稿时，还可以试试[明天一起取名和双稿安排](role-work-life.zh-CN.md#约好明天一起取名)。
4. **在同一角色下切换话题。** 用 `/neko length brief` 选择简短回复。在进行中的羽毛球对局里恢复聊天框，问“这局比分多少？”，播放内置一起看视频后问“我们看到哪了？”。这两问只看比分和进度是否对应当前话题，不要求回答简短。切回工作台，发送 `/neko desk` 查进度，旧比分不应挤掉工作信息。切换话题后，同一角色在本次运行中仍保留简短回复偏好。默认配置下，只有处理工作台请求或采纳休闲反馈时，才会在上下文空间允许时把这项偏好交给主聊。用 `/neko length default` 恢复默认。

全新源码安装首次启动时，如果没有旧资料或预置配置，且已开启运行时、允许创作并成功初始化默认角色，首次工作就会用本地素材开稿。旧档没有创作偏好时默认只陪伴。想试创作，可在创作台打开「所有角色自主创作」。重启保留原有选择，进程显式停用时无法在面板打开。详见[创作与计时设置](role-work-life.zh-CN.md)。

## 验证动作调度

- 在休闲模式下收到点歌推荐时，在倒计时结束前发一条消息或输入 `/neko work`。原推荐不应再自动播放。之后回到休闲模式，也不会恢复那次倒计时。
- 在已有书签时提出清除请求。在确认卡上点拒绝，再用 `/neko bookmark read` 核对原文。书签和计时器的操作见[工作台说明](role-work-feedback.zh-CN.md)。
- 喵能力仍由用户同意后开启，关闭请用面板总开关。关闭会影响其他角色正在执行的委托。旧卡片不能撤销面板上较新的决定。

调度复用已有工具与本地事件，不会另外请求模型识别每条消息。自然语言能触发的操作有限。没有出现确认卡或实际成功回执时，请先检查当前状态。详见[主动搭话和执行时机](role-attention.zh-CN.md)。

## 关闭与回退

关闭角色运行时会停用角色动作调度。通用修复仍保留，包括显式停歌撤回待播、面板开关使旧申请失效、拒发的主动文本不再完整进入下一轮。若要撤回这些公共路径的改动，需一起回退相应的服务端和前端版本。

先用 `/neko leisure` 结束工作，让系统有机会保存工时。当前没有可靠的保存回执，异常退出可能丢失未保存的进度。在原终端按 Ctrl+C，等待服务退出。启动器优先使用终端里设置的值。即使项目 `.env` 里已经开启，也可以显式指定 `'0'` 关闭。

```powershell
$env:NEKO_ROLE_RUNTIME = '0'
uv run --no-sync python launcher.py
```

重新选择同一角色，检查试用前后的聊天原文。关闭开关不会删除新作品，也不会撤销已完成的资料迁移。要恢复默认行为，请同时移除终端和项目 `.env` 中的设置，再完整重启。

若需要回退**代码版本**，先保留当前资料和新增作品的副本，再使用匹配的旧源码、依赖和前端。涉及作品迁移时，只使用包含作品恢复兼容补丁（主线提交 `576a480d29`）且已核实可恢复的版本。若迁移中断，请先完成恢复并检查新旧目录。不要删除未核对的暂存稿件。遇到 `companion/hobbies.neko-kept-*` 这类单独留存的作品目录时，请另行备份。Docker 的常规备份不包含它们。如果还有待确认的作品副本，请先在包含主线提交 `5d79dcd10a` 的版本中核对位置、完成交接。升级或回退前先暂停 Docker 的定时备份，核对宿主机备份脚本与容器版本。包含上述交接保护的脚本会在交接未完成时中止本次备份并保留旧归档。不要直接用旧备份覆盖现有资料。

**换资料目录时请保留原目录。** 游戏提示偏好和教程收藏按角色与当前资料目录保存，换到新位置后可能需要重新设置和收藏。切回原目录可读取原来的选择。

## 可选功能

### 调整休闲时的主动程度

在普通文字框输入 `/neko leisure` 后，任选下表中的一句单独发送。临时调整持续 90 秒，切换场景或说“可以主动找我了”可提前恢复。

如果刚说过“先别打扰我”，再说“不要更频繁”会保留安静状态，结束时间也不会改变。想马上试沉稳节奏，请先发“可以主动找我了”，再单独发“不要更频繁”。

回答长短另用 `/neko length brief`、`/neko length natural`、`/neko length expanded` 调节，`/neko length default` 恢复默认。

| 想要的节奏 | 发送的文字 | 普通闲聊会怎样变化 |
| --- | --- | --- |
| 安静 | 先别打扰我 | 暂缓主动开场 |
| 沉稳 | 不要更频繁 | 至少间隔 45 秒才考虑再次主动搭话 |
| 活跃 | 希望你主动多找我聊天 | 至少间隔 15 秒才考虑再次主动搭话 |

同一角色的语音和文字共用这个[最短间隔](role-work-feedback.zh-CN.md)。实际开口还要看原有时机、内容和资源。选择活跃不会让已设的较长间隔缩短。

### 独立判断与研究

以下可选服务均需在启动前额外设置 `$env:NEKO_ROLE_RUNTIME = '1'`。要允许后台判断，在启动前设置 `$env:NEKO_DELIBERATION = '1'`，还需按[独立判断](role-deliberation.zh-CN.md)配置可用的判断服务。选择复用文字会话时，`NEKO_DELIBERATION_SESSION_MODEL` 需与当前实例的模型名一致。可问“我还有5分钟就得走，一局要12分钟，还来得及吗？”，再问“刚才的建议呢？”。未就绪时主聊照常继续。

另设 `NEKO_DELIBERATION_PROPOSALS=1`，有已采纳的作品阶段目标且剩余额度不足时，普通文字回复可选择提议比较。用户表达担忧不会自动改计划。每个主服务进程默认在滚动一小时内最多发起 12 次独立判断，游戏与共看短评另计。额外模型调用可能产生费用。

[研究会话](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/records/research-3430-local.md)另需 `NEKO_RESEARCH=1`。要让临时使魔生成新报告，还要开启当前角色的使魔和插件，保留话题池的深搜和在线丰富开关，并配置 `memory` 模型和 `web_search` 插件。多轮研究可能产生额外费用。关闭研究并重启后，原有单次查询仍可使用。

### 入口与限制

- [表达](role-expression.zh-CN.md)优先保留[已有记忆原文和召回](role-runtime-memory.md)。独立语音转写进入支持本轮上下文的文字会话时，可以取已准备好的事实。原生实时语音只观察转写，不等待判断、插入假消息或额外发起一轮回复。
- [游戏](role-game-companion.zh-CN.md)读取当前角色、当前局已上报的事实。[内置共看](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/watch_together.md)的播放进度只能说明最近看到哪里。
- 网页共看默认关闭。启用时也要先设置 `NEKO_ROLE_RUNTIME=1`。请按[浏览器扩展说明](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/adapters/media/extension/README.md)（仓库内 `adapters/media/extension/README.md`）在 Chromium 浏览器中安装扩展。保持本机服务端口为 `48911`，另设 `NEKO_BROWSER_VIEWING=1` 和 `NEKO_BROWSER_COMPANION_EXTENSION_ID`，然后重启服务。首次在聊天窗口输入 `/neko pair` 完成配对。每次观看另发 `/neko watch`，在扩展中确认角色和视频后才会分享当前显示的原生字幕。启用分析可能产生模型费用。
- [角色会话](role-sessions.zh-CN.md)按角色隔离，[注意力调度](role-attention.zh-CN.md)会在用户接话后撤销过时的普通开场。[插件工具](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/role-plugin-turn.zh-CN.md)与[使魔和信使](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/role-execution-turns.zh-CN.md)继续使用各自的执行入口。

## 本地定向验证

在已安装开发依赖的工作树里新开一个 PowerShell 终端。将示例中的 `D:\neko-temp` 换成可写的临时目录。以下命令使用合成角色和模型回复，覆盖组合后的话题选择、工时提议、游戏与共看共用名额以及同版开关回退。它们不验证线上模型、真实麦克风或发布安装包。

```powershell
$trial = (New-Item -ItemType Directory -Force -Path (Join-Path 'D:\neko-temp' ('preview-' + [guid]::NewGuid().ToString('N')))).FullName
$env:TMPDIR = $env:TEMP = $env:TMP = $trial
uv run --offline --no-sync --no-env-file python -B -m pytest -q -o addopts= -p no:cacheprovider --basetemp "$trial\pytest" tests/unit/test_default_role_runtime.py tests/unit/test_role_expression_topics.py tests/unit/test_stage_proposal.py tests/unit/test_watch_together_usage.py tests/unit/test_role_runtime_rollback.py
```
