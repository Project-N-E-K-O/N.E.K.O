# TTS provider 与声音来源

> **文档性质：current implementation record + proposal boundary。** Provider dispatch registry 已实现；完整的 source-first 选声 UI 和所有 voice-design 来源统一仍是 proposal，不能写成已上线。

## 当前实现

`utils/tts/provider_registry.py` 定义 `DispatchContext`、`TTSProvider`、`register()` 和 `resolve_selected()`。`main_logic/tts_client/__init__.py` 的 `get_tts_worker()` 装载 provider 并生成对应 worker；具体 worker 位于 `main_logic/tts_client/workers/`。

原生/平台声音还有 `utils/tts/native_voice_registry.py` 及 `utils/tts/providers/`。配置的持久化和 legacy 迁移位于 `utils/config_manager/voice_storage.py` 与相关 config manager 模块。

### 默认 worker 的分派顺序

1. 关闭 TTS 时直接静音。导入音色必须先验证所属账号和运行时，验证失败时禁止改用其他服务。
2. `resolve_selected()` 按已有优先级处理配置指定的服务和已保存的克隆音色。导入音色未命中时到此停止。
3. 无自定义音色时，先用 `get_native_tts_worker()` 解析明确选中的原生音色。自定义音色中，免费预设仍走默认 worker，尚未被认领的克隆仍走 CosyVoice。无本地元数据的 ID 只有通过对应服务的 `accepts_unstored_voice` 判断，才会交给核心服务。
4. `resolve_default_core_worker()` 按核心 API 名查询单独登记的 `DefaultCoreWorker`。新默认 worker 在 `tts_client` 中通过 `register_default_core_worker()` 注册，按需读取密钥，避免进入设置页或预设音色目录。Qwen 两个地区共用 worker，故障回退时分别读取对应地区的 Key。Grok 缺少 Key 时以空字符串阻止继承其他服务的凭证，OpenAI 默认分支则保留原有的 `None` 回退语义。

## 当前合同

- provider id、voice id 和“声音来源”是不同维度，不能仅凭 voice id 猜 provider；
- dispatch 使用结构化 `DispatchContext`，并由 provider 自己判断是否匹配；
- provider 注册、解析和 worker 构造保持对偶；新增 provider 不能只改 UI；
- 旧配置读取后应迁移到规范化 key，同时保留安全 fallback；
- API key、region、base URL 和模型字段属于 provider 配置，不写进 voice id；
- 未知/不可用 provider 返回明确错误或回退，不得静默路由到错误声音；
- 语音（realtime）会话是否改用外部 TTS 由 `main_logic/core/tts_runtime.py` 的 `_resolve_session_use_tts()` 判定，其中一条分支是：`TTSProvider.realtime_output_override=True` 的 provider 满足 `main_logic/tts_client/__init__.py` 中 `selected_realtime_output_tts_provider_key()` 的条件时接管出声——用户在 TTS 下拉框里明确选中该 provider，或角色声音正好是它目录里的预置音色名；已保存的自定义声音不走这条分支。接管前还要通过 `realtime_output_tts_provider_ready()`，不可用（如缺 API Key）时保留 realtime 原生语音。

## 2026-12-03 状态

近 21 天合并、与本页相关的改动（细节以代码为准）：

- #3727 接入 DeepSeek TTS，并在 `TTSProvider` 上新增 `realtime_output_override` 字段；#3731 把该字段扩展到 MiMo、豆包和自定义 provider。目前带此字段的 provider 是 `custom`、`mimo`、`deepseek`、`doubao_tts`、`qwen_token_plan`，测试见 `tests/unit/test_tts_realtime_output_override.py`。
- #4069 新增 `qwen_token_plan` provider（worker 为 `main_logic/tts_client/workers/qwen_token_plan.py`），同样走注册表登记。
- #4369 把原生 OpenAI 声音迁到 Realtime API，旧 Speech API 音色通过 `utils/tts/providers/openai.py` 的 `OPENAI_LEGACY_VOICE_ALIASES` 映射到新音色。
- #3989 调整了多个 worker 的提前建连与连接保持，不改变本页的注册/选声合同。

以上 PR 都没有实现完整的 source-first 选声 UI，下面的 proposal 不变。

## Proposal：source-first UI

未来选声器可以先选来源类别，再选 provider/voice，并为 cloned、designed、native、preset 等来源展示不同配置。但在 UI schema、迁移和所有 provider 的 capability 测试完成前，这只是产品提案。

Voice design 也必须先定义生成资产的所有权、删除/迁移、隐私和 provider 限制，不能直接塞进现有静态 voice 列表。

## 验证

```bash
uv run pytest tests/unit/test_native_voice_registry.py tests/unit/test_voice_config.py tests/unit/test_voice_lazy_migration.py tests/unit/test_tts_module_compatibility.py tests/unit/test_tts_default_core_dispatch.py -q
```

新增 provider 时还要运行该 provider 的专用声音与 worker 测试。
