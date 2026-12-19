# 聊天卡片和视图

显示一小块带按钮的 HTML：作为一条消息放在聊天里，叫卡片；作为一个标签页放在喵能力的任务窗口里，叫视图。不用写 TSX 和 JavaScript，也不用做面板。

| | 卡片 | 视图 |
|---|------|------|
| 位置 | 聊天里，夹在消息之间 | 喵能力的任务窗口里，挨着**任务**标签页 |
| 创建 | `await self.ctx.create_card(...)` | `await self.ctx.create_view(...)` |
| 数量 | 发多少有多少 | 每个插件在每个角色那里只有一个，新的会替换旧的 |
| 适合 | 提议、结果、选择 | 进度，以及要一直看得见的内容 |

## 一张带按钮的卡片 {#a-card-with-a-button}

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry, ui


@neko_plugin
class TeaTimerPlugin(NekoPluginBase):
    @plugin_entry(id="offer_tea", description="显示一张卡片，问要不要开始泡茶计时。")
    async def offer_tea(self, **_):
        card = await self.ctx.create_card(
            html='<p>泡茶 3 分钟？</p><button data-neko-action="start">开始</button>',
            css="button { padding: 8px 16px; }",
            actions={"start": {"entry": "start_tea", "args": {"minutes": 3}}},
            summary="要开始泡茶计时吗？",
        )
        return Ok({"card_id": card.id})

    @ui.action()
    @plugin_entry(
        id="start_tea",
        description="开始泡茶计时。",
        metadata={"agent_hidden": True},
    )
    async def start_tea(self, minutes: int, _ctx: dict | None = None, **_):
        # 在这里启动你自己的计时器。
        card_id = (_ctx or {}).get("card_id")
        if card_id:
            card = self.ctx.get_card(card_id)
            await card.update(
                html=f"<p>{minutes} 分钟，现在开始。</p>",
                summary="泡茶计时已开始",
                actions={},
            )
        return Ok({"message": "计时开始了"})
```

在 `plugin.toml` 里声明权限，没有声明的话 `neko-plugin check` 会提醒你：

```toml
[permissions.require]
"plugin_sdk.main_agent.messages:push" = { reason = "在聊天里显示一张带按钮的卡片" }
```

按钮是这样工作的：

1. `data-neko-action="start"` 对应 `actions` 里的一个键。只有真正的 `<button>` 才行。
2. `entry` 是同一个插件里的入口。这个入口必须有 `@ui.action`，否则点击会失败。
3. `args` 是参数，创建卡片时就定死了。卡片读不了输入框。
4. 入口运行期间，按钮点不了，卡片下方的那行字显示「正在执行…」。
5. 入口结束后，那行字显示 `Ok({...})` 里的 `message`，没有就显示「操作完成」。

关于卡片下方的那行字，要知道这几点：

- `update()` 如果去掉了刚点的按钮，或者在入口结束之后才到，那行字就会消失。所以更新卡片时，把结果写进 `html`，就像例子里那样。
- 抛出异常时，那行字显示异常的内容。返回 `Err(...)`，文字前面会带一段技术性的前缀：`Plugin '...' entry '...' execution failed:`。能预料到的问题，用 `Ok({...})` 返回一句清楚的 `message`。
- 点击不会启动插件。插件关着或者在[待命](./runtime-model#start-on-demand)时，那行字会说插件没有运行。卡片上有按钮的插件，不要用 `activation = "on_demand"`。

## 有哪些调用 {#the-calls}

| 调用 | 参数 |
|------|------------|
| `create_card` | `html` 和 `summary` 必填。`css`、`actions` 和 `target_lanlan` 可选 |
| `create_view` | `title` 和 `html` 必填。`css`、`actions`、`summary`（默认用标题）和 `target_lanlan` 可选 |
| `card.update`、`view.update` | `html`、`css`、`summary`、`actions` 里的任意几个；视图还可以改 `title` |
| `view.close()` | 移除视图。卡片没有这个调用 |
| `get_card(id)`、`get_view(id)` | 凭 id 重新拿到卡片或视图。`target_lanlan` 可选。它不检查卡片还在不在 |

- `update()` 只改你传的部分。`actions={}` 会让按钮失效，所以 `html` 也要一起改。`css=""` 去掉你的样式。
- `summary` 是纯文字版。复制或导出聊天时用它，屏幕阅读器也用它当名称。
- `target_lanlan` 是卡片所属的角色。不写，就属于当前这次调用的角色。以后的更新都发给同一个角色。
- 定时器和线程里没有「当前这次调用」，要写上 `target_lanlan`。不写的话，只有正好一个角色开着页面时卡片才会显示，否则就丢掉。
- `await` 返回，表示卡片已经交出去了，不表示用户看到了。交不出去时会抛出 `CardSubmissionError`（从 `plugin.sdk.plugin` 导入），它的文字末尾是这些[原因](./push-message#submission-result)之一。

## 按钮入口会收到什么 {#what-the-button-entry-receives}

需要的话，给入口加上 `_ctx: dict | None = None`：

| `_ctx` 里的键 | 什么时候有 |
|---------------|--------------|
| `card_id` | 调用来自卡片或视图 |
| `view_id` | 调用来自视图 |
| `lanlan_name` | 调用来自卡片、视图或 Agent |

Agent、其他插件和你的面板也能调用同一个入口。像例子里那样用 `.get()`，没有卡片时也能正常运行。其他键见[入口会收到什么](./entries#what-your-entry-receives)。

同一个按钮可能在另一个窗口里再被点一次。如果跑两遍会出问题，就让入口经得起重复运行。

入口由按钮调用时，里面的 `run_update()` 和 `export_push()` 会报错：[不是每次调用都算一次运行](./sdk-reference#run-update)。要显示进度，改用 `update()`。

## 要花几分钟的任务 {#work-that-takes-minutes}

入口结束之前，按钮一直处于忙碌状态，最多大约 5 分钟。到了时间，还在运行的 `async` 入口会被取消，`timeout` 写得更长也一样。别让用户等这么久。做法是：启动一个后台任务，马上返回，再由任务来更新视图：

```python
import asyncio
from html import escape

from plugin.sdk.plugin import CardSubmissionError, NekoPluginBase, Ok, neko_plugin, plugin_entry, ui


@neko_plugin
class DownloaderPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self._jobs = set()

    @plugin_entry(id="offer_file", description="显示一个可以下载的文件。")
    async def offer_file(self, name: str, **_):
        await self.ctx.create_view(
            title="下载",
            html=f'<p>{escape(name)}</p><button data-neko-action="get">下载</button>',
            actions={"get": {"entry": "download_file", "args": {"name": name}}},
        )
        return Ok({"shown": True})

    @ui.action()
    @plugin_entry(
        id="download_file",
        description="下载一个文件。",
        metadata={"agent_hidden": True},
    )
    async def download_file(self, name: str, _ctx: dict | None = None, **_):
        view_id = (_ctx or {}).get("view_id")
        view = self.ctx.get_view(view_id) if view_id else None
        job = asyncio.create_task(self._download(name, view))
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        return Ok({"message": "开始下载"})

    async def _download(self, name, view):
        await self._show(view, f"<p>正在下载 {escape(name)}……</p>")
        try:
            await asyncio.sleep(40)  # 真正要做的事写在这里。
            result = "下载好了"
        except Exception as error:
            self.logger.warning("下载失败：%s", type(error).__name__)
            result = "没能下载下来"
        await self._show(view, f"<p>{escape(name)} {result}。</p>")

    async def _show(self, view, html):
        if view is None:
            return
        try:
            await view.update(html=html, actions={})
        except CardSubmissionError as error:
            self.logger.warning("视图没有更新：%s", error)
```

见[后台任务](./runtime-model#background-work)。关掉视图，任务不会停。

## HTML 和样式 {#html-and-styles}

- 脚本和 `onclick` 不会运行，表单和内嵌框架会被拦下。
- 链接在用户的浏览器里打开。
- 图片要用 `https://` 或 `data:` 地址。
- 一次调用总共最多带 [512 KiB](./push-message#the-whole-push)。更大的卡片，比如带了一张很大的 `data:` 图片，会抛出 `CardSubmissionError`。
- 外面来的文字，先过一遍 `html.escape()`。
- `html`、`css`、`summary` 和 `title` 必须是普通字符串，否则会抛出 `TypeError`。不接受 `tr(...)`，文字也不会替你翻译。
- 卡片沿用聊天的字体、文字颜色和深浅色。背景透明，内边距 12 px。如果设了 `background`，`color` 也要一起设，否则换到另一种主题，文字可能看不清。
- 卡片最高长到 640 px，再高就在里面滚动。

## 卡片和视图做不到的事 {#what-cards-and-views-do-not-do}

- 角色不知道它们的存在。卡片不会引出回复，内容也不会给她。想让她说话，用 [`push_message`](./push-message)。
- 它们不会保存。重启之后，或者卡片已经从聊天里清掉了，就没了。没有人开着聊天时，卡片会丢失。
- 卡片或视图没了，更新不会让它回来。要重新创建一个。

视图还有这些规则：

- 第一个视图会打开任务窗口。后来的只在自己的标签页上加一个圆点，用户正在看的内容不变。更新从不切换标签页。
- 用户随时可以关掉视图。对已关闭或被替换的视图，更新会被忽略。
