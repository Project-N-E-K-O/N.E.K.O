# 角色会话内核

这一层提供角色内的临时分支与可恢复进度。它只依赖 Python 标准库，导入时不创建角色、不启动服务，也不自动读取或写入档案。主聊是否启用内核由后续宿主决定。

## 从一个游戏分支读取一份结果

```python
from main_logic.role_runtime.sessions import SessionKernel

kernel = SessionKernel("sample-role")
root = kernel.create(
    "expression", priority=100, max_bytes=8192,
    permissions=frozenset({"fork", "publish", "share", "read"}),
)
game = kernel.fork(root, "game", ttl=30, permissions=frozenset({"publish", "share"}))
try:
    version = kernel.publish(game, {"round": 1, "score": [3, 4]}, ttl=3)
    assert kernel.read(root, game, revision=version) == {"round": 1, "score": [3, 4]}
finally:
    kernel.destroy(game)
```

- 每个宿主管理自己的 `SessionKernel`。主聊只取得主动发布的结构化结果，每次读到独立副本。结果更新后旧版本读回为空。写入可传 `expected_revision`，防止迟到结果覆盖新版本。
- 示例中的结果最多保留 3 秒，游戏分支最多活动 30 秒。读取会检查期限。需要主动清理时，宿主可调用 `expire()`。结束、取消或过期可以保留状态记录，`destroy()` 删除整个分支并释放登记名额。
- `Partition.work(host)` 为短任务限定种类、并发、时长和字节数，退出上下文时销毁分支。宿主提供 `kernel`、`root` 和 `current()`。包入口不导入应用层。

## 进度与恢复

仅对长期工作调用 `record_progress()`。显式 `await kernel.save(path)` 保存带代次的 SQLite 检查点，旧代次写入会失败。用 `await SessionKernel.load(path, role_id=...)` 按角色恢复。可延续的活动先暂停，临时活动标为已过期，已发布的短期结果不会恢复。宿主明确继续工作后再取回进度。

请给会话内核单独的 SQLite 文件。多个角色可以共用这个文件。除 `role_sessions` 和 SQLite 内建对象外，如果文件里还有其他表、自定义索引、视图或触发器，内核仍可读回兼容记录，但会在写入前抛出 `CheckpointError`。它不会移除这些对象或自动迁移数据。

完整检查点保留状态记录，和只恢复成果引用的上层策略分开。不要在实时对话发送前等待保存。

## 本地验证

在仓库根目录运行 `uv run python -m pytest -q tests/unit/test_role_sessions.py`。用例只使用合成数据、受控时钟和临时文件，覆盖分支读回、版本替换、超限写入、过期、角色隔离、任务名额释放及恢复。
