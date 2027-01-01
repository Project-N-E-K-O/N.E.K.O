# 悠怡 15 天网页验收

在仓库根目录执行。准备已构建的 `frontend/app-shell` 和 `frontend/react-neko-chat`、解包到 `static/yui-lolita` 的完整模型、本地教程资源，以及 Playwright 的完整 Chromium。Python 环境需已安装 FastAPI、Jinja2、Uvicorn 与 WebSocket 支持。录像还需要 FFmpeg 和 FFprobe。

```powershell
$env:QA_PYTHON = (Resolve-Path .venv/Scripts/python.exe).Path
$tests = 'tests/frontend/yui15_browser'
$out = Join-Path ([System.IO.Path]::GetTempPath()) ('yui15-' + [guid]::NewGuid())

node "$tests/check.cjs" --out "$out/first" --mode auto
node "$tests/check.cjs" --out "$out/catalog" --mode catalog --day 15
node "$tests/check.cjs" --out "$out/from-memory" --mode menu --day 15
node "$tests/check.cjs" --out "$out/entries" --mode replay
node "$tests/natural.cjs" --out "$out/calendar"
node "$tests/after.cjs" --day 2 --route BAB --out "$out/after-open"
node "$tests/after.cjs" --day 13 --choice both --route ABA --out "$out/after-both"
node "$tests/after.cjs" --day 13 --choice count --route BBA --out "$out/after-count"
node "$tests/after.cjs" --day 2 --typed --out "$out/after-typed"
node "$tests/after.cjs" --day 2 --dismiss --out "$out/after-dismiss"
node "$tests/after.cjs" --day 2 --draft --out "$out/after-draft"
node "$tests/controls.cjs" --out "$out/controls"
node "$tests/takeover.cjs" --out "$out/interrupt"
node "$tests/takeover.cjs" --out "$out/closed" --state closed
node "$tests/takeover.cjs" --out "$out/minimized" --state minimized
node "$tests/takeover.cjs" --out "$out/close-intro" --state close-intro
```

- `after.cjs` 按自然进度完成第 2 或第 13 天，点击原版聊天框里的三轮选项。`--route` 用三个 A 或 B 指定路径，A 选上句，B 选下句。第 13 天用 `--choice both` 或 `--choice count` 选正片结尾。每轮由原生消息气泡显示台词，下方只有两条回复。报告核对每轮台词、选项、点击事件和路径回执，还会检查末句可见，退出后可正常编辑和清空。
- 中途退出场景任选一项。`--typed` 在第二轮手写并按回车，让本地固定回复结束剧情。`--dismiss` 在第二轮按 Esc 退出。`--draft` 在接聊确认前输入草稿，检查草稿保留且未开场。三条路径都检查没有发出普通消息或开启会话。[网页测试宿主](story_peer.py) 复用 [Electron 三轮宿主](../yui15_electron/story_host.py)，只补一条合成的手写回复，不调用聊天或语音服务。
- `auto` 用今日首次访问的合成进度打开主页，检查自动入场事件与第 1 天开始按钮。
- `catalog` 在主页点击设置、记忆和新手引导，核对全部日期按钮，再选中一天并检查重播排队状态。`menu` 还会刷新主页验证选中日期确实打开。
- `replay` 在同一临时浏览器调用正式重播入口，逐天检查第 1 至 14 天的开始卡和第 15 天剧场的开演按钮。每次退出后核对自然进度不变。这一步只检查入场和退出。可用 `--day N` 限定某天。

- `natural.cjs` 为每一天单独建立此前天数已完成的档案。直接打开主页，核对自然入场、跳过当天并在当天刷新。第 15 天点开演后才关闭。可用 `--day 8` 单独验证跨过旧第 7 天的入口。
- `controls.cjs` 检查八种界面语言。简中额外核对有声段、台词间停顿、恢复、关闭提醒和单日重看对进度的影响。

- `takeover.cjs` 保留一条未发送的草稿，在练习输入框出现后启动正式剧场的本地测试会话。退出后，原文必须恢复，消息没有发出，教程进度保持不变。 `--state closed`、`minimized` 和 `close-intro` 分别检查已关闭、已最小化和开场后主动关闭的聊天窗。问候使用可读字幕，不能擅自打开聊天窗。

## 从入场到完成

```powershell
node "$tests/play.cjs" --out "$out/d1" --day 1 --mode auto --record
node "$tests/play.cjs" --out "$out/d2" --day 2
node "$tests/play.cjs" --out "$out/d4" --day 4 --alt
node "$tests/play.cjs" --out "$out/d12" --day 12
node "$tests/play.cjs" --out "$out/d13" --day 13 --portrait --alt --record
node "$tests/play.cjs" --out "$out/d15" --day 15 --mode menu --record
node "$tests/seat.cjs" --out "$out/seat"
node "$tests/seat.cjs" --out "$out/seat-cushion" --choice cushion
node "$tests/day3.cjs" --out "$out/d3" --record
node "$tests/day56.cjs" --day 5 --out "$out/d5" --record
node "$tests/day56.cjs" --day 6 --out "$out/d6" --record
node "$tests/d7-d8.cjs" --day 7 --out "$out/d7" --record
node "$tests/d7-d8.cjs" --day 8 --out "$out/d8" --record
node "$tests/trip-and-candy.cjs" peek --out "$out/d9" --record
node "$tests/trip-and-candy.cjs" candy --out "$out/d10" --record
node "$tests/day1112.cjs" --day 11 --out "$out/d11" --record
node "$tests/day1112.cjs" --day 12 --out "$out/d12-work" --portrait --record
node "$tests/day14.cjs" --out "$out/d14" --record
```

`play.cjs` 默认使用 `replay`，用 Playwright 原生鼠标和滚轮操作，等待实际步骤、React 练习组件及完成事件。第 1 天检查开场聊天条、可读问候、字幕去重、三次喂糖命中和回答后滚轮缩放保存，第 2 天揉两次头，第 4 天检查形象变猫和召回，第 12 天确认练习书签，第 13 天预览两条消息，第 15 天在独立剧场选择并回到输入框。加 `--alt` 切换对话分支，第 13 天默认一起倒数，另一个分支是两句都留下。

`--locale` 可指定语言，默认为 `zh-CN`。`--portrait` 在首次加载模型前写入临时的半身布局。每次录制使用独立的新输出目录。查看 `result.json` 中的 `ok`、`events`、`failures`、`chatSends` 以及截图。录制模式额外输出 `chat.mp4`、`assistant.wav` 和 `timing.json`。影片从已显示的开场卡开始，包含真实等待时间。原始画面使用 Chromium 的合成帧时间戳，按 `--fps 30` 或 `--fps 60` 输出。原始采集率和最长帧间隔见 `capture`。声音只来自本页实际播放的音频与第 15 天播放器的 Web Audio 输出。采集过程不调用系统录音或麦克风。

`seat.cjs` 接着完成首日教程，单独录制托盘提示和沙发上的初见。默认选择先闭眼，再在原聊天框手输藏在猫耳后的动作，由本地测试响应返回识别结果。`--choice cushion` 选择数到三，再点击坐垫。两条路径都检查四句录音、六条界面消息、五条上下文记录、单次选项写入和普通聊天恢复。`eyes` 在 Cubism 最终提交时记录闭眼、偷看和再次闭眼的帧数。对应的 `*Ms` 减去 `capture.offset` 即影片中的毫秒位置。

第 7、8 天的头像来自合成档案，第 9 天 `peek` 在浏览器模拟桌面能力，`web` 不提供该能力。第 11 天给记忆浏览器提供合成印象。第 14 天使用游戏提供的练习画板。原版页面之间切换时，录像只采集当前交互窗口。

### 逐句口型检查

录制后查看 `result.json` 中的 `mouth`。检查器在 Live2D 绘制前的 `beforeModelUpdate` 事件里采样 `ParamMouthOpenY`，按语音编号记录最小值、最大值、变化幅度及开口帧数。`peakRequest` 是控制器发出的峰值，可与实际采样对照。单句变化幅度大于 0.08、且至少两帧的开口值高于 0.08 时标为 `enough: true`。这是排查整句闭口的经验阈值，实际字幕、口型同步和遮挡仍要看成片。流程通过标志 `ok` 与此诊断分别记录。

第 4 天的 `1-404` 出声时只有小猫召回按钮，标为 `enough: null`。第 15 天有独立的角色渲染器，直接从成片检查画面与声音。

## 隔离范围

`session.cjs` 内部通过 `uv run --offline` 启动 `host.py`，只监听随机回环端口。每次新建临时 Chromium 上下文，关闭外部请求及服务工作线程。使用仓库的网页模板、打包脚本、角色、音频和 UI。后端进度、剧场回执、偏好、身份均只在测试进程中有效，WebSocket 仅响应心跳和文本会话建立。测试不读取真实档案，不连接模型、记忆服务或用户正在运行的桌面端。需要合成资料的专项检查可单独设置环境变量 `YUI15_PHOTO_QA=1`。此测试范围不包含 Electron 跨窗口交互或线上服务。
