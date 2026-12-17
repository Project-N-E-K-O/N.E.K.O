# proactive_chat reason_code

> **文档性质：current implementation record。** `/api/proactive_chat` 的最终响应包含稳定的机器可读 `reason_code` 和粗粒度 `stage`。具体枚举以当前源码常量为准，本页不复制容易过时的完整列表。

## 用途

`action` 说明结果是 `chat`、`pass` 或错误；`reason_code` 说明为什么；`stage` 说明原因发生在流程哪一段。它们用于测试、诊断和聚合观测，不是用户文案，也不能反向改变主动对话策略。

当前实现位于：

- `main_logic/proactive_chat/contracts.py`：reason/stage 常量、`_PROACTIVE_REASON_STAGE` 映射和响应 helper 的定义处；
- `main_routers/system_router/proactive_parsing.py`：兼容门面，重新导出上述常量和响应 helper；
- `main_routers/system_router/proactive_chat_flow.py`：各退出点写入原因；
- `tests/unit/test_reflection_synthesis_loop.py`：响应完整性与 stage 映射回归。

## 响应形状

```json
{
  "success": true,
  "action": "pass",
  "reason_code": "PASS_SOURCE_EMPTY",
  "stage": "source_selection"
}
```

错误响应可以没有 `action`，但仍应有 reason/stage。兼容旧分支的 `_ensure_proactive_reason_code` 会补默认原因；新退出点必须直接提供最具体的 reason，不能依赖 fallback。

## 维护规则

- reason 值使用稳定的大写下划线形式（如 `PASS_SOURCE_EMPTY`），stage 值使用小写 snake_case（如 `source_selection`）；reason 不包含角色名、模型回复或隐私数据；
- 一个 reason 只表达一个主要终止原因；竞态结束时选择最终生效的原因；
- 新 reason 同步 stage 映射和测试；
- 前端展示应把 code 映射为本地化文案，不直接显示内部字符串；
- 不根据旧文档穷举做业务判断，应容忍未知 code 并显示安全 fallback。

## 2026-12-03 状态补充

- #3925 新增 `PASS_SYSTEM_INACTIVE`，映射到 `entry_guard`：本机桌面会话熄屏、锁屏、睡眠或刚从这些状态恢复时，`proactive_chat_flow.py` 直接返回 pass，响应额外带 `system_inactive_reason`（取值见 `main_logic/activity/system_presence.py` 的 `display_off` / `session_locked` / `suspended` / `recently_returned`）。
- 该检查只对本机回环请求生效；远程部署或非回环请求不做这项后端判断，只靠前端自己的唤醒判定。语音请求带 `voice_session_active: true` 时，只按锁屏和睡眠拦截，熄屏和恢复后的静默窗口都不拦。
- 回归测试：`tests/unit/test_system_presence.py`。

## 验证

```bash
uv run pytest tests/unit/test_reflection_synthesis_loop.py -q
```
