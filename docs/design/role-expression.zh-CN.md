# 角色表达与主对话

源码版默认沿用原主聊。显式启用 `NEKO_ROLE_RUNTIME=1`，且角色运行时已建立时，主聊才会使用该角色安装的表达来源。关闭开关并重启即可回到原路径。此功能不改变前端协议，不启用其他模型。

## 安装

由 `main_logic.role_runtime.composition.install(owner)` 先调用 `expression.install(owner)`，再装配各领域。每个角色安装一次，释放时由运行时调用 `revoke()`。同名来源可以在不同角色中独立使用。

```python
from main_logic.role_runtime import expression


def install(owner):
    def prepare(turn):
        if turn.source != "text":
            return None
        feature = turn.owner.component("example")
        if feature is None:
            return None
        return lambda: feature.ready_fact(turn) if turn.current() else None

    return expression.register(owner, "example", prepare, priority=50)
```

`prepare(turn)` 接收本轮角色、用户可见输入、输入类型和修订号，所有已安装来源各调用一次。只做本地判断或安排后台任务。返回值为无参数的同步读取函数，没有候选时返回 `None`。读取只提供已经核实的事实或结论，保留限定词与不确定性，措辞交给主聊。读取不能消耗候选或产生副作用。来源自行检查作品、场景与期限，表达层复查角色、输入修订号与本轮开始时的聊天会话。调用注册时返回的函数即可单独移除来源。

背景状态来源使用 `background=True` 注册，返回扁平 JSON 对象。答复请求优先使用具体话题，缺少话题事实时才用 `role_observation` 标识角色状态。背景中的 `length` 可取 `brief`、`natural`、`expanded` 或 `default`。非默认值在剩余空间允许时作为一条 `reply_length` 偏好交给主聊，用户当次明示的要求优先。空对象和失效读取不占位。

## 交付

- 普通文字在原有并行召回开始后通知各来源。离线客户端在每次构造模型请求时依优先级从高到低选一条就绪结论。同优先级按注册顺序。尚未就绪的反馈让位给可用事实，若在同轮后续请求前就绪，可在请求构造时读取。不会为迟到的反馈再发起一次请求。下一次用户输入、角色退出、更换聊天会话或移除来源会使旧读取失效。
- 本轮新增结论和长度偏好合计上限为 1536 个 UTF-8 字节。与连接换行、本轮驻留和临时参考合计超过 6144 字节时，先舍弃偏好，再舍弃放不下的结论，保留原始参考。没有合适结论时原召回照常生效。不会裁切原文、添加历史消息或改变召回记录。
- 已接受的非空语音转写先让上轮结论失效，再将通知安排到下一次事件循环。原生语音不等判断或检索、不读取这次返回的候选，也不为此追加用户消息或修改实时会话。迟到内容由业务来源另行决定是否保留。文字回显、空白和拒收的转写不会触发该入口。若通知执行前会话已更换，保留原有转写记录，丢弃排队中的旧通知。

## 离线回归

```bash
uv run --offline --no-sync --no-env-file python -m pytest -q tests/unit/test_role_expression.py
```

覆盖真实文字调度、原语音转写入口、双角色释放、工具轮次间失效和 OpenAI、Gemini 请求视图。提供方响应使用本机替身，未测真实语音延迟或线上费用。
