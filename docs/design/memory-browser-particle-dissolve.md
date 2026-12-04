# 记忆浏览器粒子消散

> **文档性质：historical（已被取代）。** 粒子消散（PR #2032）已在 PR #2465 重构记忆浏览器时移除；现行实现是下文「2026-12-03 状态」里的行淡出加位移补位。下面「当时的入口（历史）」「当时的行为合同（历史，已不适用）」两节保留为当时的设计记录，与现行代码不符，不要按它实现或审查。本功能只是 `/memory_browser` 删除/清空 `recent.json` 对话项时的前端反馈；它不是记忆系统的数据模型，也不能代表 facts、reflections、persona 或索引已被同样删除。

## 2026-12-03 状态

以 `static/js/memory_browser.js`、`static/css/memory_browser.css` 和 `tests/frontend/test_memory_browser.py` 为准：

- **入口位置**：PR #3918 之后，记忆浏览页默认首屏是「我们的印记」（`data-memory-tab="imprint"`），对话记录在「近期」视图（`data-memory-tab="recent"`，可用 `?tab=recent` 直达），删除和清空按钮仍在 `#memory-chat-edit` 里。PR #3956（星图后台命名、快照等）不涉及这里的删除动画。
- **没有粒子**：页面不再创建 `memory-particle-canvas`，测试断言删除和清空过程中都看不到它。
- **删除与清空只改本地草稿**：单条删除（`deleteChat`）和清空（`#clear-memory-btn`）直接改前端的 `chatData` 并标记「未保存」，不发后端请求；真正写回要等用户点保存，由 `saveCurrentMemory` 调 `POST /api/memory/recent_file/save`。因此旧合同里「后端确认成功后才消散」「失败恢复条目」在现行流程里不存在。
- **清空只清对话轮次**：用户和 AI 的条目被清掉，`system` 备忘录（先前对话的备忘录）和小剧场条目保留。
- **动画**：`exitChatItems` 用 Web Animations 让目标行淡出（单条 160ms 向右淡出；清空时多行向上淡出，按 40ms 错开、总错开上限 400ms），之后用 FLIP 方式让下面的行以 240ms 补位。动画期间删除按钮禁用、离场行带 `is-exit-ready`（`pointer-events: none`），并有兜底定时器防止动画事件丢失卡住。
- **减少动态效果**：`prefers-reduced-motion: reduce` 下跳过动画，同步完成删除和重渲染。
- **离开页面**：关闭页面或 `pagehide` 时 `teardownMemoryRowExit` 取消进行中的动画并按已更新的 `chatData` 重渲染，避免从往返缓存恢复后留下不可见或点不动的行。

## 当时的入口（历史）

- `static/js/memory_browser.js`：删除请求、CSRF、DOM 状态与动画；
- 记忆浏览器模板和样式：页面结构与粒子视觉；
- `tests/frontend/test_memory_browser.py`：删除、失败恢复和静态合同。

## 当时的行为合同（历史，已不适用）

1. 用户确认删除后，目标条目进入 pending 状态并禁止重复操作。
2. 客户端携带当前 CSRF token 调用后端变更端点。
3. 只有后端确认成功后才完成消散并从列表移除。
4. 请求失败、CSRF 刷新失败或超时时，恢复条目和按钮状态并显示错误。
5. 清空操作使用同一成功/失败语义，不能先永久移除 DOM 再赌请求成功。

粒子层应使用 `pointer-events: none`，动画结束后清理节点、timer 和 listener。`prefers-reduced-motion` 下应缩短或跳过粒子动画，但仍显示确定的成功/失败状态。

## 数据边界

本页只描述 recent conversation 的 UI 删除反馈。实际记忆数据、事件日志和证据链见记忆架构与 memory RFC。不要从“卡片消散”推断向量索引、长期事实或远端副本已经删除。

## 验证

```bash
uv run pytest tests/frontend/test_memory_browser.py -q
```
