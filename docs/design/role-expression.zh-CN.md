# 角色表达与主对话

源码版默认沿用原主聊。显式启用 `NEKO_ROLE_RUNTIME=1`，且角色运行时已建立时，主聊才会使用该角色安装的表达来源。关闭开关并重启即可回到原路径。此功能不改变前端协议，不启用其他模型。

## 安装

由 `main_logic.role_runtime.composition.install(owner)` 先调用 `expression.install(owner)`，再装配各领域。每个角色安装一次，释放时由运行时调用 `revoke()`。同名来源可以在不同角色中独立使用。

```python
from main_logic.role_runtime import expression


def install(owner):
    def prepare(turn):
        if not turn.can_read_advice:
            return None
        feature = turn.owner.component("example")
        if feature is None:
            return None
        return lambda: feature.ready_fact(turn) if turn.current() else None

    return expression.register(owner, "example", prepare, priority=50)
```

`prepare(turn)` 接收本轮角色、用户可见输入、输入类型和修订号，所有已安装来源各调用一次。只做本地判断或安排后台任务。返回值为无参数的同步读取函数，没有候选时返回 `None`。读取只提供已经核实的事实或结论，保留限定词与不确定性，措辞交给主聊。读取不能消耗候选或产生副作用。来源自行检查作品、场景与期限，表达层复查角色、输入修订号与本轮开始时的聊天会话。调用注册时返回的函数即可单独移除来源。

背景状态来源使用 `background=True` 注册，返回扁平 JSON 对象。答复请求优先使用具体话题，缺少话题事实时才用 `role_observation` 标识角色状态。背景中的 `length` 可取 `brief`、`natural`、`expanded` 或 `default`。非默认值在剩余空间允许时作为一条 `reply_length` 偏好交给主聊，用户当次明示的要求优先。空对象和失效读取不占位。

## 时效与角色

角色运行时按角色身份、输入修订号、重载代次和底层聊天会话复查本轮是否有效。普通输入绑定起始会话。工作模式与作品版本继续由对应业务判断。

普通主动开场可能先于会话建立，允许在首次看到会话时绑定一次。绑定后发现会话更换，就放弃这次开场，不计为已送达。即使是起聊流程自动替换了已有会话，或文字会话续期时换了会话对象，也可能少开口一次。原会话对象恢复后，已失效的候选仍不复用。

原有记录和明确承诺的处理方式不变。跨轮委托的结果由原任务保存，后续交付重新检查角色和意图，不能借用上一轮的读取函数。

## 交付

- 普通文字在原有并行召回开始后通知各来源。离线客户端在每次构造模型请求时依优先级从高到低选一条就绪结论。同优先级按注册顺序。尚未就绪的反馈让位给可用事实，若在同轮后续请求前就绪，可在请求构造时读取。不会为迟到的反馈再发起一次请求。下一次用户输入、角色退出、更换聊天会话或移除来源会使旧读取失效。
- 已有召回带完整的本轮参考标记时，在原说明（`NOTE`）后插入同语言的角色参考标题（`ROLE_HEADER`）和正文。原召回没有外框或本轮没有召回时，依次用同一语言的 `BEGIN`、`NOTE`、`ROLE_HEADER`、正文、`END`、`CLOSING` 单独包住角色参考，再原样附上已有的无标记召回。没有就绪建议时返回原召回。
- 每次构造请求时重新计算 UTF-8 字节数。新增内容最多 1536 字节，与本轮驻留和临时参考合计最多 6144 字节。两项上限都计入所有新增标记和换行。空间不足时先舍弃长度偏好，再舍弃放不下的结论。原文不裁切，不添加历史消息，也不改变召回记录。
- 已接受的非空语音转写先让上轮结论失效，再将通知安排到下一次事件循环。原生语音不等判断或检索、不读取这次返回的候选，也不为此追加用户消息或修改实时会话。迟到内容由业务来源另行决定是否保留。文字回显、空白和拒收的转写不会触发该入口。若通知执行前会话已更换，保留原有转写记录，丢弃排队中的旧通知。

- 独立转写若仍指向同一角色和同一支持本轮上下文的文字会话，可以在原有请求中读取本轮已就绪的建议。接收转写时只登记读取函数，后台准备一次。读取时仍未就绪就保留原召回，不等待、不追发。会话不支持上下文时按观察处理。
- `turn.can_read_advice` 表示这轮有读取入口。纯观察的原生语音为假。来源可在观察时更新本地状态，不应只为无人读取的答复启动推理。可读也不代表内容一定送达。仅限文字的操作仍须分别检查输入类型与用户意图。

## 离线回归

```bash
uv run --offline --no-sync --no-env-file python -m pytest -q tests/unit/test_role_expression.py tests/unit/test_proactive_attention.py tests/unit/asr_runtime/test_turn_lifecycle.py::test_final_transcript_projects_ready_role_advice_into_existing_turn tests/unit/test_proactive_stale_build.py::test_rewrite_rechecks_work_before_scoring_and_recording
```

覆盖真实文字调度、原生语音观察、独立转写的有无上下文能力对照、双角色释放、工具轮次间失效和 OpenAI、Gemini 请求视图。提供方响应使用本机替身，未测真实语音延迟或线上费用。
