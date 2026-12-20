# Hosted UI：パネルとガイド

Hosted UI を使うと、プラグイン管理画面の中に、プラグイン専用のパネル（ボタン、フォーム、表）とガイドのページを置けます。処理は Python で書き、パネルは TSX ファイル一つで書きます。ビルドもインストールも要りません。

## どの UI を使うか {#which-kind-of-ui}

| やりたいこと | 使うもの |
|----------|-----|
| いくつかの設定をユーザーが変えられるようにする | [設定フォーム](./storage#settings-form)。パネルは要りません |
| ボタン、フォーム、表、状態の表示 | TSX パネル（このページ） |
| 読むだけのガイド | [Markdown ガイド](#markdown-guides)（このページ） |
| チャットやタスク画面に出す小さなカード | [チャットカード](./chat-cards) |
| 自分の JavaScript や npm ライブラリを使った HTML ページ | [静的ページ](./static-ui) |
| 自前の HTTP、SSE、WebSocket サーバーを持つ Web アプリ | [ローカル HTTP サービス](./static-ui#local-http-service) |

## いちばん小さなパネル {#the-smallest-panel}

この例のプラグイン ID は `quick_notes` です。

**1. `plugin.toml` でパネルを宣言します。**

```toml
[[plugin.ui.panel]]
id = "main"
title = "クイックメモ"
entry = "ui/panel.tsx"
```

**2. `__init__.py` で、パネルに渡すデータとアクションを用意します。**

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

    @ui.action(label="メモを追加")
    @plugin_entry(id="add_note", description="短いメモを一つ保存します。")
    async def add_note(self, text: Annotated[str, "メモ"], **_):
        self.notes.append({"id": len(self.notes) + 1, "text": text})
        return Ok({"count": len(self.notes)})
```

**3. `ui/panel.tsx` を書きます。** このファイルは、関数コンポーネントをデフォルトエクスポートする必要があります。

```tsx
import { ActionForm, Card, DataTable, Page, Stack, Text } from "@neko/plugin-ui"
import type { PluginSurfaceProps } from "@neko/plugin-ui"

type State = { notes?: Array<{ id: number; text: string }> }

export default function Panel(props: PluginSurfaceProps<State>) {
  const { state, actions } = props
  const addNote = actions.find((action) => action.id === "add_note")

  return (
    <Page title={props.plugin.name}>
      <Card title="メモ一覧">
        <Stack>
          <DataTable
            data={state.notes || []}
            rowKey="id"
            columns={[{ key: "text", label: "メモ" }]}
            emptyText="メモはまだありません"
          />
          {addNote
            ? <ActionForm action={addNote} successMessage="保存しました" />
            : <Text>メモを追加するには、プラグインをオンにしてください。</Text>}
        </Stack>
      </Card>
    </Page>
  )
}
```

**4. パネルを開きます。** `uv run neko-plugin check quick_notes` を実行し、プラグインをオンにします。すでにオンなら**その他 > リロード**を選びます。次に**プラグイン > インストール済み**から自分のプラグインを開き、**パネル**を選びます。**パネル**が出ないときは、そのページの警告に、マニフェストのどこが間違っているかが書いてあります。

それぞれの部分は、次のようにつながっています。

- `@ui.context` が返した値は、パネルの `props.state` になります。
- `@ui.action` を付けたエントリーは、パネルから呼べます。付いていないエントリーは呼べません。
- `ActionForm` はエントリーのパラメーターからフォームを作り、エントリーを実行して、`props.state` を読み直します。
- プラグインがオフの間、`props.state` は `{}` で、`props.actions` に `add_note` はありません。上の例のように、この場合の表示も必ず用意してください。
- メモはメモリの中にあるだけなので、リロードすると消えます。残す方法は[設定・データ・ファイル](./storage)にあります。
- このエントリーは Agent も使えます。パネル専用にするには、`@plugin_entry` に `metadata={"agent_hidden": True}` を付けます。[Agent に見えるエントリー](./entries#which-entries-the-agent-can-see)を参照してください。

TSX パネルを持つプラグインは、待機に入りません。[オンデマンド起動](./runtime-model#start-on-demand)を参照してください。

## 編集中の反映方法 {#while-you-edit}

| 変えたもの | すること |
|-------------|---------|
| パネル、パネルがインポートするファイル、Markdown ガイド、`i18n/*.json` | プラグインのページをいったん離れて、開き直します。リロードが必要なのは、`self.i18n.t()` で出すテキストだけです |
| Python コード | プラグインのページで**その他 > リロード** |
| `plugin.toml` | **その他 > リロード**のあと、プラグインのページを開き直します。プラグインがオフなら、代わりに**インストール済み > その他 > 表示を更新**を使います |

[ホットリロード](./runtime-model#hot-reload-while-developing)の対象は、Python ファイルと `plugin.toml` だけです。

パネルの実行中に起きたエラーは、パネルの上に表示されます。構文やインポートのエラーは、パネルの代わりに、ファイル名、行、列とともに表示されます。`console.log()` の出力先は、ブラウザーの開発者コンソールです。

## マニフェスト {#the-manifest}

`[[plugin.ui.panel]]`、`[[plugin.ui.guide]]`、`[[plugin.ui.docs]]` のテーブル一つが、一つのサーフェスです。パネルは、プラグインのページの**パネル**で開きます。`guide` と `docs` のサーフェスは、まとめて**詳細 > チュートリアル**に並びます。どちらも Markdown でも TSX でも書けます。

| キー | 既定値 | 意味 |
|-----|---------|---------|
| `entry` | 必須 | プラグインフォルダー内のファイルパス。ファイルがない場合、パネルは表示されず、ガイドは利用できないと表示されます。プラグインのページに警告が出ます |
| `id` | 拡張子を除いたファイル名。`index`、`panel`、`main` の場合は `main` | 同じ種類のサーフェスの中で重複しないこと |
| `title` | `id` の値 | 文字列、または `{ "$i18n" = "panel.title", default = "Quick Notes" }` |
| `mode` | 拡張子で決まります。`.tsx` / `.jsx` は `hosted-tsx`、`.md` / `.mdx` は `markdown`、`.html` / `.htm` は `static` | [ローカル HTTP サービス](./static-ui#local-http-service)には `mode = "service"` と書きます。`auto` は受け付けられますが、何も表示されません |
| `context` | `id` の値 | どの `@ui.context(id=...)` が `props.state` に入るか |
| `permissions` | 下の表を参照 | サーフェスに許可すること。リストを書くと、既定値は使われず、書いたものだけになります |
| `open_in` | なし | 受け付けられますが、プラグインのページは常にその場でサーフェスを表示します |

`[plugin.ui] enabled = false` と書くと、宣言したサーフェスがすべて非表示になります。

| 権限 | 既定で有効なもの | 効果 |
|------------|-------------------|--------|
| `state:read` | panel、guide、docs | `props.state` に値が入ります |
| `config:read` | panel | `props.config.value` に、プラグインの設定が丸ごと入ります。秘密の値も含みます |
| `action:call` | panel | `props.actions` に値が入り、呼び出しもできます |
| `document:parse` | なし | [`api.parseDocument()`](#read-a-pdf-or-docx) を使えます |
| `file:download` | なし | [静的ページとサービスページ](./static-ui)でダウンロードできます |

`config:write`、`logs:read`、`runs:read` は受け付けられますが、効果はありません。知らない名前は、警告を出して無視されます。これらの権限は、`plugin.toml` のいちばん上の階層に書く [`[permissions]` テーブル](./permissions)の権限とは別のものです。

プラグインの設定に秘密の値があるときは、パネルに渡さないように、`permissions = ["state:read", "action:call"]` と書いてください。

## Python 側 {#python-side}

### `@ui.context` {#ui-context}

```python
@ui.context(id="main")
async def panel_state(self):
    return {"notes": self.notes}
```

- `id` を省くと `"main"` になります。
- メソッドは引数を取りません。プラグインクラスに書いてください。`PluginRouter` に書いたものは見つかりません。
- dict、list、Pydantic モデルのどれかを返します。モデルを返すと `props.stateSchema` にも値が入ります。それ以外の値は `{"value": ...}` として届きます。
- パネルを開いたとき、更新のたび、そしてパネルがアクションを呼ぶ直前に毎回実行されます。速く終わり、副作用のない処理にしてください。
- 使える時間は約 4 秒です。間に合わない、例外が出た、メソッドがない、のどれかなら、`props.state` は `{}` になり、`props.warnings` にコード `ui_context_failed` が入ります。アクションはそのまま使えます。

### `@ui.action` {#ui-action}

`@plugin_entry` の上に付けます。そのエントリーは、同じプラグインのパネルのうち `action:call` を持つものすべてと、[チャットカード](./chat-cards)から呼べるようになります。

| パラメーター | 既定値 | 意味 |
|-----------|---------|---------|
| `id` | エントリーの ID | パネルで使う名前 |
| `label` | エントリーの `name` | ボタンの文字。`tr(...)` も使えます |
| `tone` | `"default"` | `primary`、`success`、`warning`、`danger`、`info`、`default` |
| `confirm` | `False` | `True`、または自分で書いた質問（文字列か `tr(...)`）。`ActionButton` と `ActionForm` は、エントリーを実行する前にこれを表示して確認します。`api.call()` は確認しません |
| `refresh_context` | `True` | 成功すると、`ActionButton` と `ActionForm` は `props.state` を読み直します。`api.call()` は読み直しません |
| `group`、`order` | `None`、`0` | `props.actions` は `group`、`order`、`label` の順で並べ替えられます |
| `icon` | `None` | そのままパネルに渡されます |

## パネルの props {#panel-props}

| prop | 内容 |
|------|---------|
| `state` | `@ui.context` の値 |
| `actions` | `@ui.action` を付けたエントリー：`id`、`entry_id`、`label`、`description`、`input_schema`、`tone`、`confirm`、`refresh_context` |
| `api` | `call()`、`refresh()`、`parseDocument()`、`display` |
| `t(key, params?)`、`locale`、`i18n` | [翻訳](#translate-a-panel) |
| `config` | `{ schema, value, readonly }`。読み取り専用です。設定は Python で変えてください |
| `plugin`、`surface`、`entries` | プラグイン、このサーフェス、すべてのエントリーの情報 |
| `stateSchema` | Python が Pydantic モデルを返したときの `state` のスキーマ |
| `warnings` | `[{ path, code, message }]`：マニフェストや状態の問題 |
| `useLocalState` | インポートできるものと同じフック |
| `host` | N.E.K.O の `{ origin }` |

## パネルから Python を呼ぶ {#call-python-from-the-panel}

`ActionButton` か `ActionForm` で足りるなら、それを使います。実行中の表示、エラーの表示、確認まで自動で行います。それ以外の場合は `props.api` を使います。

```tsx
import { Button, Page, useToast } from "@neko/plugin-ui"
import type { PluginSurfaceProps } from "@neko/plugin-ui"

export default function Panel(props: PluginSurfaceProps) {
  const toast = useToast()

  async function addNote() {
    try {
      const answer = await props.api.call("add_note", { text: "牛乳を買う" })
      toast.success(`メモは ${answer.result.count} 件です`)
      await props.api.refresh()
    } catch (error) {
      toast.error((error as Error).message)
    }
  }

  return (
    <Page title={props.plugin.name}>
      <Button onClick={addNote}>メモを追加</Button>
    </Page>
  )
}
```

- `api.call(actionId, args?, options?)` の結果は `{ plugin_id, action_id, result }` です。`result` は `Ok(...)` の中の値です。`ActionButton` と `ActionForm` の `onResult` にも同じオブジェクトが渡ります。
- `api.call()` が `props.state` を読み直すことはありません。何かを変える呼び出しのあとは、`await props.api.refresh()` を呼んでください。
- オプションは `timeoutMs`、`signal`（`AbortSignal`）、`userInitiated` です。
- クリック、送信、変更のハンドラーの中で直接呼ぶと、ユーザーが始めた呼び出しとして扱われます。`await` のあとの呼び出しは、そう扱われません。プラグインがオフのとき、ユーザーが始めたものとして扱われない呼び出しは、何も表示せずに約 3 秒間再試行してから失敗します。実際にユーザーが始めた呼び出しなら、`{ userInitiated: true }` を渡してください。
- `api.display` は、パネルを集中モードや全画面表示に切り替えます。[集中モードと全画面表示](./static-ui#focus-and-fullscreen)を参照してください。

### 時間の上限 {#time-limits}

| 対象 | 上限 | 変え方 |
|------|-------|----------------|
| `ActionButton`、`ActionForm` | 315 秒 | 変えられません |
| `api.call()` | 315 秒 | `{ timeoutMs: 600000 }` |
| エントリー自体 | 300 秒 | `@plugin_entry(timeout=600)` |
| `confirm` で開くダイアログ | 2 分。過ぎるとアクションは実行されません | 変えられません |

呼び出しが時間切れになるか中止されると、実行中の `async` エントリーはキャンセルされます。それまでボタンは処理中のままです。何分もかかる処理では、[バックグラウンドタスク](./runtime-model#background-work)を始めてすぐに結果を返し、進捗を `@ui.context` の値に入れてください。パネルは `props.api.refresh()` のたびにそれを受け取ります。パネルから呼ばれたエントリーの中では、`run_update()` と `export_push()` はエラーになります。[「実行」になる呼び出しは一部だけ](./sdk-reference#run-update)だからです。

### 呼び出しが失敗したとき {#when-a-call-fails}

Promise は reject され、`message`、`code`、`status`、`details` を持つ `Error` が渡されます。

| `code` | `status` | 原因 |
|--------|----------|-------|
| `PLUGIN_NOT_RUNNING` | 409 | プラグインがオフです |
| `PLUGIN_UI_ACTION_FORBIDDEN` | 403 | ID が違う、エントリーに `@ui.action` がない、または `action:call` がありません |
| `PLUGIN_UI_ACTION_FAILED` | 500 | エントリーが `Err(...)` を返した、例外を送出した、または時間切れになりました |
| `PLUGIN_UI_ACTION_NOT_FOUND` | 404 | プラグインにエントリーがありません |
| `PLUGIN_UI_SURFACE_NOT_FOUND` | 404 | サーフェスがマニフェストからなくなっています。ページを開き直してください |
| `PLUGIN_UI_CONTEXT_QUERY_FAILED` | 500 | プラグインが応答しませんでした |
| なし | なし | `message` が `Hosted surface request timed out` になるか、自分の `signal` で中止して `name` が `AbortError` になります |

`PLUGIN_UI_ACTION_FAILED` のときの `message` は次のとおりです。

| エントリーの動き | `message` |
|-----------|-----------|
| `ValueError("ディスクの空きがありません")` を送出した | `ディスクの空きがありません` |
| `Err(SdkError("ディスクの空きがありません"))` を返した | `Plugin 'quick_notes' entry 'add_note' execution failed: ディスクの空きがありません` |
| 自分の時間の上限に達した | `Failed to execute plugin UI action` |

`status` が 409 か 500 のときは、N.E.K.O もウィンドウの上部にメッセージを出します。そのため、ユーザーにはパネルが出したメッセージと N.E.K.O のメッセージの両方が見えることがあります。オフのプラグインへのバックグラウンドの呼び出しでは、何も出ません。

## コンポーネント {#components}

すべて `@neko/plugin-ui` からインポートします。全コンポーネントと正確な props は [index.d.ts](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/sdk/hosted-ui/index.d.ts) にあります。このファイルにない名前は存在しません。

| 用途 | コンポーネント |
|---------|------------|
| ページの枠 | `Page`、`Card`、`Section`、`Heading`、`Divider` |
| 配置 | `Stack`（縦）、`Inline`（横）、`Grid`、`Columns`、`Split`、`Container`、`ScrollArea`、`Toolbar`、`ToolbarGroup` |
| 折りたたみと切り替え | `Tabs`、`Accordion`、`Steps`、`Step` |
| テキストと状態 | `Text`、`TextBlock`、`StatusBadge`、`StatCard`、`Progress`、`Alert`、`Tip`、`Warning`、`Tooltip`、`InlineError`、`EmptyState` |
| データの表示 | `DataTable`、`List`、`KeyValue`、`JsonView`、`CodeBlock`、`LogViewer`、`Markdown` |
| ボタン | `Button`、`ButtonGroup`、`ActionButton`、`RefreshButton` |
| フォーム | `ActionForm`、`Form`、`FormSection`、`FormActions`、`Field` |
| 入力 | `Input`、`NumberInput`、`PasswordInput`、`Textarea`、`Select`、`RadioGroup`、`SegmentedControl`、`Switch`、`Checkbox`、`CheckboxGroup`、`Slider`、`JsonEditorLite` |
| ファイルとメディア | `ImageUpload`、`AudioUpload`、`VideoUpload`、`ImagePreview`、`AudioPlayer`、`VideoPlayer`、`Gallery`、`FileDownload` |
| いろいろな型の結果 | `ArtifactRenderer`、`ArtifactCard`、`ArtifactList` |
| ダイアログと読み込み | `Modal`、`ConfirmDialog`、`AsyncBlock`、`ErrorBoundary` |

普通の HTML タグも使えます。`className` も使え、`style` はオブジェクトで渡します。

間違えやすい点は次のとおりです。

- 入力コンポーネントの `onChange` が受け取るのは、イベントではなく値です。`Select` は常に文字列を渡します。`NumberInput` は数値を渡し、空なら `""` を渡します。
- `<Input type="file">` ではファイルを受け取れません。普通の `<input type="file">` か、アップロード用のコンポーネントを使ってください。アップロード用のコンポーネントの `onChange` は `{ name, mime, size, dataUrl }` を受け取ります。
- `ActionButton` には、`actionId` だけでなく `action={...}` を渡してください。`actionId` だけだと、アクションの `label`、`tone`、`confirm`、`refresh_context` がボタンに伝わりません。
- `ActionForm` は `input_schema` から入力欄を作ります。`enum` は選択欄、boolean はスイッチ、array はカンマ区切りのリスト、object は JSON テキスト、それ以外はテキスト入力です。ラベルにはパラメーターの `title` を使い、なければ `description`、それもなければ名前を使います。
- `ActionForm` は、`int` と `float` の入力を数値に変えます。リストの要素は常に文字列で届きます。`int | None` や `bool | None` のパラメーターも文字列で届くので、Python で変換してください。
- `Tabs` にはそれぞれ別の `id` を付けてください。付けない `Tabs` が二つあると、一緒に切り替わります。
- `Markdown` は Markdown を解析しません。ひとまとまりのテキストに見た目を付けるだけです。
- `FileDownload` に `href` を渡すと、ユーザーのブラウザーでアドレスを開きます。`path` を渡すと、ローカルのファイルやフォルダーを開きます。開けるのは、プラグインフォルダーかそのデータフォルダーの中だけです。しかも、デスクトップアプリでしか使えません。
- コンポーネントに組み込まれたテキストは、ユーザーの言語に合わせて表示されます。`DataTable` が空のときのテキスト、`RefreshButton` のラベル、`ActionForm` の入力チェックのメッセージなどです。自分で渡した `emptyText`、`label`、`title`、`successMessage` があれば、そちらが使われます。入力チェックのメッセージは差し替えられません。エラーの `message` は英語のままです。

## フック {#hooks}

| フック | 用途 |
|------|-----|
| `useState`、`useReducer`、`useEffect`、`useMemo`、`useCallback`、`useRef` | React と同じです |
| `useLayoutEffect` | `useEffect` と同じタイミングで動きます |
| `useLocalState(key, initial)` | 名前を付けて保存する状態。隠してまた表示する部分などに使います。パネルを閉じると消えます |
| `useForm(initial, { validate })` | 値、エラー、`field(name)`、`checkbox(name)`、`handleSubmit(onValid)` |
| `useAsync(loader, deps)` | `{ loading, error, data, reload }` |
| `useToast()`、`useConfirm()` | 短いメッセージ。`await confirm("削除しますか？")` は `true` か `false` を返します |
| `useDebounce`、`useDebouncedState` | 少し遅れて変わる値 |
| `useI18n` | 自作のコンポーネントの中で使う `{ t, locale }` |
| `useElementSize`、`useScrollIntoView`、`useScrollToBottom`、`useClipboard` | サイズ、スクロール、クリップボード |

パネルを開いたあとで追加のデータを読み込む例です。

```tsx
const tools = useAsync(() => props.api.call("list_tools"), [])

if (tools.loading) return <Text>読み込み中...</Text>
if (tools.error) return <InlineError title="読み込めませんでした" error={tools.error} />
return <DataTable data={tools.data.result.tools} emptyText="ツールはありません" />
```

パネルは、React に似た小さなランタイムで動きます。関数コンポーネント、フラグメント、key 付きの子要素、制御された入力、上のフックが使えます。クラスコンポーネント、Context、ポータル、Suspense、`dangerouslySetInnerHTML` は使えません。

## PDF や DOCX を読む {#read-a-pdf-or-docx}

`api.parseDocument(file)` は、ユーザーが選んだ PDF や DOCX の本文を返します。その前に、ユーザーへの確認が出ます。パネルに次の権限を加えてください。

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
      setLines((previous) => [...previous, `${doc.name}：${doc.chars} 文字`])
    } catch (error) {
      toast.error(`${file.name}：${(error as HostedDocumentError).code || "中止しました"}`)
    }
  }

  // すべてのファイルを await より前に、ここで始めます。そうすると確認が一度で済みます。
  function onPick(event: any) {
    const files: File[] = Array.from(event.target.files || [])
    files.forEach((file) => { void readOne(file) })
  }

  return (
    <Page title={props.plugin.name}>
      <Card title="文書">
        <input type="file" multiple accept=".pdf,.docx" onChange={onPick} />
        {lines.map((line, index) => <Text key={index}>{line}</Text>)}
      </Card>
    </Page>
  )
}
```

結果は `{ name, sourceType, mime, originalSize, chars, encoding, truncated, content, meta? }` です。本文は `content` に入ります。

| 項目 | 上限 |
|-------|-------|
| ファイルサイズ | 16 MiB |
| 本文 | 32,000 文字。超えた分は切り捨てられ、`truncated` が `true` になります |
| PDF のページ数 | 40。超えた分は切り捨てられ、`truncated` が `true` になります |
| 一つのパネルで待機中または読み取り中のファイル | 20 |
| 時間（確認と順番待ちを含む） | 30 秒。`timeoutMs` で変えられます |

守ることは次のとおりです。

- クリック、変更、ドロップのハンドラーの中で直接呼びます。タイマーからの呼び出しや `await` のあとの呼び出しは拒否されます。
- ファイルが複数あるときは、同じハンドラーの中で、ファイルごとに一回ずつ呼びます。約 100 ミリ秒以内の呼び出しは、一つの確認にまとまります。先に `useConfirm()` で聞かないでください。聞いてしまうと、一回しか呼べなくなります。
- ファイルは二つずつ読み取ります。残りは順番を待ちます。
- `document_parse_busy` のあとは、ユーザーの次のクリックかドロップを待ってください。コードから再試行しないでください。

| `error.code` | 原因 |
|--------------|-------|
| `document_parse_permission_denied` | `document:parse` がない、ユーザーが始めた呼び出しではない、ユーザーが断った、または `confirm` のダイアログが開いています |
| `document_parse_busy` | 確認がすでに画面に出ているか、20 個のファイルが待っています |
| `document_parse_timeout` | 時間切れになりました |
| `document_too_large`、`unsupported_document` | 前者は 16 MiB を超えています。後者は PDF でも DOCX でもありません |
| `invalid_pdf`、`invalid_ooxml`、`encrypted_pdf_unsupported`、`legacy_office_unsupported`、`macro_document_unsupported`、`no_readable_text`、`garbled_text`、`document_parse_failed` | ファイルを読み取れません |
| なし | 自分の `signal` で止めました。`name` は `AbortError` です |

## パネルを複数のファイルに分ける {#split-a-panel-into-files}

プラグイン内のほかのファイルは、相対パスでインポートします。

```tsx
import { ItemTable } from "./ItemTable"
import type { Item } from "./types"
```

- 使えるのは `.tsx`、`.ts`、`.jsx`、`.js` のファイルと、`index` ファイルのあるフォルダーです。どれもプラグインフォルダーの中に置いてください。`.ts` ファイルに JSX は書けません。
- インポートできるのは `@neko/plugin-ui` と自分のファイルだけです。npm パッケージ、CSS ファイル、画像、実行時の `import()` は使えません。
- 二つのファイルが互いをインポートしてはいけません。型だけが要るときは `import type` を使ってください。
- `export namespace`、`export const { a } = obj`、`export const a = 1, b = 2` という書き方のエクスポートは拒否されます。
- ファイルのトップレベルで、`require`、`exports`、`module` という名前を使わないでください。
- 上限は 512 ファイル、合計 4 MiB です。`entry` に書いたファイルは数えません。

このルールに反すると、パネルは止まり、`Missing hosted TSX dependency: ./ItemTable (from ui/panel.tsx:3:27)` のようなメッセージが出ます。

## パネルを翻訳する {#translate-a-panel}

`i18n/` に、言語ごとに JSON ファイルを一つずつ置きます。基準になるのは `en.json` です。

```json
{
  "panel.title": "Quick Notes",
  "panel.count": "{count} notes",
  "actions.add": "Add note"
}
```

| 場所 | 書き方 |
|-------|-----|
| TSX | `props.t("panel.count", { count: 3 })`。見つからないときのテキストは `props.t("panel.count", { defaultValue: "Notes" })` |
| デコレーターの `name`、`description`、`label`、`confirm`、`input_schema={...}` の中の説明、`@ui.context` が返す値 | `tr("actions.add", default="Add note")`。`plugin.sdk.plugin` からインポートします。`Annotated[str, tr(...)]` では使えません |
| `plugin.toml` のサーフェスのタイトル | `title = { "$i18n" = "panel.title", default = "Quick Notes" }` |
| Python が自分で組み立てるテキスト | `self.i18n.t("panel.count", locale="ja", count=3)`。Python からは、見ている人の言語がわかりません。`locale=` を省くと、プラグインの既定の言語になります |

キーは、ユーザーの言語（`pt-BR`）、その基本言語（`pt`）、`zh-CN`（中国語の場合だけ）、プラグインの既定の言語、`en`、見つからないときのテキストの順に探します。どれもなければ、キーそのものが表示されます。

各ファイルには、キーとテキストの組を一段だけで書きます。入れ子のオブジェクトは読まれません。512 KiB を超えるファイルや、JSON が壊れているファイルは無視されます。フォルダーが `i18n` でない場合や、基準の言語が `en` でない場合は、[`[plugin.i18n]`](./plugin-toml#plugin-i18n) で `locales_dir` と `default_locale` を設定します。

ユーザーが言語を変えても、開いている TSX パネルは前の言語のままです。**言語を適用してパネルを再読み込み**を押すと切り替わります。

**言語ごとにファイルを丸ごと用意する。** パネルやガイドの隣に、翻訳したファイルを置くこともできます。名前は `<name>.<language>.<extension>` です。

| ファイル | 表示される相手 |
|------|-------------|
| `docs/quickstart.md` | 簡体字中国語のユーザーと、より合うファイルがないすべての人 |
| `docs/quickstart.en.md` | 英語のユーザーと、自分の言語のファイルがない、そのほかの言語のユーザー |
| `docs/quickstart.ja.md` | 日本語のユーザー |

`i18n/` とは違い、ここでは言語の付いていないファイルが**簡体字中国語**です。`quickstart.zh-CN.md` は、簡体字中国語のユーザーには表示されません。ファイルを一つだけ用意した場合は、全員にそれが表示されます。

## Markdown ガイド {#markdown-guides}

```toml
[[plugin.ui.guide]]
id = "quickstart"
title = "クイックスタート"
entry = "docs/quickstart.md"
```

ガイドで使えるのは、`#`、`##`、`###` の見出し、段落、入れ子にしない `-` のリスト、`>` の引用、フェンス付きコードブロック、インラインコード、`http` / `https` のリンクです。入れ子のリストは一段になります。太字、斜体、番号付きリスト、表、画像、より深い見出し、相対リンク、HTML など、それ以外はただの文字として表示されます。

サーフェスのタイトルは本文の上に表示されるので、`#` の見出しで繰り返さないでください。ファイルの一行が、そのまま一つの段落になります。もっと凝ったものが必要なら、ガイドに `.tsx` ファイルを使ってください。

## サンドボックスで使えないもの {#what-the-sandbox-blocks}

TSX のパネルとガイドは、N.E.K.O のページにアクセスできない、隔離されたフレームの中で動きます。

| 使えないもの | 代わりに使うもの |
|---------------|-------------|
| `localStorage`、`sessionStorage`（エラーになります） | 表示の状態には `useLocalState`、データには Python と[保存機能](./storage) |
| `alert()`、`confirm()`、`prompt()`、ポップアップ | `useToast()`、`useConfirm()`、アクションの `confirm` |
| N.E.K.O への `fetch()` | `props.api` |
| TSX の中：フォーム自身による送信（`action`、`form.submit()`） | フォームの `onSubmit` で受け取り、`props.api` を呼ぶ |
| TSX の中：Web サイトへのリンク（`<a>`）と `window.open()` | `href` を渡した `FileDownload`。ユーザーのブラウザーでアドレスを開きます |

フォームの制限は、パネル自身のフォームだけが対象です。パネルに埋め込んだ外部の Web サイトは対象外で、そのサイトのフォームは通常どおり送信されます。

キーや秘密の値、ネットワークへのリクエストは、Python 側で扱ってください。

## パネルをチェックする {#check-your-panel}

`uv run neko-plugin check quick_notes` は、マニフェストと、`entry` に書いたファイルがあるかどうかを調べます。TSX の中身は読みません。

TSX のチェックは、型のエラー、間違った props、正しくないインポートを見つけます。プラグインを中に置いたソース版の N.E.K.O と、Node.js 22（22.12 以降）または 24 以降、Python 3.11 以降が必要です。リポジトリのルートで実行します。

```bash
npm ci
npm run check-hosted-tsx --workspace=frontend/plugin-manager -- plugin/plugins/quick_notes
```

`npm ci` は最初に一度だけ実行します。ソース版がないときは、パネルを開いてください。構文とインポートのエラーは、パネル自身が表示します。

## 完全な例 {#complete-examples}

- [MCP Adapter のパネル](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/plugins/mcp_adapter/ui/panel.tsx)：表、フォーム、JSON のインポート、トースト、確認。
- [LifeKit のパネル](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/plugins/lifekit/ui/panel.tsx)：設定フォーム、保存した場所。
