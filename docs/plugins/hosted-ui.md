# Hosted UI: panels and guides

Hosted UI gives your plugin its own panel (buttons, forms, tables) and guide pages inside the plugin manager. You write the logic in Python and the panel in one TSX file. There is no build step and nothing to install.

## Which kind of UI

| You want | Use |
|----------|-----|
| Let the user change a few settings | A [settings form](./storage#settings-form). It needs no panel |
| Buttons, forms, tables, status | A TSX panel (this page) |
| A read-only guide | A [Markdown guide](#markdown-guides) (this page) |
| A small card in the chat or in the task window | [Chat cards](./chat-cards) |
| Your own HTML page with your own JavaScript or npm libraries | A [static page](./static-ui) |
| A web app with its own HTTP, SSE or WebSocket server | A [local HTTP service](./static-ui#local-http-service) |

## The smallest panel

The plugin in this example has the id `quick_notes`.

**1. Declare the panel in `plugin.toml`.**

```toml
[[plugin.ui.panel]]
id = "main"
title = "Quick Notes"
entry = "ui/panel.tsx"
```

**2. Give it data and an action in `__init__.py`.**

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

    @ui.action(label="Add note")
    @plugin_entry(id="add_note", description="Save one short note.")
    async def add_note(self, text: Annotated[str, "Note"], **_):
        self.notes.append({"id": len(self.notes) + 1, "text": text})
        return Ok({"count": len(self.notes)})
```

**3. Write `ui/panel.tsx`.** The file must export a default function component.

```tsx
import { ActionForm, Card, DataTable, Page, Stack, Text } from "@neko/plugin-ui"
import type { PluginSurfaceProps } from "@neko/plugin-ui"

type State = { notes?: Array<{ id: number; text: string }> }

export default function Panel(props: PluginSurfaceProps<State>) {
  const { state, actions } = props
  const addNote = actions.find((action) => action.id === "add_note")

  return (
    <Page title={props.plugin.name}>
      <Card title="Notes">
        <Stack>
          <DataTable
            data={state.notes || []}
            rowKey="id"
            columns={[{ key: "text", label: "Note" }]}
            emptyText="No notes yet"
          />
          {addNote
            ? <ActionForm action={addNote} successMessage="Saved" />
            : <Text>Turn the plugin on to add notes.</Text>}
        </Stack>
      </Card>
    </Page>
  )
}
```

**4. Open it.** Run `uv run neko-plugin check quick_notes`. Turn the plugin on, or use **More > Reload** if it is already on. Then open **Plugins > Installed**, your plugin, **Panel**. If there is no **Panel**, a warning on that page says what is wrong with the manifest.

How the pieces connect:

- The value returned by `@ui.context` is `props.state` in the panel.
- `@ui.action` makes an entry callable from the panel. An entry without it cannot be called from there.
- `ActionForm` draws a form from the entry's parameters, runs the entry, then loads `props.state` again.
- While the plugin is off, `props.state` is `{}` and `props.actions` has no `add_note`. Always handle that case, as above.
- The notes live in memory and are gone after a reload. [Storage](./storage) shows how to keep them.
- The Agent can use the entry too. To keep an entry for the panel only, add `metadata={"agent_hidden": True}` to `@plugin_entry`. See [Which entries the Agent can see](./entries#which-entries-the-agent-can-see).

A plugin with a TSX panel is never put on standby. See [Start on demand](./runtime-model#start-on-demand).

## While you edit

| You changed | Do this |
|-------------|---------|
| The panel, a file it imports, a Markdown guide, `i18n/*.json` | Leave the plugin's page and open it again. Only texts from `self.i18n.t()` need a reload |
| Python code | **More > Reload** on the plugin's page |
| `plugin.toml` | **More > Reload**, then open the plugin's page again. If the plugin is off, use **Installed > More > Refresh** instead |

[Hot reload](./runtime-model#hot-reload-while-developing) covers Python files and `plugin.toml` only.

An error while the panel runs is shown above the panel. A syntax or import error is shown instead of the panel, with the file, line and column. `console.log()` goes to the browser's developer console.

## The manifest

A surface is one `[[plugin.ui.panel]]`, `[[plugin.ui.guide]]` or `[[plugin.ui.docs]]` table. Panels open under **Panel** on the plugin's page. `guide` and `docs` surfaces are listed together under **Details > Guide**; both can be Markdown or TSX.

| Key | Default | Meaning |
|-----|---------|---------|
| `entry` | required | File path inside the plugin folder. If the file does not exist, a panel is left out and a guide is shown as unavailable. The plugin's page has a warning |
| `id` | File name without extension; `main` for `index`, `panel` and `main` | Unique among surfaces of the same kind |
| `title` | The `id` | A text, or `{ "$i18n" = "panel.title", default = "Quick Notes" }` |
| `mode` | From the extension: `.tsx` / `.jsx` is `hosted-tsx`, `.md` / `.mdx` is `markdown`, `.html` / `.htm` is `static` | Write `mode = "service"` for a [local HTTP service](./static-ui#local-http-service). `auto` is accepted but shows nothing |
| `context` | The `id` | Which `@ui.context(id=...)` fills `props.state` |
| `permissions` | See below | What the surface may do. A list you write replaces the default |
| `open_in` | none | Accepted, but the plugin's page always shows the surface in place |

`[plugin.ui] enabled = false` hides every surface you declared.

| Permission | On by default for | Effect |
|------------|-------------------|--------|
| `state:read` | panel, guide, docs | Fills `props.state` |
| `config:read` | panel | Fills `props.config.value` with the plugin's whole configuration, secrets included |
| `action:call` | panel | Fills `props.actions` and allows calls to them |
| `document:parse` | none | Allows [`api.parseDocument()`](#read-a-pdf-or-docx) |
| `file:download` | none | Allows downloads on [static and service pages](./static-ui) |

`config:write`, `logs:read` and `runs:read` are accepted but have no effect. An unknown name is ignored with a warning. These permissions are not the ones in the top-level [`[permissions]` table](./permissions).

If a setting of your plugin is secret, keep it out of the panel: write `permissions = ["state:read", "action:call"]`.

## Python side

### `@ui.context`

```python
@ui.context(id="main")
async def panel_state(self):
    return {"notes": self.notes}
```

- `id` is `"main"` if you leave it out.
- The method takes no arguments. Put it on the plugin class: one on a `PluginRouter` is not found.
- Return a dict, a list or a Pydantic model. A model also fills `props.stateSchema`. Any other value arrives as `{"value": ...}`.
- It runs when the panel opens, on every refresh, and before every action the panel calls. Keep it fast and free of side effects.
- It has about 4 seconds. If it is too slow, raises or does not exist, `props.state` is `{}`, `props.warnings` contains the code `ui_context_failed`, and actions still work.

### `@ui.action`

Put it above `@plugin_entry`. The entry becomes callable from every panel of the plugin that has `action:call`, and from its [chat cards](./chat-cards).

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `id` | The entry id | Name used in the panel |
| `label` | The entry's `name` | Button text. Accepts `tr(...)` |
| `tone` | `"default"` | `primary`, `success`, `warning`, `danger`, `info`, `default` |
| `confirm` | `False` | `True`, or your own question (a text or `tr(...)`). `ActionButton` and `ActionForm` ask it before they run the entry. `api.call()` does not |
| `refresh_context` | `True` | `ActionButton` and `ActionForm` load `props.state` again after success. `api.call()` does not |
| `group`, `order` | `None`, `0` | `props.actions` is sorted by group, order, label |
| `icon` | `None` | Passed to the panel as it is |

## Panel props

| Prop | Content |
|------|---------|
| `state` | The value from `@ui.context` |
| `actions` | Entries with `@ui.action`: `id`, `entry_id`, `label`, `description`, `input_schema`, `tone`, `confirm`, `refresh_context` |
| `api` | `call()`, `refresh()`, `parseDocument()`, `display` |
| `t(key, params?)`, `locale`, `i18n` | [Translation](#translate-a-panel) |
| `config` | `{ schema, value, readonly }`. Read only: change settings in Python |
| `plugin`, `surface`, `entries` | Information about the plugin, this surface, and all entries |
| `stateSchema` | Schema of `state` when Python returned a Pydantic model |
| `warnings` | `[{ path, code, message }]`: problems with the manifest or the state |
| `useLocalState` | The same hook you can import |
| `host` | `{ origin }` of N.E.K.O |

## Call Python from the panel

Use `ActionButton` or `ActionForm` when they fit. They show the running state, the error and the confirmation for you. Use `props.api` for everything else:

```tsx
import { Button, Page, useToast } from "@neko/plugin-ui"
import type { PluginSurfaceProps } from "@neko/plugin-ui"

export default function Panel(props: PluginSurfaceProps) {
  const toast = useToast()

  async function addNote() {
    try {
      const answer = await props.api.call("add_note", { text: "Buy milk" })
      toast.success(`${answer.result.count} notes`)
      await props.api.refresh()
    } catch (error) {
      toast.error((error as Error).message)
    }
  }

  return (
    <Page title={props.plugin.name}>
      <Button onClick={addNote}>Add a note</Button>
    </Page>
  )
}
```

- `api.call(actionId, args?, options?)` resolves to `{ plugin_id, action_id, result }`. `result` is the value inside your `Ok(...)`. `onResult` of `ActionButton` and `ActionForm` gets the same object.
- `api.call()` never reloads `props.state`. Call `await props.api.refresh()` after a call that changed something.
- Options are `timeoutMs`, `signal` (an `AbortSignal`) and `userInitiated`.
- A call made directly in a click, submit or change handler counts as started by the user. A call after an `await` does not. If the plugin is off, a call that does not count is retried silently for about 3 seconds before it fails. Pass `{ userInitiated: true }` when the user did start it.
- `api.display` switches the panel to focus mode or fullscreen. See [Focus and fullscreen](./static-ui#focus-and-fullscreen).

### Time limits

| What | Limit | Change it with |
|------|-------|----------------|
| `ActionButton`, `ActionForm` | 315 seconds | Cannot be changed |
| `api.call()` | 315 seconds | `{ timeoutMs: 600000 }` |
| The entry itself | 300 seconds | `@plugin_entry(timeout=600)` |
| The dialog opened by `confirm` | 2 minutes, then the action is not run | Cannot be changed |

When a call times out or is aborted, the running `async` entry is cancelled. Until then, the button stays busy. So for work that takes minutes, start a [background task](./runtime-model#background-work), return at once, and put the progress into the value of `@ui.context`. The panel sees it after each `props.api.refresh()`. `run_update()` and `export_push()` raise an error in an entry that a panel called: [only some calls are runs](./sdk-reference#run-update).

### When a call fails

The promise rejects with an `Error` that has `message`, `code`, `status` and `details`.

| `code` | `status` | Cause |
|--------|----------|-------|
| `PLUGIN_NOT_RUNNING` | 409 | The plugin is off |
| `PLUGIN_UI_ACTION_FORBIDDEN` | 403 | Wrong id, no `@ui.action` on the entry, or no `action:call` |
| `PLUGIN_UI_ACTION_FAILED` | 500 | The entry returned `Err(...)`, raised, or ran out of time |
| `PLUGIN_UI_ACTION_NOT_FOUND` | 404 | The plugin has no entries |
| `PLUGIN_UI_SURFACE_NOT_FOUND` | 404 | The surface is no longer in the manifest. Open the page again |
| `PLUGIN_UI_CONTEXT_QUERY_FAILED` | 500 | The plugin did not answer |
| none | none | `message` is `Hosted surface request timed out`, or `name` is `AbortError` after your own `signal` |

What `message` contains after `PLUGIN_UI_ACTION_FAILED`:

| The entry | `message` |
|-----------|-----------|
| raised `ValueError("Disk is full")` | `Disk is full` |
| returned `Err(SdkError("Disk is full"))` | `Plugin 'quick_notes' entry 'add_note' execution failed: Disk is full` |
| reached its own time limit | `Failed to execute plugin UI action` |

For status 409 and 500, N.E.K.O also shows the message at the top of its window, so the user may see yours and that one. A background call to a plugin that is off shows nothing.

## Components

Import everything from `@neko/plugin-ui`. [index.d.ts](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/sdk/hosted-ui/index.d.ts) lists every component with its exact props. A name that is not in that file does not exist.

| Purpose | Components |
|---------|------------|
| Page frame | `Page`, `Card`, `Section`, `Heading`, `Divider` |
| Arrange | `Stack` (vertical), `Inline` (horizontal), `Grid`, `Columns`, `Split`, `Container`, `ScrollArea`, `Toolbar`, `ToolbarGroup` |
| Fold and switch | `Tabs`, `Accordion`, `Steps`, `Step` |
| Text and status | `Text`, `TextBlock`, `StatusBadge`, `StatCard`, `Progress`, `Alert`, `Tip`, `Warning`, `Tooltip`, `InlineError`, `EmptyState` |
| Show data | `DataTable`, `List`, `KeyValue`, `JsonView`, `CodeBlock`, `LogViewer`, `Markdown` |
| Buttons | `Button`, `ButtonGroup`, `ActionButton`, `RefreshButton` |
| Forms | `ActionForm`, `Form`, `FormSection`, `FormActions`, `Field` |
| Inputs | `Input`, `NumberInput`, `PasswordInput`, `Textarea`, `Select`, `RadioGroup`, `SegmentedControl`, `Switch`, `Checkbox`, `CheckboxGroup`, `Slider`, `JsonEditorLite` |
| Files and media | `ImageUpload`, `AudioUpload`, `VideoUpload`, `ImagePreview`, `AudioPlayer`, `VideoPlayer`, `Gallery`, `FileDownload` |
| Results of mixed types | `ArtifactRenderer`, `ArtifactCard`, `ArtifactList` |
| Dialogs and loading | `Modal`, `ConfirmDialog`, `AsyncBlock`, `ErrorBoundary` |

Plain HTML tags work too, with `className`, and with `style` given as an object.

Things that surprise people:

- `onChange` of an input component receives the value, not an event. `Select` always gives a string. `NumberInput` gives a number, or `""` when empty.
- `<Input type="file">` cannot give you the file. Use a plain `<input type="file">`, or an upload component. Its `onChange` receives `{ name, mime, size, dataUrl }`.
- Pass `action={...}` to `ActionButton`, not only `actionId`. With `actionId` alone, the button does not know the action's `label`, `tone`, `confirm` and `refresh_context`.
- `ActionForm` builds its fields from `input_schema`: `enum` is a select, boolean a switch, array a comma-separated list, object a JSON text, anything else a text input. The label is the parameter's `title`, else its `description`, else its name.
- `ActionForm` turns `int` and `float` input into numbers. List items always arrive as text. So does a parameter typed `int | None` or `bool | None`: convert it in Python.
- Give each `Tabs` its own `id`. Two without one switch together.
- `Markdown` does not parse Markdown. It only styles a block of text.
- `FileDownload` with `href` opens the address in the user's browser. With `path` it opens a local file or folder, only inside your plugin folder or its data folder, and only in the desktop app.
- The built-in texts of the components follow the user's language, for example the empty text of `DataTable`, the label of `RefreshButton` and the field checks of `ActionForm`. Your own `emptyText`, `label`, `title` or `successMessage` takes the place of the built-in one. The field checks cannot be replaced. The `message` of an error stays English.

## Hooks

| Hook | Use |
|------|-----|
| `useState`, `useReducer`, `useEffect`, `useMemo`, `useCallback`, `useRef` | As in React |
| `useLayoutEffect` | Runs at the same time as `useEffect` |
| `useLocalState(key, initial)` | State stored under a name, for example for a part that you hide and show again. It is lost when the panel is closed |
| `useForm(initial, { validate })` | Values, errors, `field(name)`, `checkbox(name)`, `handleSubmit(onValid)` |
| `useAsync(loader, deps)` | `{ loading, error, data, reload }` |
| `useToast()`, `useConfirm()` | Short messages; `await confirm("Delete it?")` gives `true` or `false` |
| `useDebounce`, `useDebouncedState` | A value that follows after a delay |
| `useI18n` | `{ t, locale }` inside your own components |
| `useElementSize`, `useScrollIntoView`, `useScrollToBottom`, `useClipboard` | Size, scrolling, clipboard |

Extra data that you load after the panel opened:

```tsx
const tools = useAsync(() => props.api.call("list_tools"), [])

if (tools.loading) return <Text>Loading...</Text>
if (tools.error) return <InlineError title="Could not load" error={tools.error} />
return <DataTable data={tools.data.result.tools} emptyText="No tools" />
```

Panels use a small runtime that looks like React. Function components, fragments, keyed children, controlled inputs and the hooks above work. Class components, Context, portals, Suspense and `dangerouslySetInnerHTML` do not.

## Read a PDF or DOCX

`api.parseDocument(file)` gives you the text of a PDF or DOCX that the user picked. The user is asked first. Add the permission to the panel:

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
      setLines((previous) => [...previous, `${doc.name}: ${doc.chars} characters`])
    } catch (error) {
      toast.error(`${file.name}: ${(error as HostedDocumentError).code || "stopped"}`)
    }
  }

  // Start every file here, before any await, so that they share one question.
  function onPick(event: any) {
    const files: File[] = Array.from(event.target.files || [])
    files.forEach((file) => { void readOne(file) })
  }

  return (
    <Page title={props.plugin.name}>
      <Card title="Documents">
        <input type="file" multiple accept=".pdf,.docx" onChange={onPick} />
        {lines.map((line, index) => <Text key={index}>{line}</Text>)}
      </Card>
    </Page>
  )
}
```

The result is `{ name, sourceType, mime, originalSize, chars, encoding, truncated, content, meta? }`. `content` is the text.

| Limit | Value |
|-------|-------|
| File size | 16 MiB |
| Text | 32,000 characters, then cut; `truncated` is `true` |
| PDF pages | 40, then cut; `truncated` is `true` |
| Files waiting or being read in one panel | 20 |
| Time, including the question and the queue | 30 seconds, change it with `timeoutMs` |

Rules:

- Call it directly in a click, change or drop handler. A call from a timer or after an `await` is rejected.
- For several files, call it once per file in the same handler. Calls within about 100 ms share one question. Do not ask with `useConfirm()` first: that allows only one call.
- Files are read two at a time. The others wait.
- After `document_parse_busy`, wait for the user's next click or drop. Do not retry from code.

| `error.code` | Cause |
|--------------|-------|
| `document_parse_permission_denied` | No `document:parse`, not started by the user, the user said no, or a `confirm` dialog is open |
| `document_parse_busy` | The question is already on screen, or 20 files are waiting |
| `document_parse_timeout` | Time is up |
| `document_too_large`, `unsupported_document` | Over 16 MiB; not a PDF or DOCX |
| `invalid_pdf`, `invalid_ooxml`, `encrypted_pdf_unsupported`, `legacy_office_unsupported`, `macro_document_unsupported`, `no_readable_text`, `garbled_text`, `document_parse_failed` | The file cannot be read |
| none | `name` is `AbortError`: your own `signal` stopped it |

## Split a panel into files

Import other files of your plugin with a relative path:

```tsx
import { ItemTable } from "./ItemTable"
import type { Item } from "./types"
```

- The files can be `.tsx`, `.ts`, `.jsx`, `.js`, or a folder with an `index` file. They must be inside the plugin folder. `.ts` files cannot contain JSX.
- Only `@neko/plugin-ui` and your own files can be imported. npm packages, CSS files, images and `import()` at run time do not work.
- Two files must not import each other. Use `import type` when you only need a type.
- These exports are rejected: `export namespace`, `export const { a } = obj`, `export const a = 1, b = 2`.
- Do not name anything at the top level `require`, `exports` or `module`.
- The limit is 512 files and 4 MiB in total, not counting the entry file.

A broken rule stops the panel with a message such as `Missing hosted TSX dependency: ./ItemTable (from ui/panel.tsx:3:27)`.

## Translate a panel

Put one JSON file per language into `i18n/`. `en.json` is the base.

```json
{
  "panel.title": "Quick Notes",
  "panel.count": "{count} notes",
  "actions.add": "Add note"
}
```

| Where | How |
|-------|-----|
| TSX | `props.t("panel.count", { count: 3 })`. A fallback text: `props.t("panel.count", { defaultValue: "Notes" })` |
| `name`, `description`, `label` and `confirm` in decorators, descriptions inside `input_schema={...}`, and the value returned by `@ui.context` | `tr("actions.add", default="Add note")`, imported from `plugin.sdk.plugin`. It does not work in `Annotated[str, tr(...)]` |
| `plugin.toml` surface title | `title = { "$i18n" = "panel.title", default = "Quick Notes" }` |
| Text that Python builds itself | `self.i18n.t("panel.count", locale="ja", count=3)`. Python does not know the viewer's language: without `locale=` you get the plugin's default language |

A key is looked up in this order: the user's language (`pt-BR`), its base (`pt`), `zh-CN` for Chinese variants only, the plugin's default language, `en`, the fallback text, the key itself.

Each file maps keys to texts in one level; nested objects are not read. A file over 512 KiB or with broken JSON is ignored. If your folder is not `i18n` or your base language is not `en`, set `locales_dir` and `default_locale` in [`[plugin.i18n]`](./plugin-toml#plugin-i18n).

When the user changes the language, an open TSX panel keeps the old one until the user clicks **Apply language and reload panel**.

**A whole file per language.** A panel or guide can also have translated copies next to it, named `<name>.<language>.<extension>`:

| File | Who sees it |
|------|-------------|
| `docs/quickstart.md` | Simplified Chinese users, and everyone who has no better file |
| `docs/quickstart.en.md` | English users, and every other language without its own file |
| `docs/quickstart.ja.md` | Japanese users |

Here the file without a language is the **Simplified Chinese** one, unlike in `i18n/`. `quickstart.zh-CN.md` is never shown to Simplified Chinese users. If you write only one file, everyone sees it.

## Markdown guides

```toml
[[plugin.ui.guide]]
id = "quickstart"
title = "Quickstart"
entry = "docs/quickstart.md"
```

The guide can use `#`, `##` and `###` headings, paragraphs, flat `-` lists, `>` quotes, fenced code blocks, inline code, and `http` / `https` links. Nested lists become flat. Everything else appears as plain text: bold, italics, numbered lists, tables, images, deeper headings, relative links, HTML.

The surface title is shown above the text, so do not repeat it as a `#` heading. Each line in the file becomes its own paragraph. For anything richer, use a `.tsx` file as the guide.

## What the sandbox blocks

TSX panels and guides run in a closed frame without access to the N.E.K.O page.

| Does not work | Use instead |
|---------------|-------------|
| `localStorage`, `sessionStorage` (they raise an error) | `useLocalState` for the view, Python and [storage](./storage) for data |
| `alert()`, `confirm()`, `prompt()`, popups | `useToast()`, `useConfirm()`, `confirm` on the action |
| `fetch()` to N.E.K.O | `props.api` |
| In TSX: a form that sends itself (`action`, `form.submit()`) | `onSubmit` on the form, then `props.api` |
| In TSX: links (`<a>`) and `window.open()` to a website | `FileDownload` with `href`. It opens the address in the user's browser |

The form rule covers the panel's own forms. A website you embed in the panel is exempt: its forms still submit.

Keep keys, secrets and network requests in Python.

## Check your panel

`uv run neko-plugin check quick_notes` checks the manifest and that the entry files exist. It does not read the TSX.

The TSX check finds type errors, wrong props and bad imports. It needs a source checkout with your plugin inside it, Node.js 22.12+ or 24+, and Python 3.11+. Run it from the repository root:

```bash
npm ci
npm run check-hosted-tsx --workspace=frontend/plugin-manager -- plugin/plugins/quick_notes
```

`npm ci` is needed once. Without a checkout, open the panel: it reports syntax and import errors itself.

## Complete examples

- [MCP Adapter panel](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/plugins/mcp_adapter/ui/panel.tsx): tables, forms, JSON import, toasts, confirmation.
- [LifeKit panel](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/plugins/lifekit/ui/panel.tsx): settings form, saved locations.
