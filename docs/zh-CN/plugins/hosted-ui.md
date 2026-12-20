# Hosted UI：面板和使用说明

有了 Hosted UI，你的插件可以在插件管理器里有自己的面板（按钮、表单、表格）和使用说明页。逻辑用 Python 写，面板写在一个 TSX 文件里。不用构建，也不用另外安装什么。

## 该用哪种界面 {#which-kind-of-ui}

| 你想要 | 用什么 |
|----------|-----|
| 让用户改几项设置 | [设置表单](./storage#settings-form)，不需要面板 |
| 按钮、表单、表格、状态 | TSX 面板（本页） |
| 只读的使用说明 | [Markdown 使用说明](#markdown-guides)（本页） |
| 聊天里或任务窗口里的小卡片 | [聊天卡片](./chat-cards) |
| 自己写的 HTML 页面，带自己的 JavaScript 或 npm 库 | [静态页面](./static-ui) |
| 自带 HTTP、SSE 或 WebSocket 服务器的 Web 应用 | [本地 HTTP 服务](./static-ui#local-http-service) |

## 最小的面板 {#the-smallest-panel}

这个例子里的插件 id 是 `quick_notes`。

**1. 在 `plugin.toml` 里声明面板。**

```toml
[[plugin.ui.panel]]
id = "main"
title = "随手记"
entry = "ui/panel.tsx"
```

**2. 在 `__init__.py` 里给它数据和一个动作。**

```python
from typing import Annotated

from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry, ui


@neko_plugin
class QuickNotesPlugin(NekoPluginBase):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.notes = []

    @ui.context(id="main")
    async def panel_state(self):
        return {"notes": self.notes}

    @ui.action(label="添加笔记")
    @plugin_entry(id="add_note", description="保存一条简短的笔记。")
    async def add_note(self, text: Annotated[str, "笔记"], **_):
        self.notes.append({"id": len(self.notes) + 1, "text": text})
        return Ok({"count": len(self.notes)})
```

**3. 写 `ui/panel.tsx`。** 这个文件必须默认导出一个函数组件。

```tsx
import { ActionForm, Card, DataTable, Page, Stack, Text } from "@neko/plugin-ui"
import type { PluginSurfaceProps } from "@neko/plugin-ui"

type State = { notes?: Array<{ id: number; text: string }> }

export default function Panel(props: PluginSurfaceProps<State>) {
  const { state, actions } = props
  const addNote = actions.find((action) => action.id === "add_note")

  return (
    <Page title={props.plugin.name}>
      <Card title="笔记">
        <Stack>
          <DataTable
            data={state.notes || []}
            rowKey="id"
            columns={[{ key: "text", label: "笔记" }]}
            emptyText="还没有笔记"
          />
          {addNote
            ? <ActionForm action={addNote} successMessage="已保存" />
            : <Text>开启插件后就能添加笔记。</Text>}
        </Stack>
      </Card>
    </Page>
  )
}
```

**4. 打开它。** 运行 `uv run neko-plugin check quick_notes`。然后开启插件；如果它已经开着，就点**更多 > 重载**。接着进入**插件 > 已安装**，点你的插件，再打开**面板**。如果没有**面板**，这一页上会有一条警告，说明清单哪里写错了。

各部分是这样连起来的：

- `@ui.context` 返回的值，就是面板里的 `props.state`。
- 入口加上 `@ui.action`，面板才能调用它。没加的入口，面板调不到。
- `ActionForm` 按入口的参数画出表单，运行入口，然后重新加载 `props.state`。
- 插件关着的时候，`props.state` 是 `{}`，`props.actions` 里也没有 `add_note`。一定要像上面那样处理这种情况。
- 这些笔记只存在内存里，重载后就没了。想留住它们，见[设置、数据与文件](./storage)。
- 这个入口 Agent 也能用。如果只想给面板用，就在 `@plugin_entry` 里加上 `metadata={"agent_hidden": True}`。见 [Agent 能看到哪些入口](./entries#which-entries-the-agent-can-see)。

有 TSX 面板的插件从不进入待命。见[按需启动](./runtime-model#start-on-demand)。

## 边改边看 {#while-you-edit}

| 你改了 | 接下来 |
|-------------|---------|
| 面板、面板导入的文件、Markdown 使用说明、`i18n/*.json` | 离开插件详情页，再重新打开。只有 `self.i18n.t()` 给出的文本需要重载 |
| Python 代码 | 在插件详情页点**更多 > 重载** |
| `plugin.toml` | 点**更多 > 重载**，再重新打开插件详情页。如果插件关着，改用**已安装 > 更多 > 刷新** |

[热重载](./runtime-model#hot-reload-while-developing)只管 Python 文件和 `plugin.toml`。

面板运行时出错，错误会显示在面板上方。如果是语法错误或导入错误，原本显示面板的地方会直接显示错误，带有文件名、行号和列号。`console.log()` 输出到浏览器的开发者控制台。

## 清单 {#the-manifest}

一张 `[[plugin.ui.panel]]`、`[[plugin.ui.guide]]` 或 `[[plugin.ui.docs]]` 表就是一个界面（surface）。面板在插件详情页的**面板**里打开。`guide` 和 `docs` 一起列在**详情 > 教程**里，两种都可以用 Markdown 或 TSX 写。

| 键 | 默认值 | 含义 |
|-----|---------|---------|
| `entry` | 必填 | 插件文件夹里的文件路径。文件不存在时，面板不会出现，使用说明会显示为不可用，插件详情页上会有警告 |
| `id` | 不带扩展名的文件名；`index`、`panel` 和 `main` 都算 `main` | 同一类界面里不能重复 |
| `title` | 同 `id` | 一段文本，或 `{ "$i18n" = "panel.title", default = "Quick Notes" }` |
| `mode` | 看扩展名：`.tsx` / `.jsx` 是 `hosted-tsx`，`.md` / `.mdx` 是 `markdown`，`.html` / `.htm` 是 `static` | [本地 HTTP 服务](./static-ui#local-http-service)要写 `mode = "service"`。可以写 `auto`，但什么也不会显示 |
| `context` | 同 `id` | 用哪个 `@ui.context(id=...)` 填充 `props.state` |
| `permissions` | 见下文 | 这个界面能做什么。自己写了列表，就会替换掉默认值 |
| `open_in` | 无 | 可以写，但插件详情页总是在原处显示界面 |

`[plugin.ui] enabled = false` 会隐藏你声明的所有界面。

| 权限 | 默认给谁 | 作用 |
|------------|-------------------|--------|
| `state:read` | panel、guide、docs | 填充 `props.state` |
| `config:read` | panel | 把插件的全部设置填进 `props.config.value`，包括密钥这类需要保密的内容 |
| `action:call` | panel | 填充 `props.actions`，并允许调用它们 |
| `document:parse` | 无 | 允许使用 [`api.parseDocument()`](#read-a-pdf-or-docx) |
| `file:download` | 无 | 允许在[静态页面和服务页面](./static-ui)上下载 |

`config:write`、`logs:read` 和 `runs:read` 可以写，但没有作用。不认识的名字会被忽略，并给出警告。这些权限和顶层的 [`[permissions]` 表](./permissions)不是一回事。

如果插件有需要保密的设置，别让面板拿到它：写 `permissions = ["state:read", "action:call"]`。

## Python 这一侧 {#python-side}

### `@ui.context` {#ui-context}

```python
@ui.context(id="main")
async def panel_state(self):
    return {"notes": self.notes}
```

- 不写 `id` 时，它是 `"main"`。
- 这个方法不带参数。要写在插件类上，写在 `PluginRouter` 上的找不到。
- 返回 dict、列表或 Pydantic 模型。返回模型时还会填充 `props.stateSchema`。其他类型的值会变成 `{"value": ...}`。
- 面板打开时、每次刷新时、面板每次调用动作之前，它都会运行。要让它跑得快，而且没有副作用。
- 它大约有 4 秒时间。如果太慢、抛出异常或根本不存在，`props.state` 就是 `{}`，`props.warnings` 里会有一条 `ui_context_failed`，动作照样能用。

### `@ui.action` {#ui-action}

把它写在 `@plugin_entry` 上面。这样，插件里凡是有 `action:call` 权限的面板都能调用这个入口，插件的[聊天卡片](./chat-cards)也能。

| 参数 | 默认值 | 含义 |
|-----------|---------|---------|
| `id` | 入口的 id | 面板里用的名字 |
| `label` | 入口的 `name` | 按钮文字，可以用 `tr(...)` |
| `tone` | `"default"` | `primary`、`success`、`warning`、`danger`、`info`、`default` |
| `confirm` | `False` | `True`，或你自己写的问题（文本或 `tr(...)`）。`ActionButton` 和 `ActionForm` 会先问这个问题，再运行入口。`api.call()` 不会问 |
| `refresh_context` | `True` | 成功后，`ActionButton` 和 `ActionForm` 会重新加载 `props.state`。`api.call()` 不会 |
| `group`、`order` | `None`、`0` | `props.actions` 依次按 group、order、label 排序 |
| `icon` | `None` | 原样传给面板 |

## 面板的 props {#panel-props}

| Prop | 内容 |
|------|---------|
| `state` | `@ui.context` 返回的值 |
| `actions` | 带 `@ui.action` 的入口：`id`、`entry_id`、`label`、`description`、`input_schema`、`tone`、`confirm`、`refresh_context` |
| `api` | `call()`、`refresh()`、`parseDocument()`、`display` |
| `t(key, params?)`、`locale`、`i18n` | [翻译](#translate-a-panel) |
| `config` | `{ schema, value, readonly }`。只读，设置要在 Python 里改 |
| `plugin`、`surface`、`entries` | 插件的信息、当前界面的信息和所有入口 |
| `stateSchema` | Python 返回 Pydantic 模型时，`state` 的 schema |
| `warnings` | `[{ path, code, message }]`：清单或状态的问题 |
| `useLocalState` | 和可以导入的那个 hook 是同一个 |
| `host` | N.E.K.O 的 `{ origin }` |

## 从面板调用 Python {#call-python-from-the-panel}

`ActionButton` 和 `ActionForm` 能满足需要时，就用它们。运行中的状态、错误和确认，它们都会替你显示。其他情况用 `props.api`：

```tsx
import { Button, Page, useToast } from "@neko/plugin-ui"
import type { PluginSurfaceProps } from "@neko/plugin-ui"

export default function Panel(props: PluginSurfaceProps) {
  const toast = useToast()

  async function addNote() {
    try {
      const answer = await props.api.call("add_note", { text: "买牛奶" })
      toast.success(`共 ${answer.result.count} 条笔记`)
      await props.api.refresh()
    } catch (error) {
      toast.error((error as Error).message)
    }
  }

  return (
    <Page title={props.plugin.name}>
      <Button onClick={addNote}>添加一条笔记</Button>
    </Page>
  )
}
```

- `api.call(actionId, args?, options?)` 成功后得到 `{ plugin_id, action_id, result }`。`result` 就是你的 `Ok(...)` 里的值。`ActionButton` 和 `ActionForm` 的 `onResult` 拿到的也是这个对象。
- `api.call()` 从不重新加载 `props.state`。如果这次调用改了数据，之后再调用 `await props.api.refresh()`。
- 可用的选项是 `timeoutMs`、`signal`（一个 `AbortSignal`）和 `userInitiated`。
- 直接写在点击、提交或变更处理函数里的调用，算用户发起的，`await` 之后的调用不算。如果插件关着，不算用户发起的调用会先悄悄重试约 3 秒，然后才失败。如果确实是用户发起的，就传入 `{ userInitiated: true }`。
- `api.display` 让面板切换到专注模式或全屏。见[专注模式和全屏](./static-ui#focus-and-fullscreen)。

### 时间限制 {#time-limits}

| 对象 | 上限 | 怎么改 |
|------|-------|----------------|
| `ActionButton`、`ActionForm` | 315 秒 | 不能改 |
| `api.call()` | 315 秒 | `{ timeoutMs: 600000 }` |
| 入口本身 | 300 秒 | `@plugin_entry(timeout=600)` |
| `confirm` 打开的对话框 | 2 分钟，到时间就不运行这个动作 | 不能改 |

调用超时或中止时，正在运行的 `async` 入口会被取消。在那之前，按钮一直处于忙碌状态。所以要花几分钟的工作，应该启动一个[后台任务](./runtime-model#background-work)，入口立刻返回，再把进度放进 `@ui.context` 的返回值。面板每次调用 `props.api.refresh()` 之后就能看到。在面板调用的入口里，`run_update()` 和 `export_push()` 会抛出异常：[不是每次调用都算一次运行](./sdk-reference#run-update)。

### 调用失败时 {#when-a-call-fails}

Promise 会 reject，给出一个 `Error`，它带有 `message`、`code`、`status` 和 `details`。

| `code` | `status` | 原因 |
|--------|----------|-------|
| `PLUGIN_NOT_RUNNING` | 409 | 插件关着 |
| `PLUGIN_UI_ACTION_FORBIDDEN` | 403 | id 写错了，入口没加 `@ui.action`，或者没有 `action:call` |
| `PLUGIN_UI_ACTION_FAILED` | 500 | 入口返回了 `Err(...)`、抛出了异常，或者超时 |
| `PLUGIN_UI_ACTION_NOT_FOUND` | 404 | 插件没有任何入口 |
| `PLUGIN_UI_SURFACE_NOT_FOUND` | 404 | 清单里已经没有这个界面了。重新打开页面 |
| `PLUGIN_UI_CONTEXT_QUERY_FAILED` | 500 | 插件没有回应 |
| 无 | 无 | `message` 是 `Hosted surface request timed out`；如果是你自己的 `signal` 中止的，`name` 是 `AbortError` |

遇到 `PLUGIN_UI_ACTION_FAILED` 时，`message` 的内容是：

| 入口 | `message` |
|-----------|-----------|
| 抛出 `ValueError("Disk is full")` | `Disk is full` |
| 返回 `Err(SdkError("Disk is full"))` | `Plugin 'quick_notes' entry 'add_note' execution failed: Disk is full` |
| 到了自己的时间上限 | `Failed to execute plugin UI action` |

状态码是 409 和 500 时，N.E.K.O 还会在自己的窗口顶部显示这条消息，所以用户可能同时看到你的提示和它的提示。后台调用一个关着的插件时，什么都不会显示。

## 组件 {#components}

所有东西都从 `@neko/plugin-ui` 导入。[index.d.ts](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/sdk/hosted-ui/index.d.ts) 列出了每个组件和它确切的 props。这个文件里没有的名字，就是不存在。

| 用途 | 组件 |
|---------|------------|
| 页面框架 | `Page`、`Card`、`Section`、`Heading`、`Divider` |
| 布局 | `Stack`（纵向）、`Inline`（横向）、`Grid`、`Columns`、`Split`、`Container`、`ScrollArea`、`Toolbar`、`ToolbarGroup` |
| 折叠和切换 | `Tabs`、`Accordion`、`Steps`、`Step` |
| 文字和状态 | `Text`、`TextBlock`、`StatusBadge`、`StatCard`、`Progress`、`Alert`、`Tip`、`Warning`、`Tooltip`、`InlineError`、`EmptyState` |
| 展示数据 | `DataTable`、`List`、`KeyValue`、`JsonView`、`CodeBlock`、`LogViewer`、`Markdown` |
| 按钮 | `Button`、`ButtonGroup`、`ActionButton`、`RefreshButton` |
| 表单 | `ActionForm`、`Form`、`FormSection`、`FormActions`、`Field` |
| 输入 | `Input`、`NumberInput`、`PasswordInput`、`Textarea`、`Select`、`RadioGroup`、`SegmentedControl`、`Switch`、`Checkbox`、`CheckboxGroup`、`Slider`、`JsonEditorLite` |
| 文件和媒体 | `ImageUpload`、`AudioUpload`、`VideoUpload`、`ImagePreview`、`AudioPlayer`、`VideoPlayer`、`Gallery`、`FileDownload` |
| 混合类型的结果 | `ArtifactRenderer`、`ArtifactCard`、`ArtifactList` |
| 对话框和加载 | `Modal`、`ConfirmDialog`、`AsyncBlock`、`ErrorBoundary` |

普通的 HTML 标签也能用，可以写 `className`，`style` 要写成对象。

容易踩到的地方：

- 输入组件的 `onChange` 收到的是值，不是事件。`Select` 总是给字符串。`NumberInput` 给数字，空着时给 `""`。
- `<Input type="file">` 拿不到文件。用普通的 `<input type="file">`，或者用上传组件，它的 `onChange` 收到 `{ name, mime, size, dataUrl }`。
- 给 `ActionButton` 要传 `action={...}`，不要只传 `actionId`。只有 `actionId` 时，按钮不知道这个动作的 `label`、`tone`、`confirm` 和 `refresh_context`。
- `ActionForm` 按 `input_schema` 生成字段：`enum` 是下拉框，布尔值是开关，数组是逗号分隔的列表，对象是 JSON 文本，其他都是文本框。字段名先用参数的 `title`，没有就用 `description`，再没有就用参数名。
- `ActionForm` 会把 `int` 和 `float` 的输入转成数字。列表里的每一项始终是文本。类型写成 `int | None` 或 `bool | None` 的参数也是文本，要在 Python 里自己转换。
- 给每个 `Tabs` 一个单独的 `id`。两个都没写 `id` 的会一起切换。
- `Markdown` 并不解析 Markdown，它只是给一段文本加上样式。
- `FileDownload` 用 `href` 时，在用户的浏览器里打开那个地址。用 `path` 时，打开本地的文件或文件夹，只限插件文件夹或它的数据文件夹之内，而且只在桌面应用里有效。
- 组件自带的文字跟随用户的语言，例如 `DataTable` 的空表提示、`RefreshButton` 的文字、`ActionForm` 的字段校验提示。你自己传入的 `emptyText`、`label`、`title` 或 `successMessage` 会代替对应的文字，字段校验提示不能替换。报错的 `message` 仍是英文。

## Hooks {#hooks}

| Hook | 用途 |
|------|-----|
| `useState`、`useReducer`、`useEffect`、`useMemo`、`useCallback`、`useRef` | 和 React 里一样 |
| `useLayoutEffect` | 运行时机和 `useEffect` 相同 |
| `useLocalState(key, initial)` | 按名字存的状态，比如用在会隐藏又重新显示的部分。面板关闭后就没了 |
| `useForm(initial, { validate })` | 值、错误、`field(name)`、`checkbox(name)`、`handleSubmit(onValid)` |
| `useAsync(loader, deps)` | `{ loading, error, data, reload }` |
| `useToast()`、`useConfirm()` | 短提示；`await confirm("要删除吗？")` 得到 `true` 或 `false` |
| `useDebounce`、`useDebouncedState` | 延迟一会儿才跟着变的值 |
| `useI18n` | 在你自己的组件里拿到 `{ t, locale }` |
| `useElementSize`、`useScrollIntoView`、`useScrollToBottom`、`useClipboard` | 尺寸、滚动、剪贴板 |

面板打开之后再加载其他数据：

```tsx
const tools = useAsync(() => props.api.call("list_tools"), [])

if (tools.loading) return <Text>加载中……</Text>
if (tools.error) return <InlineError title="加载失败" error={tools.error} />
return <DataTable data={tools.data.result.tools} emptyText="没有工具" />
```

面板用的是一个很像 React 的小型运行时。函数组件、Fragment、带 key 的子元素、受控输入和上面这些 hooks 都能用。类组件、Context、portal、Suspense 和 `dangerouslySetInnerHTML` 不能用。

## 读取 PDF 或 DOCX {#read-a-pdf-or-docx}

`api.parseDocument(file)` 能取出用户选中的 PDF 或 DOCX 里的文字。读之前会先问用户。给面板加上这个权限：

```toml
[[plugin.ui.panel]]
id = "main"
entry = "ui/panel.tsx"
permissions = ["state:read", "action:call", "document:parse"]
```

```tsx
import { Card, Page, Text, useState, useToast } from "@neko/plugin-ui"
import type { HostedDocumentError, PluginSurfaceProps } from "@neko/plugin-ui"

export default function Panel(props: PluginSurfaceProps) {
  const [lines, setLines] = useState<string[]>([])
  const toast = useToast()

  async function readOne(file: File) {
    try {
      const doc = await props.api.parseDocument(file, { timeoutMs: 120000 })
      setLines((previous) => [...previous, `${doc.name}：${doc.chars} 个字符`])
    } catch (error) {
      toast.error(`${file.name}：${(error as HostedDocumentError).code || "已停止"}`)
    }
  }

  // 所有文件都在这里开始，前面不能有 await，这样只会询问用户一次。
  function onPick(event: any) {
    const files: File[] = Array.from(event.target.files || [])
    files.forEach((file) => { void readOne(file) })
  }

  return (
    <Page title={props.plugin.name}>
      <Card title="文档">
        <input type="file" multiple accept=".pdf,.docx" onChange={onPick} />
        {lines.map((line, index) => <Text key={index}>{line}</Text>)}
      </Card>
    </Page>
  )
}
```

结果是 `{ name, sourceType, mime, originalSize, chars, encoding, truncated, content, meta? }`，文字在 `content` 里。

| 限制 | 值 |
|-------|-------|
| 文件大小 | 16 MiB |
| 文字 | 32,000 个字符，超出的截掉，`truncated` 为 `true` |
| PDF 页数 | 40 页，超出的截掉，`truncated` 为 `true` |
| 一个面板里等待和正在读取的文件 | 20 个 |
| 时间，包括询问用户和排队 | 30 秒，用 `timeoutMs` 修改 |

规则：

- 直接在点击、变更或拖放的处理函数里调用。在定时器里或 `await` 之后发起的调用会被拒绝。
- 有多个文件时，在同一个处理函数里每个文件调用一次。大约 100 毫秒内的调用合成一次询问。不要先用 `useConfirm()` 问一遍，那样只能放行一次调用。
- 同时读取两个文件，其他的排队。
- 遇到 `document_parse_busy`，要等用户下一次点击或拖放，不要用代码重试。

| `error.code` | 原因 |
|--------------|-------|
| `document_parse_permission_denied` | 没有 `document:parse`、不是用户发起的、用户拒绝了，或者有 `confirm` 对话框开着 |
| `document_parse_busy` | 询问已经显示在屏幕上，或者有 20 个文件在等 |
| `document_parse_timeout` | 时间到了 |
| `document_too_large`、`unsupported_document` | 超过 16 MiB；不是 PDF 或 DOCX |
| `invalid_pdf`、`invalid_ooxml`、`encrypted_pdf_unsupported`、`legacy_office_unsupported`、`macro_document_unsupported`、`no_readable_text`、`garbled_text`、`document_parse_failed` | 这个文件读不了 |
| 无 | `name` 是 `AbortError`：你自己的 `signal` 中止了它 |

## 把面板拆成多个文件 {#split-a-panel-into-files}

用相对路径导入插件里的其他文件：

```tsx
import { ItemTable } from "./ItemTable"
import type { Item } from "./types"
```

- 文件可以是 `.tsx`、`.ts`、`.jsx`、`.js`，也可以是带 `index` 文件的文件夹。它们必须在插件文件夹里。`.ts` 文件里不能写 JSX。
- 只能导入 `@neko/plugin-ui` 和你自己的文件。npm 包、CSS 文件、图片和运行时的 `import()` 都不行。
- 两个文件不能互相导入。只需要类型时，用 `import type`。
- 这几种导出写法会被拒绝：`export namespace`、`export const { a } = obj`、`export const a = 1, b = 2`。
- 顶层的名字不要叫 `require`、`exports` 或 `module`。
- 上限是 512 个文件、总共 4 MiB，`entry` 指向的那个文件不算在内。

违反任何一条，面板都会停下，并显示一条类似 `Missing hosted TSX dependency: ./ItemTable (from ui/panel.tsx:3:27)` 的消息。

## 翻译面板 {#translate-a-panel}

在 `i18n/` 里给每种语言放一个 JSON 文件，以 `en.json` 为准。

```json
{
  "panel.title": "Quick Notes",
  "panel.count": "{count} notes",
  "actions.add": "Add note"
}
```

| 在哪里 | 怎么写 |
|-------|-----|
| TSX | `props.t("panel.count", { count: 3 })`。要加备用文本：`props.t("panel.count", { defaultValue: "Notes" })` |
| 装饰器里的 `name`、`description`、`label` 和 `confirm`，`input_schema={...}` 里的描述，以及 `@ui.context` 的返回值 | `tr("actions.add", default="Add note")`，从 `plugin.sdk.plugin` 导入。写在 `Annotated[str, tr(...)]` 里不起作用 |
| `plugin.toml` 里的界面标题 | `title = { "$i18n" = "panel.title", default = "Quick Notes" }` |
| Python 自己拼的文本 | `self.i18n.t("panel.count", locale="ja", count=3)`。Python 不知道看面板的人用什么语言：不写 `locale=`，得到的就是插件的默认语言 |

查找一个键的顺序是：用户的语言（`pt-BR`）、它的基础语言（`pt`）、`zh-CN`（只限中文的各种变体）、插件的默认语言、`en`、备用文本、键名本身。

每个文件只有一层，一个键对应一段文本，嵌套的对象不会被读取。超过 512 KiB 或 JSON 有错的文件会被忽略。如果文件夹不叫 `i18n`，或者基准语言不是 `en`，就在 [`[plugin.i18n]`](./plugin-toml#plugin-i18n) 里设置 `locales_dir` 和 `default_locale`。

用户切换语言时，已经打开的 TSX 面板仍然显示旧语言，直到用户点击**应用新语言并重新载入面板**。

**每种语言一整个文件。** 面板或使用说明旁边还可以放翻译好的版本，文件名是 `<name>.<language>.<extension>`：

| 文件 | 谁会看到 |
|------|-------------|
| `docs/quickstart.md` | 简体中文用户，以及没有更合适文件的所有人 |
| `docs/quickstart.en.md` | 英文用户，以及没有自己文件的其他语言 |
| `docs/quickstart.ja.md` | 日文用户 |

和 `i18n/` 不同，这里不带语言的文件是**简体中文**版。`quickstart.zh-CN.md` 永远不会显示给简体中文用户。如果只写一个文件，所有人看到的都是它。

## Markdown 使用说明 {#markdown-guides}

```toml
[[plugin.ui.guide]]
id = "quickstart"
title = "快速上手"
entry = "docs/quickstart.md"
```

使用说明里可以用 `#`、`##` 和 `###` 标题、段落、不嵌套的 `-` 列表、`>` 引用、围栏代码块、行内代码，以及 `http` / `https` 链接。嵌套的列表会变成一层。其他写法都按纯文本显示：粗体、斜体、编号列表、表格、图片、更深的标题、相对链接、HTML。

界面标题会显示在正文上方，所以不要再用 `#` 标题写一遍。文件里的每一行都会成为单独的一段。想要更丰富的效果，就用 `.tsx` 文件写使用说明。

## 沙箱会拦住什么 {#what-the-sandbox-blocks}

TSX 面板和使用说明在一个封闭的 iframe 里运行，访问不了 N.E.K.O 的页面。

| 不能用 | 改用 |
|---------------|-------------|
| `localStorage`、`sessionStorage`（会抛出异常） | 界面状态用 `useLocalState`，数据交给 Python，存法见[设置、数据与文件](./storage) |
| `alert()`、`confirm()`、`prompt()`、弹出窗口 | `useToast()`、`useConfirm()`、动作的 `confirm` |
| 用 `fetch()` 访问 N.E.K.O | `props.api` |
| TSX 里让表单自己提交（`action`、`form.submit()`） | 在表单上写 `onSubmit`，再用 `props.api` |
| TSX 里的链接（`<a>`），以及用 `window.open()` 打开网站 | 带 `href` 的 `FileDownload`，它会在用户的浏览器里打开地址 |

表单这条只管面板自己的表单。面板里嵌入的外部网页不受这条限制，它自己的表单照样能提交。

密钥、其他保密内容和网络请求都放在 Python 里。

## 检查你的面板 {#check-your-panel}

`uv run neko-plugin check quick_notes` 检查清单，以及 `entry` 指向的文件是否存在。它不读 TSX。

TSX 检查能找出类型错误、写错的 props 和有问题的导入。它需要一份 N.E.K.O 源码，你的插件要放在里面，还需要 Node.js 22.12+ 或 24+，以及 Python 3.11+。在仓库根目录运行：

```bash
npm ci
npm run check-hosted-tsx --workspace=frontend/plugin-manager -- plugin/plugins/quick_notes
```

`npm ci` 只需要运行一次。没有源码的话，直接打开面板就行，它自己会报出语法错误和导入错误。

## 完整的例子 {#complete-examples}

- [MCP Adapter 面板](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/plugins/mcp_adapter/ui/panel.tsx)：表格、表单、JSON 导入、短提示、确认。
- [LifeKit 面板](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/plugins/lifekit/ui/panel.tsx)：设置表单、保存的地点。
