---
name: gemini-openai-api
description: "Gemini 模型通过 OpenAI 兼容 API 接入指南。包含：(1) 辅助 API 配置（summary/emotion/vision），(2) extra_body 格式用于控制 thinking，(3) 响应格式处理（markdown 代码块）。当需要将 Gemini 作为辅助模型接入、配置 thinking 参数、或处理 Gemini API 返回格式时使用。"
---

# Gemini OpenAI 兼容 API 接入

Gemini 提供 OpenAI 兼容端点，可作为辅助 API 使用。

> [!IMPORTANT]
> **全仓库都不设 `temperature`（豁免除外）**。项目级约定：模型调用不下发
> `temperature` 字段（包括 `generation_config` / `extra_body` 里的），由模型用
> 自己的默认值；`create_chat_llm` / `ChatOpenAI` 也没有这个参数。守门见
> `scripts/check_no_temperature.py`（CI 必拦）。例外：Gemini Live 的
> `generation_config` 和 Gemini 语音识别本身接收 temperature，已在守卫的
> `EXEMPTIONS` 里写明理由。`extra_body`（控制 thinking）/
> `max_completion_tokens` / `timeout` / `max_retries` 这类参数继续按需配置。

## Base URL

```
https://generativelanguage.googleapis.com/v1beta/openai/
```

## 模型配置

| 用途                          | 推荐模型                   |
|-------------------------------|---------------------------|
| Agent                       | `gemini-3.8-flash`        |
| Emotion Analysis              | `gemini-3.5-flash-lite`   |

## 控制 Thinking

Gemini 2.5+ 模型需要通过 `extra_body` 控制 thinking 行为。

### 禁用 Thinking（用于 gemini-2.5-flash / gemini-2.5-flash-lite，旧模型）

```python
extra_body = {
    "extra_body": {
        "google": {
            "thinking_config": {
                "thinking_budget": 0
            }
        }
    }
}
```

### 最低 Thinking（用于 Gemini Flash-Lite 3.x，如 gemini-3.5-flash-lite / gemini-3.1-flash-lite）

Gemini 3.x 不能关闭 thinking，Flash-Lite 的最低档是 `minimal`（`EXTRA_BODY_GEMINI_3_MINIMAL`）。

```python
extra_body = {
    "extra_body": {
        "google": {
            "thinking_config": {
                "thinking_level": "minimal",
                "include_thoughts": False
            }
        }
    }
}
```

### 低级别 Thinking（用于 Gemini 3 系列，如 gemini-3.8-flash；3.8 不支持 minimal，最低就是 low）

```python
extra_body = {
    "extra_body": {
        "google": {
            "thinking_config": {
                "thinking_level": "low",
                "include_thoughts": False
            }
        }
    }
}
```

> [!IMPORTANT]
> extra_body 需要双层嵌套：外层 `"extra_body"` 是传给 OpenAI client 的参数名，内层 `{"google": {...}}` 是 Gemini 的实际配置。

## 响应格式处理

Gemini 可能返回 markdown 代码块包装的 JSON：

```
```json
{"emotion": "happy", "confidence": 0.8}
```
```

处理方法：

```python
if result_text.startswith("```"):
    lines = result_text.split("\n")
    if lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    result_text = "\n".join(lines).strip()
```

## 配置文件位置

- `config/api_providers.json` - `assist_api_providers` 里的 gemini 档默认值
- `config/api_profiles.py` - 同一份默认值的内置兜底（`DEFAULT_ASSIST_API_PROFILES`），须与 json 保持一致
- `config/providers.py` - `EXTRA_BODY_GEMINI*` 和 `MODELS_EXTRA_BODY_MAP`（按模型登记 thinking 参数）

### api_providers.json 示例

```json
"gemini": {
  "key": "gemini",
  "name": "Gemini（Google）",
  "description": "智能和性价比极高的辅助模型，国内版不支持",
  "openrouter_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
  "conversation_model": "gemini-3.1-flash-lite",
  "memory_model": "gemini-3.1-flash-lite",
  "recognition_model": "gemini-3.5-flash-lite",
  "vision_model": "gemini-3.1-flash-lite",
  "agent_model": "gemini-3.8-flash"
}
```

## 常见问题

### "Unknown name 'google': Cannot find field"

原因：extra_body 格式错误，缺少外层 `"extra_body"` 包装。

解决：使用双层嵌套格式 `{"extra_body": {"google": {...}}}`。

### JSON 解析失败

原因：
1. 响应被截断（token 限制太小）
2. 响应包含 markdown 代码块

解决：
1. 增加 `max_completion_tokens`
2. 添加 markdown 代码块处理逻辑
