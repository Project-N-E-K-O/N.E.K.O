# 悠怡的十五天实机教程与离线试播

## 观看旧版独立试播

旧版离线包保留了邀请悠怡坐下、给座位起名的试演。主应用已改为先喂棒棒糖，再在沙发上玩藏糖。实机流程见[应用中的行为](#应用中的行为)。

解压离线包，双击 `index.html`。放映厅和十五天目录支持简体中文、繁体中文、英语、日语、韩语、俄语、西班牙语、葡萄牙语。建议用桌面版 Chrome 或 Edge，或横屏打开。

| 入口 | 体验 |
| --- | --- |
| `index.html` | 第 15 天两条分支、初见、日常演出与实测 |
| `days/index.html` | 十五天目录，前两周的独立互动和最后的短剧 |
| `first-minute.html` | 原版首题、给座位起名的试演、日常动作的触发与限制 |
| `stage.html?lang=zh-CN#first` | 先邀请她坐下，或提醒她别挠沙发。再在原聊天框起一个名字，看它缝到布牌上 |
| `stage.html?lang=zh-CN#15` | 演《雨还没停？》，谢幕后可自行选择是否看选剧演示 |
| `stage.html?lang=ja#daily` | 四段独立日常互动。暂停、静音与重播按钮位于画面上方 |
| `listening.html` | 八语共 264 组主备选对听，可展开中文选音记录 |
| `props.png` | 行程、行李牌和时钟的八语对照 |

每种语言有六段录像，位于 `clips/{语言}-{选段}.mp4`。其中 `a` 和 `b` 是短剧与选剧引导，`meet` 是座位命名，`first` 是无声的原版动作对照，`daily` 是日常演出，`live` 使用真实的 Live2D 动作层与本地模拟对白。另附的中文十五章连映版最后一章采用打雷分支，包含选剧引导。

文件版不连接聊天服务，不改档案或实机教程进度。座位名只在当前画面使用。谢幕时停在悠怡说完最后一句话之后，不提供模拟聊天。只有选择「去小剧场看看」才会播放第 1512 句教学提示。选剧引导打开原版设置和选剧界面，到「开始」按钮为止。

## 应用中的行为

- 新用户首次启动进入十五天教程。按本地自然日依次出现，没打开应用的日子不会跳集。选「稍后再看」保留当前集，选「跳过今天」结清当前集。可关闭自动提醒，仍能从「记忆浏览 → 新手引导」重播任意一天。
- 从七天版升级时，已完成或跳过的天数继续有效。已经全部结清、明确关闭自动提示或原先已迁移为老用户的档案不会重新弹出。单集重播不改正常进度。只有用户明确重置教程时，才从第 1 天重新开始。
- 第 1 天，悠怡先说「喂？我是林悠怡！」。点聊天条的肉垫回一句预填的「喂？」，再从「＋」里拿起棒棒糖，递到嘴边点一下。最多可以喂三口，再点棒棒糖就能放下。选一句话回应她之后，还可以试着向下滚动缩小形象。练习消息不会发出去，实际调整的大小会保留。
- 首次完成第 1 天并关闭托盘提示后，悠怡会在沙发上提议「咱们玩藏糖吧！你藏，我找！」。在真实聊天框里可以点选或自己写。让她闭眼，或者听她数到「二点五……三！」。等她问「藏好了吗？」，把糖藏在她的坐垫底下或猫耳朵后面，两处有不同的收尾。重播或恢复历史不会再自动演一次。
- 第 1 至 14 天由 `static/tutorial/yui15/` 调度。手动操作直接落在原窗口控件上。需要练习输入、导出、停止任务或画图时，使用原组件和隔离的练习数据。用户主动缩放、锁定、调整偏好等会沿用真实设置。合照只在用户选择后使用档案头像，用户可自行保存。
- 新流程只按需加载当前语种和当天的脚本。每种语言有 110 条主流程和沙发藏糖录音，另有 12 条剧场音频。构建会校验并解压 `assets/tutorial-audio/` 中的八个语言包。单独检查音频前，可运行 `uv run --no-sync python -I -X utf8 scripts/tutorial_audio.py` 准备资源。音频和字幕复核用 `node experiments/yui-week/extract-app.cjs --check --decode` 与 `node experiments/yui-everyday/build-app.cjs --check --voices-only`。从本地母带重建前两周和初见时，按[主应用配音](../yui-week/README.md#主应用配音)同时传入 `--write`、`--masters`、`--candy` 和 `--seat`。操作与片段验证见 `tests/frontend/yui15_browser/README.md`。
- 第 15 天正式进入《雨还没停？》，用户选择了解更多小剧场时才会播最后一句引导并打开实际选剧页。选中剧本后由用户决定是否开始。也可以单独点击四芒星快捷面板的「教程小剧场」，不改自然进度。也可在主页打开 `/?encounter=rain-v1` 看到直达按钮。用户点击才入场。演出有两条分支，A 逗她的耳朵，她躲起来，B 学打雷，吓了她一跳。两条分支在同一句话收尾。
- 悠怡说到「再待一会儿」时脸颊渐红。接下来约 2.3 秒，她先抿住嘴，垂眼低头，闭眼笑了一下，又悄悄抬眼。她别过脸，轻声补上「刚才那句，是剧本里的。」随后谢幕。只有点开选剧演示才会继续播放引导。
- 在谢幕页或选剧返回页点「接着聊」，会回到原版聊天框，保留草稿。应用等你自己发消息。五分钟内，同一角色的下一次普通文本请求可以收到临时提示，其中标明了这是教程小剧场、悠怡的角色、选中的分支和收尾两句，注明「再待一会儿」出自剧本。由用户自己决定聊什么。其他角色能评论这场戏，身份保持不变。有效演出最长十五分钟。换角色、重连或过期会使交接失效。
- 临时提示只在这一轮构造请求时读取，不单独生成回答，不冒充用户发言，不写入长期记忆。用户主动发送的消息和实际助手回复照常进入对话。后续沿用本次真实聊天的上下文。支持文本客户端及其独立语音转文字入口，原生实时通话期不开放这个入口。跨窗交接由主角色窗负责，Electron 的紧凑聊天窗口接收打开请求。
- 普通聊天的动作依据角色回复和实际语音。全句表示挪开可触发约 4.8 秒让位，单独说「我听着呢」可侧耳，开头的角色动作如「（悄悄靠近）」可触发害羞靠近。好奇短问和放轻声音的靠近还要看真实发声、音高、停顿或音量。句首笑声结合愉快情绪可轻跳。用户照抄这些话不会直接指挥角色。
- 靠近有好奇、轻柔和害羞三种节奏。用当前句的情绪、犹豫和语气选定一次。害羞时先看过来，再垂眼、微微抿嘴，闭眼笑一下，重新对视后退回原位。她还在说话时，先多看一会儿，嘴巴继续跟随原口型。声学判断沿用现有播放器的响度和基频，听到停顿后观察恢复发声的前 140 毫秒，确认至少两个独立音高观测和持续变轻，才考虑靠近，不延后语音。
- 关闭语音时，文字仍能触发表演。普通文字在收齐后等约 1.5 秒，无台词的纯动作可以更早进入。语音状态还未知时保留较长的等待，避免和迟到的语音抢跑。调试和无头录制说明见 `tests/frontend/live2d_chat_demo/README.md`。
- 普通聊天中连续输入超过 1.5 秒、至少三次有效编辑，停笔约 0.9 秒，悠怡会有机会轻轻侧耳。打字通知只含时间戳与是否在普通输入框编辑，不读文字，继续输入即归位。网页、Electron 同窗和分窗的实测见 `tests/frontend/yui15_electron/typing.cjs` 及 `frontend/app-shell/src/chat-host/face-typing-relay.test.ts`。
- 同一轮回复最多一次动作。明确动作至少间隔 2.5 秒，语气推断的动作至少间隔 6 秒，两次侧耳至少间隔 8 秒。停笔侧耳不抢下一次回答的其他动作。轻点角色的日常反应仍间隔至少 16 秒。形象菜单的「神态 → 靠近与让位」尊重用户关闭和系统减少动态效果。拖动、滚轮、锁定、贴边、专属触摸动作、教程或剧场占用等状态优先。

## 应用版小剧场

应用里的《雨还没停？》在 `static/tutorial/encounter/` 下。它直接使用已有的悠怡模型、Cubism、PIXI 和本地最新的 React 聊天组件。练习用的选择框在单独的 iframe 中运行，不连接聊天服务。每次只加载所选语种的 12 段配音。完整离线试玩包继续支持无需启动应用的文件播放。

新检出时，在仓库根目录运行 `uv run --no-sync python -I -X utf8 scripts/tutorial_audio.py` 解包，再运行 `node experiments/yui-everyday/build-app.cjs --check`。这会检查八语字幕、口型帧、MP3 帧与校验码、解码采样数和页面是否一致，无需安装 FFmpeg。去掉 `--check` 可以重建应用页，直接复用已解包的配音。安装 FFmpeg 后加上 `--check --decode`，还会逐句解码，按每 800 个采样点核对一帧口型音量。

从已授权的本地母带归档 `yui-voices-masters.zip` 导入时，使用带有 libmp3lame 的 FFmpeg，无需联网或调用语音合成服务。在仓库根目录运行，将 `$kit` 改为实际解压目录。第一条构建命令重新编码并对照现有 96 条配音，不写应用目录。第二条命令只在候选目录生成声音文件。

```powershell
$kit = (Resolve-Path "./yui-voices-masters").Path
node experiments/yui-everyday/build-app.cjs --voices "$kit/encounter/voices" --masters "$kit/masters" --voices-only --check --decode
node experiments/yui-everyday/build-app.cjs --voices "$kit/encounter/voices" --masters "$kit/masters" --voices-only --out "./yui-voice-preview" --decode
```

`--voices` 直接指向存放八份 `<语言>.js` 的目录，每份只需终章 1501 至 1512 的 128 kbps 原声。沙发藏糖的 1601 至 1606 由前两周的导入器从 `seat/` 单独读取。母带目录也可用 `YUI_AUDIO_MASTERS` 指定。每句母带为 `masters/<语言>/3-<编号>.wav`，使用已裁切并调好响度的 48 kHz 单声道浮点 PCM。构建时用母带目录上一级的 `manifest.json` 核对台词、采样数、原声保留标记 `keepOriginal` 及输入文件的 SHA-256。

每种语言的 1510 和 1511 保留原始 128 kbps MP3 和口型帧，另外十句从 PCM 母带直接编码为 96 kbps MP3。口型音量根据成品重新计算，沿用原有音高、情绪与字幕时间。验收后省略 `--out` 即可输出到应用目录。此时先运行 `uv run --no-sync python -I -X utf8 scripts/tutorial_audio.py --pack`，再构建或启动开发环境。否则补构建会用旧包覆盖未打包的录音。只更新或核验八份声音文件时加 `--voices-only`，舞台页保持不变。联测说明见 `tests/frontend/tutorial_encounter/README.md`。

## 制作和复验

项目根目录用 `npm ci` 准备工作区。构建 `frontend/react-neko-chat` 和 `frontend/app-shell`，安装可用的 Chromium、Playwright、FFmpeg、FFprobe。转到 `experiments/yui-everyday`。录音与演练资料位于独立制作目录。仅重建应用配音时，使用上方的本地归档流程即可。

两周试播和日常演出共用 `YUI_AUDITIONS`，未设置时使用本目录下的 `.work/`。跨目录联测建议指定同一个绝对路径。将获准使用的原片、照片、录音与选音记录保留在本地，合成凭据只通过环境变量传入。

`art/props-matrix.png`、`gallery/first-minute.html` 和 `gallery/index.html` 是本地构建产物。首次打包请按下方顺序生成。应用使用 `static/tutorial/yui15/`、`static/assets/tutorial/yui15/` 及 `static/tutorial/encounter/`。

| 环境变量 | 用途 |
| --- | --- |
| `YUI_AUDITIONS` | 当前制作根目录，音源阶段提供 `takes` 和 `picks`，录制阶段使用 `renders` 和 `release` |
| `NEKO_YUI_DIR` | 悠怡模型根目录，默认使用应用随附模型 |
| `YUI_ORIGINAL_DEMO`、`YUI_ORIGINAL_WEEK` | 先前的首周与第二周授权试玩，用于复用原声、角色与个人档案中的头像 |
| `YUI_ORIGINAL_FILM` | 用于合片的十四章影片。早期母片需先更新第七天的拍照镜头 |
| `YUI_MASTER_DEMO` | 拍摄原连映片的首周 HTML。补拍时沿用相同的标题和 Live2D 渲染器 |
| `YUI_AUDIO_MASTERS` | 执行 `shoot/assemble.cjs install` 时需要，指向已授权归档的 `masters/`。其中的母带须与 `release/voices/` 的选音一致 |
| `YUI_AUDIO_SOURCE` | 分开制作时指向含已审音库、试听室的 `release` |
| `YUI_WEEK_OUT` | 同级目录 `../yui-week` 构建完成的分集页和配套资源 |

```powershell
if (-not $env:YUI_AUDITIONS) { $env:YUI_AUDITIONS = Join-Path (Get-Location).Path '.work' }
node audio/build.cjs
node audio/check.cjs
node audio/proofbook.cjs
node audio/proofbook.cjs --check
node art/check-props.cjs
node gallery/first-minute.cjs
node shoot/assemble.cjs player install
node shoot/batch.cjs record --takes a,b,meet,daily --jobs 3
node shoot/finish.cjs
node runtime-proof/first.cjs record
node runtime-proof/movie/localize.cjs
node shoot/assemble.cjs player episodes posters
node i18n-audit/check-addresses.cjs --media $env:YUI_AUDITIONS --release (Join-Path $env:YUI_AUDITIONS 'release')
node shoot/audit.cjs --check
uv run --no-project --python 3.11 python ../../scripts/yui_tutorial/package.py (Join-Path $env:YUI_AUDITIONS 'release') (Join-Path $env:YUI_AUDITIONS 'NEKO-encounter-15days.zip')
```

第 1511 句的主选和备选都保留原声气口，编码目标为 −20.3 LUFS。换配音时，先按各语种实录更新 `theater/rain-timing.js` 的尾音、起音和脸红时标。两句之间约 2.3 秒从上一句的可听尾音量到下一句起声。验收时用成片复查，不能直接拿两个文件的间距当成留白时长。

`player` 按最新时标更新离线放映页。`install` 只重建应用终章和对应配音。影片、合照和未选中的录音均不随应用安装。`episodes` 只拷贝页面实际引用的脚本并校验文件名摘要。修改动作、台词、时长或字幕后，给录制命令加 `--force` 重录相关分支。

### 连映版

补拍脚本读取新版拍照提示、比心动作和已经获准的头像。原片第 8040 到 8094 帧显示提示。再保留 4 帧倒数，接到下一个关键帧。合片会核对全部原声和其余视频包。以下步骤仅适用于这版 30 fps、1600 × 900 的中文十四章母片，脚本会校验输入文件摘要。使用已修复的十四章影片时，直接配置 `YUI_ORIGINAL_FILM` 并运行 `node shoot/join.cjs`。

```powershell
$frames = Join-Path $env:YUI_AUDITIONS 'retake7'
node ../yui-week/qa/record-pose.cjs $frames
node shoot/restore-photo.cjs $frames
$env:YUI_ORIGINAL_FILM = Join-Path $env:YUI_AUDITIONS 'NEKO-days-01-14-restored.mp4'
node shoot/join.cjs
```

### 验收

- `node --test i18n-audit/check-addresses.test.cjs` 回归八语称呼。制作、选音和打包后，用上面的 `check-addresses.cjs` 命令复核展示文字与口播转写。数据字段名、导出桥的兜底和真实发言分开检查。
- `theater/rain-timing.js` 记录八语脸红时点及两段录音本身的首尾留白。录音换版时重新核听两句，剧中停顿从前句尾音算到后句起音。`node --test theater/rain-timing.test.cjs theater/rain-clock.test.cjs shoot/audit.test.cjs` 检查表情节拍、暂停、掉帧和音画时序。
- `node chat/interactive.cjs`、`node theater/audit-15b.cjs` 检查原版 UI 交互、暂停、重试、文字输入与选择。
- `node gallery/check-time.cjs` 和 `node gallery/check-languages.cjs` 检查录像时标、语言切换和布局。
- `node shoot/audit.cjs` 核对 48 支影片、320 个口播起点及所有文件的允许清单。
- 项目根目录的 `tests/frontend/tutorial_encounter/` 覆盖从真实舞台回到真实 React 输入，经过本地 FastAPI 与会话管理器，到模型请求构造的链路。夹具模拟传输与模型输出，不会访问用户账号。
