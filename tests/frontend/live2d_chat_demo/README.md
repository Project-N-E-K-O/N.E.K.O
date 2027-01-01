# Live2D 对话录制

仅在本机隔离环境中使用合成输入和获准的测试音频。禁止使用真实对话、用户档案或日用服务地址。视频会显示聊天内容，声轨包含助手语音。

在仓库根目录用 Windows PowerShell 操作。先备好 Node.js、Playwright 及完整 Chromium、FFmpeg、FFprobe、uv 和已安装项目依赖的 Python 环境。构建 `frontend/app-shell`、`frontend/react-neko-chat`，将完整悠怡模型解包到 `static/yui-lolita`。

```powershell
$d = 'tests/frontend/live2d_chat_demo'
$env:QA_PYTHON = (Resolve-Path '.venv/Scripts/python.exe').Path
```

## 固定对白

保存为 `case.json`，在同一目录准备与回复对应的 `reply.wav`。多轮按顺序追加到 `turns`。

```json
{
  "locale": "zh-CN",
  "core": true,
  "model": {"x": 1278, "y": 1442, "scale": 0.275},
  "turns": [
    {"user": "方便听我说两句吗？", "reply": "我听着呢。", "emotion": "shy", "audio": "reply.wav", "delay_ms": 450, "after_ms": 3100}
  ]
}
```

```powershell
node "$d/capture.cjs" --script case.json --out recordings/fixed-01 --fps 60
```

客户端通过 uv 离线启停 `host.py`。两种固定模式均使用原版 React 输入框、WebSocket、播放和动作层。`core: true` 让生产 Core 处理输入和输出，模型回复和语音取自稿件。省略 `core` 时测试端直接回包，适合检查前端。

`audio` 可省略，支持相对稿件路径的 MP3、WAV 或 48 kHz 单声道有符号 16 位小端 PCM（`.pcm`）。`delay_ms` 默认 450。可用 `--python` 和 `--model-dir` 指定固定模式的解释器和模型目录。

## 现场对话

隔离服务为每次运行建立临时档案。`NEKO_DEMO_DIR` 可指定临时目录的上级。如需预填分词缓存，将 `NEKO_DEMO_ENCODING_FILE` 指向本机已缓存的 `o200k_base.tiktoken` 单个编码表文件，服务校验摘要后复制到隔离缓存。不要传入个人缓存目录。

在第一个终端执行以下命令。`--check` 仅离线检查配置和资源。`--serve` 会调用在线对话与语音服务，须先确认允许发送合成内容。`uv run --offline` 只限制依赖获取。

```powershell
uv run --offline --no-project --python $env:QA_PYTHON python -I -B "$d/sandbox_stack.py" --check
uv run --offline --no-project --python $env:QA_PYTHON python -I -B "$d/sandbox_stack.py" --serve
```

可在 `--serve` 后加 `--text-only` 关闭语音，或加 `--inworld` 使用获准的试音服务。后者需要环境变量 `IW`、`NEKO_DEMO_VOICE`，两种选项互斥。

保存以下内容为 `live.json`。现场模式只指定合成输入，回复由模型生成。`returning` 用于简中隔离档案，录制前处理初次引导和风格选择。

```json
{"locale":"zh-CN","returning":true,"turns":[{"user":"能听我讲一个小故事吗？","after_ms":3100}]}
```

第二个终端从仓库根目录运行，粘贴第一个终端打印的 `READY` 后的完整回环地址。结束后在服务终端按 Ctrl+C 或创建它打印的 `STOP` 路径所指的空文件，等待服务退出。

```powershell
$origin = Read-Host '粘贴 READY 后的地址'
node tests/frontend/live2d_chat_demo/capture.cjs --origin $origin --script live.json --out recordings/live-01
```

## 时序与验收

- 每轮 `typing_ms` 默认每字 75 毫秒，`hold_ms` 默认输入后等 320 毫秒再回车，`timeout_ms` 默认 90000。`after_ms` 默认轮间 1600、末轮 2600。连续动作需留出冷却时间，普通动作至少间隔 5 秒。每段视频须长于 1 秒且短于 15 分钟。
- 现场默认等语音结束。纯文本或预期回复可能全为括号动作、没有朗读时，给该轮加 `"expect_audio": false`。仍须收到文字和回合结束。已开始的语音会等播完，迟到的语音可能被截断，因此这类录制不能证明语音完整。
- 每次 `--out` 指向新目录。检查 `chat.mp4`、`assistant.wav` 和 `trace.json`。画面为 1600×900，`--fps` 支持 30 或 60，默认 60。实采帧率看 `capture.captureFps`，各轮发声和模型位移看 `turns`。
