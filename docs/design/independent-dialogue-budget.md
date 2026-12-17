# 独立对话的上下文预算

独立对话使用本体的对话模型配置与 Memory Server，不创建另一套记忆库，
也不实例化桌面会话。每轮请求（包括记忆召回后的第二轮）独立核算完整输入，
计入工具 schema、调用 ID、参数与 reasoning 等协议元数据。

## 自定义模型窗口

在当前配置目录的 `core_config.json` 中，显式自定义对话模型可以配置
`conversationModelContextWindow`（正整数，单位 token），例如：

```json
{
  "enableCustomApi": true,
  "conversationModelProvider": "custom",
  "conversationModelId": "local-model",
  "conversationModelUrl": "http://localhost:1234/v1",
  "conversationModelContextWindow": 32768
}
```

这是配置文件字段，本批未新增 UI 控件。请填写服务端实际支持的窗口；不按模型名称猜测。
解析路径是 `get_core_config` → `aget_model_api_config("conversation")` →
`configured_character_model` → 独立对话预算。仅启用且实际使用显式 custom
对话模型时生效；关闭自定义配置、切换至其他 provider、其他模型槽位均不沿用该值。
未配置时使用 8192 作为未知窗口的保底值，而非所有模型的硬上限。
非正整数（包括布尔值、字符串和 null）会拒绝独立对话请求，不静默回退。

输出上限为 `min(2048, max(1, window // 4))`，输入余量为
`min(256, max(1, window // 16))`。同一个输出上限传给模型客户端，
所以 2048 窗口使用 512 输出 token 和 128 余量，而非预留整个窗口。

## 裁剪优先级

- 当前用户输入、完整外部输入安全边界和工具调用协议元数据不截断；实在放不下则拒绝请求。
- 先保留最近最多 6 条历史消息的连续完整轮次，预留量不超过可用输入的一半。
- 先淘汰更旧的历史，再裁保存记忆（保留标签及末尾）、召回结果和人设正文。
- 只有可选内容裁尽仍超预算时，才淘汰预留的近期完整轮次；不留下被删除问题的孤立回答。

因此普通长度的近期历史不会仅因人设或长期记忆较长就被全部清空；
单轮历史本身过大或必需内容占满窗口时，不保证保留历史。
