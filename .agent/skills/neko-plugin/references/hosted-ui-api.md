# Hosted UI API

The public API of `@neko/plugin-ui` for Hosted TSX. Source of truth:
[index.d.ts](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/plugin/sdk/hosted-ui/index.d.ts).
A name that is not listed there does not exist: do not guess props from React or
other UI kits. Guide:
[Hosted UI](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/hosted-ui.md).

```tsx
import { Page, Card, Button, useState } from "@neko/plugin-ui"
import type { PluginSurfaceProps, HostedAction } from "@neko/plugin-ui"
```

Every component accepts `CommonProps`: `{ key?, className?, children? }`.

## Surface Props

```ts
type PluginSurfaceProps<State = Record<string, any>> = {
  plugin: Record<string, any>
  host?: { origin?: string }
  surface: Record<string, any>
  state: State                      // returned by @ui.context
  stateSchema?: JsonSchema | null
  actions: HostedAction[]           // entries exposed by @ui.action
  entries: Array<Record<string, any>>
  config: { schema: JsonSchema; value: Record<string, any>; readonly?: boolean }
  warnings: Array<{ path: string; code: string; message: string }>
  locale: string
  t: (source: string, params?: Record<string, any>) => string
  i18n: HostedI18n                  // { locale, default_locale?, messages? }
  api: HostedApi
  useLocalState: <T>(key: string, initialValue: T | (() => T)) => [T, LocalStateSetter<T>]
}
```

The default export receives this object. Without `config:read`, `config` is
an empty read-only placeholder; without `action:call`, `actions` is empty.

## Host Bridge: `HostedApi`

```ts
type HostedApi = {
  call: (actionId: string, args?: Record<string, any>,
         options?: { timeoutMs?: number; signal?: AbortSignal; userInitiated?: boolean }) => Promise<any>
  parseDocument: (file: File, options?: { timeoutMs?: number; signal?: AbortSignal }) => Promise<ParsedHostedDocument>
  refresh: () => Promise<any>
  display: PluginDisplayApi
}
```

- `call`: runs an entry that has `@ui.action`. Needs `action:call` and a running
  plugin. Resolves to `{ plugin_id, action_id, result }`: the value from
  `Ok(...)` is in `result`. It does not refresh `props.state`.
  - Waits `timeoutMs` (default 315 s) or the entry's own timeout, whichever ends
    first. At the limit the running entry is cancelled.
  - Rejects with an `Error`. An answer of the server has `message`, `code`,
    and `status`: `PLUGIN_NOT_RUNNING` (409), `PLUGIN_UI_ACTION_FORBIDDEN` (403: no
    `action:call`, or no `@ui.action` entry of that name), and
    `PLUGIN_UI_ACTION_FAILED` (500: the entry raised or returned `Err`;
    `message` is its text). When `timeoutMs` is over, or after your own
    `signal`, there is no `code` and no `status`: `message` is `Hosted surface
    request timed out`, or `name` is `AbortError`.
  - After an `await`, pass `userInitiated: true` for a call the user started.
- `parseDocument`: text of a PDF or DOCX the user chose (`name`, `sourceType`,
  `mime`, `originalSize`, `chars`, `encoding`, `truncated`, `content`, `meta?`).
  Needs `document:parse`. N.E.K.O asks the user before the upload.
  - Call it directly in the change, click, or drop handler, for every file at
    once. Or call it once right after an accepted `useConfirm()`; that covers
    one file. Later calls are rejected.
  - Limits: 16 MiB per file, 32,000 characters and 40 PDF pages of text
    (`truncated` is then true), 20 files per panel at a time. Time in the dialog
    counts toward `timeoutMs` (default 30 s).
  - `code` of an error: `document_parse_permission_denied`,
    `document_parse_busy`, `document_parse_timeout`, `document_too_large`,
    `unsupported_document`, or one of the parser's own. A call you abort through
    `signal` rejects with `name === "AbortError"` and no `code`.
- `refresh`: reloads `@ui.context` and renders again.
- `display`: `getState()`, `requestMode("focus" | "fullscreen")`, `exit()`,
  `onStateChange(listener)` (returns an unsubscribe function). A request
  resolves to `{ status, state, reason? }` with `status` `applied`, `declined`,
  `unsupported`, `cancelled`, `busy`, or `failed`. In focus mode Escape leaves
  focus, unless your own handler calls `event.preventDefault()`; `Modal` does.

## Shared Types

```ts
type Tone = "primary" | "success" | "warning" | "danger" | "info" | "default"
type JsonSchema = { type?; title?; description?; default?; enum?; properties?; items?; required? }
type HostedAction = { id: string; entry_id?; label?; description?; input_schema?: JsonSchema;
                      icon?; tone?: Tone; group?; order?; confirm?: boolean | string; refresh_context?: boolean }
type UiOption = string | { value: any; label?: any; title?: any; disabled?: boolean }
type DataTableColumn<T> = string | { key: keyof T | string; label?: any; render?: (row: T, index: number) => any }
```

Also exported: `HostedI18n`, `RefObject`, `StateSetter`, `LocalStateSetter`,
`ElementSize`, `ClipboardState`, `AsyncState`, `FormState`, `FormErrors`,
`FormTouched`, `ToastOptions`, `ToastApi`, `ToastPromiseMessages`,
`UploadedFileInfo`, `ArtifactType`, `ArtifactView`, `ArtifactLike`,
`NormalizedArtifact`, `PluginDisplay*`, `ParsedHostedDocument`,
`CommonProps`. Import them with `import type`.

## Layout

- `Page({ title?, subtitle? })`, `Card({ title? })`, `Section`, `Heading({ as? })` (default `h2`), `Divider()`
- `Container({ maxWidth?, width?, padding? })`
- `Stack({ gap? })` (vertical), `Inline({ gap?, align?, justify?, wrap? })` (horizontal)
- `Grid({ cols?, gap? })` (`cols` defaults to 2), `Columns({ cols? | columns?, minWidth? | minColumnWidth?, gap?, fluid? })`
- `Split({ ratio?, template?, direction?, gap?, align? })`
- `ScrollArea({ height?, maxHeight?, minHeight?, padding?, axis?, autoScroll?, deps?, scrollBehavior? })`
- `Toolbar`, `ToolbarGroup`, `Accordion({ id?, title? | label?, open? })`, `Tooltip({ content? | label? | title?, placement? })`
- `Tabs({ id?, activeId?, items?, onChange? })`: `items` are `{ id?, label?, title?, content? }`; the active tab persists via `useLocalState("tabs:<id>")`; with `children`, children are the panel content.

## Text and Status

- `Text`, `TextBlock({ text? | value? })`, `CodeBlock`, `Tip`, `Warning`, `Steps`, `Step({ index?, title? })`
- `Markdown({ source? | text? })`: styled preformatted text; it does **not** parse Markdown into HTML.
- `StatusBadge({ tone?, status?, label? })`, `StatCard({ label?, value? })`
- `KeyValue({ data?, items? })` (`items`: `{ key?, label?, value? }`)
- `Progress({ label?, value?, indeterminate? })` (value clamped to 0-100)
- `Alert({ tone?, message? })`, `InlineError({ title?, message?, error?, details? })`, `EmptyState({ title?, description? })`
- `JsonView({ data? | value? })`, `LogViewer({ text? | value?, autoScroll?, deps?, scrollBehavior? })`, `JsonEditorLite({ value? | data?, mode?, onChange? })`

## Data

- `DataTable<T>({ data?, columns?, rowKey?, selectedKey?, emptyText?, maxRows?, onSelect? })`: columns default to the first row's keys; boolean cells render as `StatusBadge`; `render(row, index)` customizes a cell; `onSelect(row, index)` on click.
- `List<T>({ items?, render? })`: with `children`, renders them directly.
- `Gallery<T>({ items?, columns? | cols?, emptyText?, onSelect? })`

## Media and Artifacts

- Upload: `ImageUpload`, `AudioUpload`, `VideoUpload` (`{ value?, label?, placeholder?, accept?, maxBytes?, compact?, variant?, onChange?(artifact), onError? }`; `ImageUpload` also `alt?`). They hand you an `ArtifactLike`; send it to Python with an action.
- Show: `ImagePreview`, `AudioPlayer`, `VideoPlayer` (`{ artifact? | src? | value?, label?, caption?, emptyText? }` plus `alt?` / `controls?`, `preload?`, `poster?`)
- `FileDownload({ href? | url? | dataUrl? | path?, filename?, label?, copiedLabel?, tone?, target?, openExternal? })`
- `ArtifactRenderer({ artifact? | item? | value?, render? })`, `ArtifactCard({ ..., label?, renderArtifact? })`, `ArtifactList({ items?, layout?, empty?, emptyText?, cardClassName?, renderArtifact? })`
- Helpers: `normalizeArtifact(value)`, `detectArtifactType(value)` (`image`, `audio`, `video`, `text`, `json`, `file`, `unknown`)

## Forms and Controls

- `Form({ onSubmit? })` (prevents the default submit), `FormSection({ title?, description? })`, `FormActions({ align? })`
- `Field({ label?, help?, error?, required? })`
- `Input({ type?, value?, placeholder?, min?, max?, step?, invalid?, error?, disabled?, onChange?(string) })`, `PasswordInput`, `Textarea` (same shape, string values)
- `NumberInput({ value?, min?, max?, step?, onChange?(number | string), ... })`, `Slider({ value?, min?, max?, step?, showValue?, onChange?(number) })`
- `Select({ value?, options?: UiOption[], onChange? })`, `RadioGroup({ name?, value?, options?, onChange? })`, `SegmentedControl({ value?, options?, onChange? })`
- `Switch({ checked?, label?, onChange?(boolean) })`, `Checkbox({ checked? | value?, label?, onChange?(boolean) })`, `CheckboxGroup({ value?: any[], options?, onChange?(any[]) })`

Inputs keep IME composition state. All controls take `disabled?`; text
controls also `invalid?` and `error?`.

## Buttons and Actions

- `Button({ tone?, variant?, type?, disabled?, onClick? })` (`variant` aliases `tone`), `ButtonGroup`
- `ActionButton({ action? | actionId?, label?, tone?, values? | args?, refresh?, confirm?, onResult?, onError? })`: calls an action; when the `confirm` prop or the passed `action` object's `confirm` is set, the host opens a confirmation dialog before running the action (with only `actionId`, the button does not look up the action's `@ui.action(confirm=...)`, so pass `action={...}` from the context or set `confirm` explicitly); refreshes context unless `refresh === false` or the passed `action` object has `refresh_context: false` (again not looked up from `actionId`: pass the action object or set `refresh={false}`); `onResult` runs only after that refresh succeeds.
- `ActionForm({ action?, submitLabel?, successMessage?, onResult?, onError? })`: a form built from `action.input_schema` (enum → `Select`, boolean → `Switch`, object/array → `Textarea`, else `Input`) with shallow required/type/enum checks.
- `RefreshButton({ label?, tone?, onRefresh?, onError? })`: calls `api.refresh()`.
- `AsyncBlock<T>({ load, deps?, fallback?, loadingText?, error?, errorTitle? })`: small UI-local async reads; primary state belongs in `@ui.context`.

## Dialogs and Feedback

- `Modal({ open?, title?, footer?, closeOnBackdrop?, closeOnEscape?, lockScroll?, size?, onClose? })`
- `ConfirmDialog({ open?, title?, message?, tone?, confirmLabel?, cancelLabel?, closeOnBackdrop?, onConfirm?, onCancel? })`
- `ErrorBoundary({ fallback?, title? })`: `fallback` is a node or `(error, reset) => node`.
- `showToast(message, options? | tone)` returns a dismiss function; `showToast.promise(promise, messages?, options?)`.
- `useToast()`: `{ show, info, success, warning, error, promise }`.
- `useConfirm()`: `await confirm("text" | { title?, message?, tone?, confirmLabel?, cancelLabel? })` → `boolean`.

## Hooks

Implemented by the hosted runtime, not React.

- `useState`, `useReducer`, `useEffect`, `useMemo`, `useCallback`, `useRef`
- `useLayoutEffect`: same timing as `useEffect`; do not rely on pre-paint.
- `useLocalState(key, initial)`: state kept across context refreshes while the iframe lives.
- `useDebounce(value, delay?)`, `useDebouncedState(initial, delay?)` → `[value, setValue, debounced]`
- `useAsync(loader, deps?)` → `{ loading, error, data, reload }`
- `useForm(initialValues, { validate? }?)` → `values`, `setValues`, `setField`, `field(name)` (`{ value, onChange, onBlur, error, touched }`), `checkbox(name)`, `reset`, `touched`, `errors`, `setError`, `clearError`, `dirty`, `submitCount`, `validate`, `handleSubmit(onValid, onInvalid?)`
- `useElementSize(ref)` → `{ width, height }`; `useScrollIntoView(ref, defaults?)`; `useScrollToBottom(ref, deps?, { enabled?, behavior? }?)`
- `useClipboard()` → `{ write, read, copied, error }`
- `useI18n()` → `{ t, locale }`

## Low-Level Runtime

`h(type, props, ...children)`, `Fragment`, `render(vnode, container)`. JSX
compiles to `h(...)`; plugin code rarely calls these.
