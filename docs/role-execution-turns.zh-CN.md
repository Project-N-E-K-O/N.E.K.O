# 角色会话中的进度查询和信使候选

`NEKO_ROLE_RUNTIME` 默认关闭。设置为 `1` 后，具备角色运行时的会话会在以下两个入口使用单独分区。无可用角色宿主时，保留原调用方式。

- 主对话的内置 `query_tasks` 通过 `task_query` 查进度。同一角色最多同时处理两条。分区只读回不超过 1024 个字符的文字，长文本改为读回长度，其他结果只读回成功与否。有效结果仍按原工具格式完整交给调用方。若用户改口、当前对话被替换或回执失效，则返回 `task_query_unavailable` 和 `retry: false`。
- 主动聊天的信使候选通过 `messenger` 读回候选正文或回退标记。原生成器负责准备候选，原调用方决定如何处理结果。候选过时就放弃，用户接话时不补发。这个分区不发送消息。

两个分区各自结束后释放，均不保存请求参数。插件工具仍按[插件调用规则](role-plugin-turn.zh-CN.md)处理。本次范围仅包含上述查询和候选，不包含新委托的创建或研究执行。

用 `uv run pytest tests/unit/test_execution_turn_partitions.py tests/unit/test_plugin_turn_partition.py` 运行本地合成测试。它们覆盖分区共存、改口、候选失效、回退和原入口兼容，不依赖真实服务。
