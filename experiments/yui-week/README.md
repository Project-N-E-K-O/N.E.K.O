# 前两周的八语试播

主应用的第 1 天从「喂？」开始。用户在练习聊天条回话、拿起棒棒糖喂悠怡，再用滚轮试着调整形象大小。首次完成后，关闭托盘提示可进入沙发藏糖。新版配音的重建方法见[主应用配音](#主应用配音)。

## 旧版离线试播

`landing` 生成十五天目录。首周使用原版聊天、浮动菜单、插件管理器和记忆编辑。第二周包含档案、让位、卡面、回忆、行李、下班倒计时与猜画。翻到第 15 天会转入同一离线包的教程小剧场。

所有输入只用于演示。第 7 天沿用获准使用的上一版试播头像，第 8 天用同一张合照的照片区域重新排题字。「小满」是档案教学的练习名。拍照不会调用摄像头。插件列表、记忆、署名和导出内容都使用演练数据。用户可以主动保存自己的合照。

## 主应用配音

正常构建会校验并解包教程语音。若要在新检出的工作树中单独检查配音，从仓库根目录运行下列命令。第一条命令准备静态文件，后两条用 Node.js 核对八种语言的台词、字幕、帧数、码率、音频头和正文校验码，并按编码延迟与尾部填充计算精确采样点数。

```powershell
uv run --no-sync python -I -X utf8 scripts/tutorial_audio.py
node experiments/yui-week/extract-app.cjs --check
node --test experiments/yui-week/extract-app.test.cjs
```

重建使用已授权的本地母带归档 `yui-voices-masters.zip`，需要 Node.js 和带有 libmp3lame 的 FFmpeg。解压后将 `encounter/`、`masters/`、`candy/`、`seat/` 与 `manifest.json` 保持在同一层。`encounter/` 提供两周和终章的精简音库及时间数据。`candy/` 是首日喂糖，`seat/` 是沙发藏糖，其余母带在 `masters/`。所有 WAV 均已裁边并调整响度，格式为 48 kHz 单声道 float32 PCM。全程无需联网、凭据或合成服务。

在仓库根目录运行，将 `$kit` 改为实际解压目录。`--write` 重建第 1 至 14 天和沙发藏糖的配音，`--check --decode` 只检查仓库现有成品。若需指定临时目录，可设置 `YUI_AUDIO_TMP`。

```powershell
$kit = (Resolve-Path "./yui-voices-masters").Path
node experiments/yui-week/extract-app.cjs --write "$kit/encounter" --masters "$kit/masters" --candy "$kit/candy" --seat "$kit/seat"
node experiments/yui-week/extract-app.cjs --check --decode
```

主应用每种语言包含沙发藏糖 6 句、首周 68 句和第二周 36 句。八语共 880 句，其中 864 句从 WAV 母带直接编码为 96 kbps MP3。导入时仍核对旧版离线试播的首周 87 句，跳过当前教程不播放的 19 句（`1-105`、`1-106`、`1-111`、`1-801` 至 `1-809`、`1-901` 至 `1-904`、`1-1204`、`1-1301` 和 `1-1303`）。第二周的同号台词内容不同，保留全部 `2-` 录音。

- `--masters` 也可通过 `YUI_AUDIO_MASTERS` 指定。`manifest.json` 按语言和录音编号列出母带路径、采样数及校验值。例如 `zh-CN/1-101` 的 `masterSha256` 指向 WAV 摘要，`mp3.original.sha256` 对应精简音库里的 128 kbps 输入，`mp3.release.sha256` 对应应用成品。藏糖六句直接从独立 WAV 编码，`mp3` 下只需 `release` 的码率和摘要。
- 第 13 天的 `2-1302` 直接保留已确认的 128 kbps 原声。第 1 天的 `1-103` 使用新录的棒棒糖台词，直接保留已确认的 128 kbps 新录音。每种语言的 `candy/<语言>/` 必须同时提供 `1-103.wav`、`1-103.mp3` 和包含完整台词、字幕、时长、情绪及口型的 `1-103.json`。工具验证母带、录音和对白签名，不能用旧放映包的这句录音替换新录音。
- `--seat` 读取 `seat/<语言>/` 下编号 `0-1601` 至 `0-1606` 的同名 `.wav` 和 `.json`。每份 JSON 包含 `text`、`duration`、`mood`、`cues`、`frames` 和 `fps`。工具对照八语剧本及仓库内 `dub/seat-signatures.json`，核验母带、源表演数据以及成品 MP3 和对白的组合摘要。旧离线试播的座位命名录音不参与重建。

只更新沙发藏糖时，在已有完整音库的仓库根目录运行下方命令。八语全部通过预检后，工具只写入有变动的藏糖 MP3 和各语种的对白 JSON。`--decode` 在此模式下只复核这 48 句。

```powershell
node experiments/yui-week/extract-app.cjs --write-seat --seat "$kit/seat" --decode
```

**先打包，再构建。** 构建或开发启动器触发的补构建会用已提交的语音包覆盖 `static/` 中尚未打包的录音。试听新录音时请保留母带，直接核对导出的文件、字幕和口型。人工审核通过后，先运行 `uv run --no-sync python -I -X utf8 scripts/tutorial_audio.py --pack` 更新源包，随后用 `uv run --no-sync python -I -X utf8 scripts/tutorial_audio.py --check` 只读校验。检查通过后再构建应用，提交时一并带上改动的语言包、清单和对白。

重新选音时，可用 `node experiments/yui-week/extract-app.cjs --review-seat --seat "$kit/seat"` 将候选签名输出到终端。逐句试听并核对字幕、情绪和口型，确认后再把输出以 UTF-8 保存为 `experiments/yui-week/dub/seat-signatures.json`。使用已审归档重建时直接沿用仓库签名。

录音位于 `static/assets/tutorial/yui15/<语言>/`，台词位于 `static/tutorial/yui15/dialogue/<语言>.json`。每秒 60 帧，每帧包含 800 个采样点，末帧可能较短。工具按实际解码音量更新 RMS，保留原基频、字幕、情绪和时长。`--decode` 会逐条核对解码后的采样点数和每帧 RMS。第 15 天使用同一归档的 `encounter/voices/` 与 `masters/`，[由教程小剧场单独打包](../yui-everyday/README.md#应用版小剧场)。

## 旧版离线试播的合成及选音

前两周按不同命名空间管理台词。首周互动里的 801 和第二周的 801 是两件不同的事。请将彩蛋的录音和选音存入单独目录。首周每种语言有 87 句，包含彩蛋及保留台词。第二周每语有 36 句。八种语言都使用新版棒棒糖录音。简体中文的其余台词沿用原版录音。其他语言每语使用 104 条主线及分支录音、13 条彩蛋录音，加上 6 条日常表演中已选定的录音。第 10 天分段字幕使用各语言实际起音，第 13 天数到三、二、一和下班时分别翻钟。

默认制作目录为同级 `../yui-everyday/.work/`。跨目录构建时，两套脚本使用相同的 `YUI_AUDITIONS` 绝对路径。`YUI_WEEK_OUT` 默认指向制作目录下的 `days/`。原片、照片、录音和生成的分集页留在制作目录。`index.html`、`index2.html` 和 `qa/` 下的第二周播放器、控件及八语文案是构建输入。

| 输入 | 内容 |
|---|---|
| `YUI_CANDY_DIR` | 首周构建使用母带归档中的 `candy/`，各语种均核对新版 `1-103` 的录音和时间数据 |
| `YUI_ORIGINAL_DEMO`、`YUI_ORIGINAL_WEEK` | 已获准的上一版试玩文件，读取其中的固定数据，不执行页面 |
| `YUI_PHOTO_PRINT` | 上一版第 7 天练习的合照 |
| `YUI_CARD_PORTRAIT` | 第 10 天选贴纸的原始卡面 |
| `YUI_AUDITIONS` | 制作目录。读 `dub/takes`、`dub/picks` 与 `release/voices` |
| `YUI_BONUS_DIR` | 单独的首周彩蛋目录，包含 `takes`、`picks` |
| `YUI_ENCODING_DIR` | 可选的响度校正与口型缓存目录 |
| `YUI_WEEK_OUT` | 输出分集页及实际引用的脚本，供放映包组装 |

已有台词和授权音色时，使用仓库根目录下 `scripts/yui_tutorial/render.py` 的 `--weeks` 或 `--extra-scenes`。仅在制作机通过环境变量提供凭据，所有 Python 脚本均通过 `uv run` 调用。合成后实听并选定每个编号，确认同一人物的声音连贯、发音正确、没有多余的导演提示。只用主选数字清单构建。重新合成改用新的 take 编号，避免覆盖原始候选。

## 构建

制作完整离线试玩页时，先构建正式项目所需的 React 和应用壳，按上表指定素材与目录。母带归档只提供音频重建所需的精简音库，制作试玩页还需单独准备原版试玩素材和图片。将 `$kit` 指向归档解压目录，在本目录运行以下命令。每语单独启动 Node 进程，以固定该页的原版字典、插件资源和演出文案。缺少选音时构建会停止。

```powershell
$env:YUI_CANDY_DIR = (Resolve-Path "$kit/candy").Path
$env:YUI_DUBBED='1'
foreach ($locale in 'zh-CN','zh-TW','ja','ko','en','es','pt','ru') {
    $env:YUI_LANG=$locale
    node build.cjs
    if ($LASTEXITCODE) { throw "第一周构建失败 $locale" }
    node qa/week-stage/pack.cjs
    if ($LASTEXITCODE) { throw "第二周构建失败 $locale" }
}
node landing/build.cjs --dubbed
node check-dub.cjs --dubbed
$env:YUI_WEEK_DUBBED='1'
node qa/week-stage/check.cjs
node qa/week-stage/check-audio.cjs en pt --delay
```

若只核对翻译，可取消 `YUI_DUBBED`，同时省去目录构建的 `--dubbed`，除单独校验的首日棒棒糖录音外，沿用原中文语音和字幕时序。生成分集页后，到 `../yui-everyday` 运行 `node shoot/assemble.cjs episodes`。离线放映页只需要引用到的脚本和视频，无须联网下载模型或语音。
