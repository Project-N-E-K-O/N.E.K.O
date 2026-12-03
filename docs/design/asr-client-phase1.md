# Phase 1/2 ASR client

> **文档状态：已实现的设计记录。** 下文的实时 Session 公共契约仍由 `main_logic/asr_client/` 的代码和测试执行；之后新增的公共导出、离线 ASR 和「语音识别」槽位见文末「2026-12-03 状态」。代码与本文不一致时以代码为准。

Phase 1 冻结一条只负责“实时 PCM 输入、整轮文本输出”的公共链路：

```text
玩家麦克风 PCM
  -> RealtimeAsrSession
  -> Core 对应的 ASR worker
  -> final 文本
  -> on_input_transcript(text)
```

实现按现有 `tts_client` 的职责分层组织为公共入口、公共基础层、唯一注册表和 workers。ASR 本身使用 asyncio 长连接；一次 `commit` 只结束当前 utterance，不关闭 Session。

## 公共接口

`main_logic.asr_client` 只稳定导出：

- `AsrSessionConfig`
- `RealtimeAsrSession`
- `create_asr_session`

worker 解析器是包内实现。调用方不得直接实例化 provider worker，也不得依赖内部 command/event 类型。

```python
from main_logic.asr_client import AsrSessionConfig, create_asr_session


async def on_transcript(text: str) -> None:
    print(text)


async def on_error(message: str) -> None:
    print(message)


session = create_asr_session(
    core_type="qwen",
    config=AsrSessionConfig(
        language="zh-CN",
        input_sample_rate_hz=48_000,
        endpointing_mode="manual",
    ),
    on_input_transcript=on_transcript,
    on_connection_error=on_error,
)

await session.connect()
await session.stream_audio(pcm16le_chunk, sample_rate_hz=48_000)
await session.signal_user_activity_end()
await session.close()
```

仅联调公共骨架时，可在进程环境中显式设置：

```text
ASR_PROVIDER=dummy
```

dummy 不进入持久化 Core 配置和设置 UI，也不会成为未实现 Core 的自动 fallback。

## 已冻结的行为

- 生产 ASR 跟随 `core_type` 路由；一个 Session 只使用一个 worker，不跨供应商 fallback。
- 公共断句语义只有 `manual` 与 `provider`。`manual` 下 `signal_user_activity_end()` 发送 `commit`；`provider` 下不发送 `commit`，只刷新本地 48 kHz 流式重采样器尾部，最终断句由供应商决定。`server_vad`、`endpointing` 等厂商字段只存在于 worker 内部。
- 默认模式跟随 Core 路由：`qwen`、`qwen_intl`、`openai`、`step`、`grok` 使用 `provider`；`glm`、`gemini` 使用 `manual` 并由 Smart Turn 切分。Soniox 区域优选路由同样使用 `provider` 和自身 `<end>`。这些流式 Provider 以服务端 endpoint/final 为权威，完全不加载 Smart Turn。
- `endpointing_mode` 在 Session 创建时冻结，不能通过 `update_session()` 动态切换。
- 公共输入固定为单声道 PCM16LE，支持 16 kHz 和 48 kHz。公共层将 48 kHz 流式转换为 16 kHz；一个 Session 首包锁定输入采样率。
- 空音频块是 no-op；非空音频必须为偶数字节，单块最多一秒。
- 每个 utterance 只有首个有效、非空 `final` 调用 `on_input_transcript()`。即使供应商乱序返回多个 final，业务回调仍按 commit/语音开始顺序交付。`partial`、重复 final、冲突 final 以及 clear/close 后到达的旧 final 都不进入业务回调。
- 内部事件用 `generation + buffer_epoch + utterance_id` 关联，不能按 transcript 文本去重。
- callback 串行执行；业务 callback 失败不破坏 provider receive loop。
- worker `error` 终止当前 Session，只报告一次连接错误，不自动重连。恢复时由调用方创建新 Session。
- `close()` 幂等；可预知的未知 Core、未实现 backend、blocked backend 和配置错误在 `create_asr_session()` 阶段同步失败。

## 阶段边界与当前集成

以上接口与冻结行为描述 Phase 1/2 建立的公共契约。当前 Phase 3 在该契约上提供唯一路由表、dummy worker、Qwen/OpenAI/Step/Grok WSS worker、GLM/Gemini 分段 ASR worker 和 Soniox 流式 worker。Step 已按服务端真实事件拆分 audio item 与 transcription item，并通过有效凭据下的 Provider 单轮、同连接双轮和 clear/reconnect 验收；registry 仅发布 `provider` 模式并标记为 `implemented`。Grok 同样已通过有效凭据下的单轮、多轮和重连 WSS 验收；GLM/Gemini 由会话级 Voice Turn Adapter 为需要 Smart Turn 的路由提供断句，Soniox 则以供应商 `<end>` 为权威终点。

Phase 1/2 原本不修改小游戏、`game_router`、`websocket_router.py`、现有 `streaming.py`、`OmniRealtimeClient`、普通语音链路或生产开关；这是历史阶段边界，不是当前集成状态。Phase 3 已接入独立 ASR 会话生命周期和 Realtime Arbiter，并将有效 final 通过既有 Omni 文本入口注入一次、请求一次响应；小游戏与 `game_router` 仍不在本阶段范围内。

Phase 3 已接入独立 ASR 云服务，以及用于 GLM/Gemini 分段 ASR 的 Smart Turn；Silero/RNNoise 检测能力只负责无人说话时的本地节流和智能启停，不取得流式 ASR 的逻辑断句权。声纹和跨会话全局节流仍不在本阶段，且 ASR Session 本身不持有 LLM 回复、TTS、工具调用或产品路由。后续真实服务继续通过新增 worker 实现相同的 request/response 合同，不改变上述公共调用方式。

## 2026-12-03 状态

以下是本文写成后合并、改变了上文部分表述的内容：

- **公共导出变多了**：`main_logic.asr_client` 的 `__all__` 现在除 `AsrSessionConfig`、`RealtimeAsrSession`、`create_asr_session` 外，还有 `AsrConfigRead`、`AsrCoreCapabilities`、`VoiceIdentityActivationResult`、`get_asr_core_capabilities`、`get_asr_slot_override`、`is_local_asr_available`、`read_asr_config`。上文「只稳定导出」三项的说法已不完整。
- **离线 ASR（#4104）**：新增 `main_logic/asr_client/offline.py`，与实时 Session 并列：输入一整段 16 kHz PCM16 录音，返回一条转写文本（入口 `transcribe_recording()` / `resolve_offline_transcriber()`）。它复用实时侧的 provider 选择，但不经过 `IndependentAsrRuntime`，没有麦克风令牌、断句、声纹。每个 provider 在注册表的 `AsrProviderMeta.offline` 里声明做法：`request`（GLM、Gemini、faster-whisper、OpenAI、xAI 按文件请求）、`session`（Qwen、Soniox、dummy 用 manual 模式的实时 Session 回放）或 `unsupported`（报 `ASR_OFFLINE_NOT_SUPPORTED`）。超过 provider `max_segment_ms` 的录音在这一层切段后拼接；失败统一抛带机器码的 `AsrOfflineError`。
- **第一个离线调用方：聊天窗语音消息（#4111）**：`main_routers/audio_message_router.py` 提供 `/api/audio-message/status` 和 `/api/audio-message/transcribe`。聊天窗最多录 30 秒，转写结果走普通文字消息发送，录音不保存。
- **「语音识别」槽位（#4200）**：`main_logic/asr_client/slot.py`。开启自定义 API 且 `asrModelProvider` 不为空/不是跟随 Core 时，槽位覆盖所有 Core（含免费 Core）的 ASR 路由，优先级高于 Core 路由和用户选的本地 provider。可选 `openai`、`grok`、`glm`、`gemini`、`qwen`、`qwen_intl` 和自定义 OpenAI 兼容端点；目前只有 `request` 传输（每个 Smart Turn 切出的 utterance 一次非流式 HTTP 请求），对应注册表里独立的键（各厂商的 `*_request` 与自定义端点的 `custom`），不复用 Core 的流式键。槽位已选但配置不全或缺凭据时直接失败，不回落到 Core 的 provider。因此上文「生产 ASR 跟随 `core_type` 路由」只在槽位未启用时成立。
- Soniox worker 目前使用 `stt-rt-v6` 模型，API key 在 WebSocket 握手时以 `Authorization: Bearer` 头发送（#3396）。
