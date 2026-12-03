# 前后端多语言归属边界（不要把前端 UI 文案塞进后端）

适用范围：新增或修改任何用户可见文案、HTTP/WebSocket 返回字段、表单选项、提示卡片/Toast、或 `config/prompts/prompts_*.py`。

## 一、核心原则：按「消费者是谁」划界

决定一段多语言文本放前端还是放后端，只看**最终谁在消费它**：

| 消费者 | 归属位置 | 典型内容 |
|---|---|---|
| **前端界面（用户直接看/点）** | 前端 locale 包：<br>- 主前端 / React 聊天：`static/locales/*.json`<br>- 插件管理器：`frontend/plugin-manager/src/i18n/locales/*.ts` 与按模块拆分的 `frontend/plugin-manager/src/i18n/<module>/*.ts`（如 `power/`、`authoring/`） | 按钮标签、表单字段名/分组名/说明、下拉选项展示名、弹窗/卡片标题与正文、Toast / HUD / Alert 通知、API 面向用户的错误与校验文案 |
| **后端运行时（仅限 4 类例外）** | `config/prompts/prompts_*.py` | 1. 发给 LLM 的 prompt / system instruction / tool description / tool result 简报；<br>2. 角色口吻台词 / 语音预演台词（如 `VOICE_PREVIEW_TEXTS`、串门角色兜底台词）；<br>3. 后端持久化文本（写入记忆 / 归档账本供后续检索或回放）；<br>4. 无前端 SPA 承载的独立回调页（如独立 OAuth HTML 响应页） |

⚠️ **判断陷阱**：不要因为「后端发出了这条事件 / 返回了这个错误」就把翻译写进后端。只要前端 SPA 负责渲染它，翻译就必须属于前端 locale；否则用户切语言时不会实时刷新，还会把前端文案散落到后端。

⚠️ **反过来也注意区分**：同样是描述 UI 位置，`prompts_self_settings.py` 里的 `UI_LOCATION_LABELS` 是拼进 tool result 告诉 LLM「用户应该去哪个菜单自己改」的引导语（消费者是 LLM），而不是下发给前端直接渲染的按钮文字。判断标准永远是「最终进界面 DOM 还是进 LLM 上下文」。

## 二、标准前后端契约写法

后端永远只负责**稳定标识 + 结构化参数**，前端负责**查 locale + 插值渲染**：

1. **Toast / HUD / 卡片通知**：
   - ✅ 后端返回结构化对象，如 `{"ui_notice": {"key": "selfSettings.cardExpired", "params": {"setting": setting_id}, "fallback": "The settings card expired."}}`（可选单语英文 `fallback`，用于旧客户端兜底或日志）。
   - ❌ 后端查 `config/prompts/` 拼出本地化中文/日文句子后通过 `message` / `notice` 直接塞给前端显示。
2. **API 报错与表单校验**：
   - ✅ 后端 `HTTPException` 或错误 JSON 返回稳定 `error_code` / `reason` + `params`（或单语英文技术消息），前端按 `error_code` 映射 locale key。
   - ❌ 在路由里读 `Accept-Language` 或全局语言，调用 `_loc(ERROR_DICT, lang)` 塞进 `HTTPException(detail=...)`。
3. **表单/卡片选项与按钮**：
   - ✅ 后端下发稳定英文 `value`（如 `"always"` / `"session"` / `"deny"`），前端用 `t('...options.' + value)` 渲染按钮与下拉文案，提交时也回传稳定 `value`。
   - ❌ 把本地化文案既当展示标签又当提交值，或在后端按语言拼装按钮标题数组。

## 三、历史反例（不要再踩）

- **把设置确认卡片的按钮文案、标题、状态提示塞进 `config/prompts/prompts_self_settings.py`**（PR `#4390` → `#4395` 清理）：卡片由前端渲染，应改由前端 `static/locales/*.json` 持有，后端仅传结构化 `key` / `value` / `params`。
- **把接口报错或前端引导提示塞进 `prompts_card_assist.py` / `prompts_visit.py` / `prompts_nekopower_*.py`**（PR `#4305`、`#4395` 清理）：路由报错和前端 HUD 提示应返回稳定 `error_code` / `ui_notice` key，不在 `config/prompts/` 维护 UI 报错表。
- **在路由或业务模块写多语言 UI 字典，被 CI 拦下后顺手搬进 `config/prompts/`**：`I18N_NOT_IN_CONFIG` 只是说「业务代码里不能放多语言字典」，不代表它该进 `config/prompts/`——先判消费者，前端 UI 文案搬前端 locale，不要搬进 `config/prompts/`。

## 四、CI 门禁与逃生舱

`scripts/check_prompt_hygiene.py`（由 `.github/workflows/analyze.yml` 运行）同时守三条规则：

- `I18N_NOT_IN_CONFIG`：禁止在非 `config/` 的后端代码里写平铺或嵌套多语言字典（历史 8 个文件的既有嵌套表登记在 `LEGACY_NESTED_I18N_EXEMPTIONS`，只减不增）。报错文案会提示先区分前端 UI 还是后端 prompt。
- `PROMPT_UI_COPY`：
  1. 拦截 `config/prompts/` 中明确的前端 UI 控件/展示层命名（如 `*_TOAST*`、`*_BUTTON_LABEL*`、`*_UI_TEXT*`、`*_UI_ERROR*`、`*_FRONTEND*`、`*_MODAL_TITLE*` 等）和完整 HTML/DOM 界面片段（如 `<!DOCTYPE html>`、`data-i18n`、成对 `<div>`/`<button>`/`<span>`）；
  2. 拦截后端路由/服务代码把 `config.prompts` 导入的符号直接传给 `HTTPException(detail=...)` 或前端 UI 载荷键（`ui_notice`、`toast`、`button_label`、`modal_title` 等）。
  - 确实属于「无前端 SPA 承载的独立回调 HTML 页」等极少数合法例外，在对应行加 `# noqa: PROMPT_UI_COPY` 并写明理由。
