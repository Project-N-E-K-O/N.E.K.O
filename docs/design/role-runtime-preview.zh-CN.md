# 在源码版试用角色运行时

**默认关闭。** 要试用角色运行时，在当前终端开启 `NEKO_ROLE_RUNTIME` 并重启即可。自然语言意图判断另有开关，可能增加模型费用。建议先用单独的测试角色。若使用已有资料，先停止服务，备份整个资料目录，并记录当前可用的代码版本。

## 构建与启动

在项目根目录打开 PowerShell。需要 uv、Python 3.11、Node.js 22.12 及以上的 22.x 版本或 24 及以上版本。已有可用的同版环境和前端产物时，可省去安装和构建两步。

```powershell
uv sync --frozen --no-install-project
if ($LASTEXITCODE) { throw '依赖未装齐' }
.\build_frontend.bat
if ($LASTEXITCODE) { throw '模型资源或前端构建失败' }
$env:NEKO_ROLE_RUNTIME = '1'
$env:NEKO_INTENT_DECISIONS = '0'
uv run --no-sync python launcher.py
```

在浏览器中打开启动器显示的首页。若只显示端口，默认地址为 `http://localhost:48911/`，请以本次启动显示的主服务端口为准。若看到资料位置选择，请先确认本次使用的资料目录，等待初始化完成，再打开完整聊天页。选择前即使服务已启动，直接访问 `/chat_full` 也可能返回 409。首次使用请在 `/api_key` 选择模型。真实聊天沿用已有服务，可能计费。单独开启角色运行时不会启用额外的独立判断或研究模型。

如果屏幕空白、聊天不可用，先检查启动时的前端资源提示。源码启动器检查应用外壳、聊天组件与插件管理页的产物，默认发出警告，`NEKO_STRICT_FRONTEND_BUNDLES=1` 时会因检查失败停止启动。请用当前版本源码重新运行 `.\build_frontend.bat`（Linux 或 macOS 使用 `./build_frontend.sh`），构建成功后重启并刷新页面。

## 按顺序试一遍

1. **确认聊天能接续。** 如果是旧档，先打开以前的对话，检查原句，再发一条新消息。要做新旧对照，可以在第一次启动前将开关设为 `'0'`，发一条测试消息并退出，然后设为 `'1'` 重启，选择同一角色。
2. **让两个角色分别聊天。** 在普通浏览器中打开 `/character_card_manager`，在两张角色卡上分别点“在新窗口打开”，向每页发不同的消息。切换默认角色，两页的回复和历史应各自保留。角色改名后请从新角色卡重新打开。桌面版窗口不显示这个按钮。浏览器中若没有按钮，请确认已开启角色运行时并重启服务。若点击后没打开窗口，请允许本站弹窗。详见[角色与窗口绑定](role-runtime-host.zh-CN.md)。
3. **一起工作。** 在普通文字框输入 `/neko work`。她会进入安静共事状态，番茄钟要另发 `/neko focus` 才开始。用 `/neko desk` 看进度，`/neko show` 看当前稿，`/neko show book` 看兴趣册。发送 `/neko leisure` 离开工作，正常退出并重启，再次工作时检查能否接着原稿做。
4. **在同一角色下切换话题。** 用 `/neko length brief` 选择简短回复，再输入 `/neko game` 进入游戏模式。在进行中的羽毛球对局里恢复聊天框，问“这局比分多少？”。播放内置一起看视频后问“我们看到哪了？”。这两种常见问法可以直接使用已就绪的近期事实。发 `/neko work` 回到工作。旧比分不应挤掉新话题。用 `/neko length default` 恢复默认。

全新源码安装首次启动时，如果没有旧资料或预置配置，且已开启运行时、允许创作并成功初始化默认角色，首次工作就会用本地素材开稿。先关闭再开启、旧档没有创作偏好时，默认只陪伴。想试创作，可在启动前设 `$env:NEKO_HOBBIES = '1'`。已有的明确关闭选择仍优先。详见[创作与计时设置](role-work-life.zh-CN.md)。

## 关闭与回退

先用 `/neko leisure` 结束工作，让系统有机会保存工时。当前没有可靠的保存回执，异常退出可能丢失未保存的进度。在原终端按 Ctrl+C，等待服务退出。启动器优先使用终端里设置的值。即使项目 `.env` 里已经开启，也可以显式指定 `'0'` 关闭。

```powershell
$env:NEKO_ROLE_RUNTIME = '0'
uv run --no-sync python launcher.py
```

重新选择同一角色，检查试用前后的聊天原文。关闭开关不会删除新作品，也不会撤销已完成的资料迁移。要重新试用，改回 `'1'` 并重启。

若需要回退**代码版本**，先保留当前资料和新增作品的副本，再使用匹配的旧源码、依赖和前端。涉及作品迁移时，只使用包含作品恢复兼容补丁（主线提交 `576a480d29`）且已核实可恢复的版本。若迁移中断，请先完成恢复并检查新旧目录。不要删除未核对的暂存稿件。遇到 `companion/hobbies.neko-kept-*` 这类单独留存的作品目录时，请另行备份。Docker 的常规备份不包含它们。如果还有待确认的作品副本，请先在包含主线提交 `5d79dcd10a` 的版本中核对位置、完成交接。升级或回退前先暂停 Docker 的定时备份，核对宿主机备份脚本与容器版本。包含上述交接保护的脚本会在交接未完成时中止本次备份并保留旧归档。不要直接用旧备份覆盖现有资料。

**换资料目录时请保留原目录。** 游戏提示偏好和教程收藏按角色与当前资料目录保存，换到新位置后可能需要重新设置和收藏。切回原目录可读取原来的选择。

## 可选功能

### 用自然语言临时调整陪伴

如果只需要明确的文字命令，可以跳过这一步。要试“接下来十分钟先别主动找我”这样的说法，请先停止服务，再从同一个 PowerShell 终端启动。

```powershell
$env:NEKO_ROLE_RUNTIME = '1'
$env:NEKO_INTENT_DECISIONS = '1'
$env:NEKO_INTENT_LIMIT = '120'
uv run --no-sync python launcher.py
```

`NEKO_ROLE_RUNTIME` 和 `NEKO_INTENT_DECISIONS` 默认都关闭。只有同时开启，角色才会把当前可做的事交给后台模型判断。先在普通文字框发 `/neko leisure`，再试上面的说法。普通聊天和原生实时语音都不等待这次判断。无需在主聊里添加新的工具或常驻提示。当前回复可能已经开始，调整只影响生效后的行为。后台一次最多选择一个动作。切换模式、开启计时、修改作品偏好等操作请以系统提示或实际状态为准。试用时请分开发送不同要求，等上一项有结果再继续。改口、切换会话或离开当前场景后，旧结果不能替你做决定。

**先确认模型和费用。** 可用的原生决策模型（`decision`）会在一次请求里选择动作并判断依据。需要提取时长等参数时，可能再调用一次识别模型（`recognition`）。没有原生决策模型或原生请求失败时，改用 `recognition` 一次返回结构化结果。若原生模型已明确选择不执行，不再换模型猜测。这部分模型请求共用 8 秒时限，全程在后台进行。

如果第二次请求可用的时间不足 1 秒，就跳过它。使用免费线路时，能否取得结构化结果取决于服务端是否接受当前模板。服务端报错、连接失败或识别请求本身超时时，这条免费线路暂停此类识别 5 分钟。用完两次调用共用的时间、主动取消或单次返回格式不符时，不会因此暂停整条线路。

识别模型通常最多输出 256 个 token。当整条输入超过 64 个字符，且原生判断已选择保存书签，或识别模型仍可选择保存书签时，需要给原文留出空间。此时按输入长度调整输出上限，范围为 256 到 1536 个 token。长书签可能增加输出费用，仍有截断的可能。检测到截断时跳过本次操作，不为此重试。想确保原文按指定内容保存，可在工作模式下使用 `/neko bookmark save 正文`，已有书签时会替换原内容。

`NEKO_INTENT_LIMIT` 是同一主服务进程所有角色共用的滚动一小时请求次数上限，默认 120，可设为 0 至 3600 的整数。设为 0、越界或无法解析时，不发起这类请求。一次判断可能用掉两个名额。启用后，即使一句普通聊天最终没有触发动作，识别这句话也可能产生费用。模型会收到本条消息和必要的场景信息，超过 500 个字符的消息不做这项判断。聊天、已有情绪分析和独立判断另计，请以服务商账单为准。

没有可用模型、额度用尽、超时或无法确定意图时，这次意图判断不会执行动作。要只停用这项判断，设置 `$env:NEKO_INTENT_DECISIONS = '0'` 并重启，保留 `NEKO_ROLE_RUNTIME=1` 即可继续使用明确命令。

### 什么时候还需点一次确认

用自然语言要求删除书签、取消书签提醒、设置或更改阶段目标和工时预算、修改常用创作偏好、收藏或移除游戏教程、改变以后对局的提示偏好时，请先核对聊天里的“确认操作”卡。比如说“把这件作品的阶段工时预算改成二十分钟”，确认卡会说明是哪件作品、哪个阶段和新的分钟数。点同意后才会尝试修改。只想查进度、暂停本局提示或暂时少聊时，不用确认。

如果将 N.E.K.O. 后端设为远程部署（例如 `NEKO_ACTIVITY_TRACKER_REMOTE=1`），当前无法在聊天里答复这类确认卡。此时不会发卡，也不会执行需要确认的自然语言操作。单独使用远程模型服务不影响本地后端的确认卡。

卡片有效期为 60 秒，以服务收到答复的时间为准。拒绝、超时、改口或切换会话后，旧卡片不能执行原操作。若看到确认卡后改变了主意，请拒绝并重新说明。等待期间不占用模型名额，确认后也不会为这一步重新问模型。操作是否成功请看结果提示。上面的 `/neko` 明确命令仍按本地规则执行，发出清除或覆盖命令前请核对内容。

### 调整休闲时的主动程度

在普通文字框输入 `/neko leisure`。单独发“先别打扰我”可立即暂停普通主动搭话 90 秒，发“可以主动找我了”可提前恢复。这两句在本地生效。暂停主动搭话后，你仍然可以问问题。

“不要更频繁”“希望你主动多找我聊天”“说短点”等自然表达需要上面的后台判断。想明确指定回答长度，可直接发 `/neko length brief`、`/neko length natural` 或 `/neko length expanded`，用 `/neko length default` 恢复默认。

同一角色的语音和文字共用[普通闲聊的最短间隔](role-work-feedback.zh-CN.md)。安静时暂停开场，沉稳至少间隔 45 秒，活跃至少间隔 15 秒。实际开口还取决于原有时机、内容和资源。选择活跃不会让已设的较长间隔缩短。

### 独立判断与研究

在同一个 PowerShell 终端保留 `NEKO_ROLE_RUNTIME=1`。要允许后台判断，在启动前设置 `$env:NEKO_DELIBERATION = '1'`，还需按[独立判断](role-deliberation.zh-CN.md)配置可用的判断服务。选择复用文字会话时，`NEKO_DELIBERATION_SESSION_MODEL` 需与当前实例的模型名一致。仅启用独立判断时，可用 `/neko compare` 加带时区的截止时刻和一局分钟数，稍后用 `/neko advice` 追问。要用“我还有5分钟就得走，一局要12分钟，还来得及吗？”这样的自然说法，请同时开启意图判断。未就绪时主聊照常继续。

同时启用意图判断与独立判断后，再设 `NEKO_DELIBERATION_PROPOSALS=1`。用户表示担忧且已采纳的作品阶段工时不足时，角色可提议比较。用户表达担忧不会自动改计划。每个主服务进程默认在滚动一小时内最多发起 12 次独立判断，游戏与共看短评另计。额外模型调用可能产生费用。

[研究会话](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/records/research-3430-local.md)另需 `NEKO_RESEARCH=1`。要让临时使魔生成新报告，还要开启当前角色的使魔和插件，保留话题池的深搜和在线丰富开关，并配置 `memory` 模型和 `web_search` 插件。多轮研究可能产生额外费用。关闭研究并重启后，原有单次查询仍可使用。

### 入口与限制

- [表达](role-expression.zh-CN.md)优先保留[已有记忆原文和召回](role-runtime-memory.md)。独立语音转写进入支持本轮上下文的文字会话时，可以取已准备好的事实。原生实时语音不等待意图判断。转写被接受后可在后台处理适用的请求，不插入假消息或额外发起一轮语音回复。
- [游戏](role-game-companion.zh-CN.md)读取当前角色、当前局已上报的事实。[内置共看](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/watch_together.md)的播放进度只能说明最近看到哪里。
- 网页共看默认关闭。请按[浏览器扩展说明](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/adapters/media/extension/README.md)（仓库内 `adapters/media/extension/README.md`）在 Chromium 浏览器中安装扩展。保持本机服务端口为 `48911`，另设 `NEKO_BROWSER_VIEWING=1` 和 `NEKO_BROWSER_COMPANION_EXTENSION_ID`，然后重启服务。首次在聊天窗口输入 `/neko pair` 完成配对。每次观看另发 `/neko watch`，在扩展中确认角色和视频后才会分享当前显示的原生字幕。开启意图判断后也可用文字邀请共看，仍需手动在扩展确认。启用分析可能产生模型费用。
- [角色会话](role-sessions.zh-CN.md)按角色隔离，[注意力调度](role-attention.zh-CN.md)会在用户接话后撤销过时的普通开场。[插件工具](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/role-plugin-turn.zh-CN.md)与[使魔和信使](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/role-execution-turns.zh-CN.md)继续使用各自的执行入口。

## 本地定向验证

在已安装开发依赖的工作树里新开一个 PowerShell 终端。将示例中的 `D:\neko-temp` 换成可写的临时目录。以下命令使用合成角色和模型回复，覆盖组合后的话题选择、工时提议、游戏与共看共用名额以及同版开关回退。它们不验证线上模型、真实麦克风或发布安装包。

```powershell
$trial = (New-Item -ItemType Directory -Force -Path (Join-Path 'D:\neko-temp' ('preview-' + [guid]::NewGuid().ToString('N')))).FullName
$env:TMPDIR = $env:TEMP = $env:TMP = $trial
uv run --offline --no-sync --no-env-file python -B -m pytest -q -o addopts= -p no:cacheprovider --basetemp "$trial\pytest" tests/unit/test_role_expression_topics.py tests/unit/test_stage_proposal.py tests/unit/test_watch_together_usage.py tests/unit/test_role_runtime_rollback.py
```
