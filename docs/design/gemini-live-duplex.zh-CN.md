# Gemini Live Duplex 1 语音试用

在已有 Gemini 预设下启用。使用自定义地址的配置不会被环境开关替换。普通 Gemini Live 1 Minimal 与免费 Realtime 继续使用各自的入口。

```powershell
$env:NEKO_GEMINI_LIVE_DUPLEX = '1'
uv run python launcher.py
```

- 在 Gemini 内置 `gemini-3.8-live` 预设中，Duplex 开关优先于 Minimal。也可直接指定 `gemini-live-duplex-1`。关闭开关并换回原型号重启，即恢复原线路。当前试用需要原生麦克风输入，启用独立 ASR 时请先切回兼容线路。
- 使用 [Google Live Interactions](https://aistudio.google.com/docs/live-api/live-interactions) 和 [Duplex 1](https://aistudio.google.com/docs/live-api/duplex) 的 `v1beta` 接口，`store=false`，思考档为 `low`。不额外启动 N.E.K.O. 的 GPT-Live 预判，不启用 Google 搜索、摄像头或屏幕视频。连接创建时一次性声明当前语音工具。重新连接同一 interaction 时不重放已发音频或重复执行相同编号的工具。
- 16 kHz PCM 输入，24 kHz PCM 输出。手动进入语音或声纹激活后，在麦克风没有新帧的间隔补全零音频。**静音仍占用连接并可能计费。** 回到声纹待机并结束当前响应后关闭连接，结束语音也会关闭。请用耳机或开启回声消除，避免扬声器回灌。
- 双方字幕按来源和编号跟踪，忽略临时识别结果，复用已有连续会话的停顿与交付机制。将提前到达的音频留在本地可撤销队列，给播放器的提前量目标约 250 毫秒。自然附和交给模型。明确停止会清本地缓冲，不能保证已经交给设备的音频立刻停止。按停后仍可对话，当前 interaction 的工具会暂停，即使服务器要求换线也不恢复。待机断开再唤醒或手动重开语音后，新 interaction 恢复工具。按停不会为了重置工具而自动重连。
- 仅收到真实 `function_call` 后才走现有异步工具回调，带原编号回传结果。模型口头说要做不构成调用或成功。暂不支持独立文字轮次、会话中静默插入、主动文字播报、旧版双连接预热及图片输入。服务端要求换线时使用原 interaction ID。
- 实测使用合成录音。已有中文语音与双向转写，5 次短测中（1 次直接 SDK、4 次项目客户端，含英文及一次 medium 对照）未观测到真实工具事件。真实 SDK 发送的请求已离线核对含函数声明。模拟事件的去重、异步回传、取消和换线不等于线上模型愿意调用。没有测真人声纹、长时稳定性或整小时费用。
