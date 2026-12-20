# Hosted UI Authoring

For adding or changing a panel, a guide, or a docs page of a plugin. Component
signatures are in `hosted-ui-api.md`.

Full pages: [Hosted UI](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/hosted-ui.md),
[Static pages and local web service](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/docs/plugins/static-ui.md).

## Choose a Mode

| Mode | Use |
|---|---|
| `hosted-tsx` | default for dashboards, tables, forms, buttons |
| `markdown` | read-only text. Only `#` to `###`, paragraphs, bullet lists, block quotes, code blocks, inline code, and http(s) links; no bold, tables, or images |
| `static` | an own HTML page under `static/`, with `static/index.html` |
| `service` | a page served by the plugin's own web app; panels only, needs `[plugin.service] enabled = true` |

A few plain settings need no panel: the app draws a form for the tables in
`config.example.toml` (`core-plugin-contract.md`, Manifest).

## plugin.toml

```toml
[plugin.ui]
enabled = true

[[plugin.ui.panel]]
id = "main"
title = { "$i18n" = "panel.title", default = "My Plugin" }
entry = "ui/panel.tsx"
context = "dashboard"
permissions = ["state:read", "action:call"]

[[plugin.ui.guide]]
id = "quickstart"
title = "Quickstart"
entry = "docs/quickstart.md"
```

- The mode follows the suffix of `entry`. Only `service` must be written out.
- `context` names the `@ui.context` that fills `props.state`. It defaults to the
  surface id.
- Without `permissions`, a panel gets `state:read`, `config:read`, and
  `action:call`; a guide or docs page gets `state:read`. A written list replaces
  the default. Leave `config:read` out unless you need it: it gives the page the
  plugin's whole configuration, secrets included. `document:parse` allows
  `props.api.parseDocument`.
- `entry` must exist inside `<plugin_dir>`, or the surface is unavailable.
- Translations of a `.md` or `.tsx` file sit next to it:
  `quickstart.en.md`, `quickstart.ja.md`. The file **without** a language is the
  Simplified Chinese one; `quickstart.zh-CN.md` does not replace it. Ship at
  least the plain file and the `.en` file. Other languages fall back to `.en`.

A plugin with a Hosted UI panel is never put on standby.

## Python Side

```python
from plugin.sdk.plugin import NekoPluginBase, Ok, neko_plugin, plugin_entry, tr, ui


@neko_plugin
class MyPlugin(NekoPluginBase):
    @ui.context(id="dashboard")
    async def dashboard(self):
        return {"items": [{"id": "demo", "status": "ready"}]}

    @ui.action(label=tr("actions.refresh.label", default="Refresh"), tone="primary")
    @plugin_entry(
        id="refresh_item",
        name=tr("entries.refresh.name", default="Refresh item"),
        description=tr("entries.refresh.description", default="Refresh one item."),
        timeout=20,
    )
    async def refresh_item(self, item_id: str, **_):
        return Ok({"message": f"Refreshed {item_id}"})
```

- `@ui.context` returns a dict, a list, or a Pydantic model, within about 4 s.
  If it fails, `props.state` is `{}`, the actions still work, and
  `props.warnings` says `ui_context_failed`.
- A panel can call only entries that have `@ui.action`. They are then callable
  from every panel and card of the plugin.
- `@ui.context` works only on the main class, `@ui.action` also on routers.
- The Agent can use such an entry too. To keep it for the panel, add
  `metadata={"agent_hidden": True}` to `@plugin_entry`.
- The plugin must be running. While it is off, `props.state` is `{}` and
  `props.actions` does not hold your entries: the panel must handle that.

## TSX Side

```tsx
import { ActionButton, Card, DataTable, Page } from "@neko/plugin-ui"
import type { PluginSurfaceProps } from "@neko/plugin-ui"

type State = { items?: { id: string; status: string }[] }

export default function Panel(props: PluginSurfaceProps<State>) {
  const { actions, state, t } = props
  const refresh = actions.find((action) => action.id === "refresh_item")

  return (
    <Page title={t("panel.title", { defaultValue: "My Plugin" })}>
      <Card title={t("panel.items", { defaultValue: "Items" })}>
        <DataTable
          data={state.items || []}
          rowKey="id"
          columns={[
            { key: "id", label: t("fields.itemId", { defaultValue: "Item" }) },
            { key: "status", label: t("fields.status", { defaultValue: "Status" }) },
          ]}
        />
        {refresh ? <ActionButton action={refresh} values={{ item_id: "demo" }} /> : null}
      </Card>
    </Page>
  )
}
```

- Export one default function component. Keep logic and secrets in Python.
- This is not React: use the hooks of `@neko/plugin-ui`. `onChange` of `Input`,
  `Select`, and the other controls gets the value, not an event.
- Prefer `ActionButton` and `ActionForm`. They ask when the action has
  `confirm`, and they reload `props.state` afterwards. They wait at most 315 s.
- `await props.api.call("<id>", args)` does neither. Ask first with
  `useConfirm()`, then call `props.api.refresh()`. It resolves to
  `{ plugin_id, action_id, result }`; the value from `Ok(...)` is in `result`.
- For a slow action, return quickly and show progress through the context.

### Several files

Relative imports of `.tsx`, `.ts`, `.jsx`, and `.js` files inside the plugin
work, up to 512 files and 4 MiB. Not allowed: npm packages, CSS or image
imports, dynamic `import()`, import cycles (use `import type` for types), JSX in
a `.ts` file, `export namespace`, `export const { a } = obj`,
`export const a = 1, b = 2`, `import x = require(...)`, and top-level names
`require`, `exports`, or `module`. The panel shows the mistake as
`file:line:column`.

## What the Sandbox Blocks

TSX and Markdown run in an iframe without an origin:

- `localStorage` and `sessionStorage` throw. Use `useLocalState` for the UI and
  Python for everything that must last.
- `window.alert`, `confirm`, `prompt`, and popups do nothing.
- `fetch` to N.E.K.O fails. Use `props.api`.
- In TSX, a form runs its `onSubmit` and nothing else: `action` and
  `form.submit()` send nothing. Call `props.api` in `onSubmit`. A website embedded
  in the panel is exempt: its own forms still submit.

## Validation

`neko-plugin check` looks only at the manifest and whether the files exist. The
panel reads TSX and Markdown from disk each time it opens, so after an edit it is
enough to reopen it. Changes to Python need a reload of the plugin. Without a
checkout, ask the user to open the panel and to report the warnings it shows.

### Compile check [checkout only]

Needs a N.E.K.O source checkout with the frontend dependencies installed. The
plugin must be inside that checkout.

```bash
cd frontend/plugin-manager
npm run check-hosted-tsx -- plugin/plugins/<plugin_id>
```
