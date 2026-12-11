// @vitest-environment happy-dom
/// <reference types="node" />

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent } from '@testing-library/dom'
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { buildHostedTsxDocument, type HostedTsxErrorLabels } from './tsxRuntime'
import {
  assertHostedExportContract,
  assertHostedImportContract,
  assertHostedReservedBindings,
  findHostedRelativeImportSpecifiers,
} from './hostedTsxModule.mjs'
import type { PluginUiContext, PluginUiSurface } from '@/types/api'

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../../../../..')

function extractScript(documentText: string) {
  const match = documentText.match(/<script>\n([\s\S]*)\n  <\/script>/)
  if (!match) throw new Error('script not found')
  return match[1]!
}

async function flushMicrotasks() {
  await Promise.resolve()
  await Promise.resolve()
}

function baseSurface(): PluginUiSurface {
  return {
    id: 'main',
    kind: 'panel',
    mode: 'hosted-tsx',
    entry: 'ui/panel.tsx',
  }
}

function baseContext(): PluginUiContext {
  return {
    plugin_id: 'demo',
    kind: 'panel',
    surface_id: 'main',
    plugin: {
      id: 'demo',
      name: 'Demo',
      description: '',
      version: '0.1.0',
    },
    surface: baseSurface(),
    state: {},
    actions: [],
    entries: [],
    config: {
      schema: { type: 'object', properties: {} },
      value: {},
      readonly: true,
    },
    warnings: [],
    i18n: {
      locale: 'en',
      default_locale: 'en',
      messages: {
        en: {
          title: 'Title {name}',
        },
      },
    },
  }
}

function mcpContext(): PluginUiContext {
  const en = JSON.parse(readFileSync(resolve(repoRoot, 'plugin/plugins/mcp_adapter/i18n/en.json'), 'utf8'))
  return {
    ...baseContext(),
    plugin_id: 'mcp_adapter',
    plugin: {
      id: 'mcp_adapter',
      name: 'MCP Adapter',
      description: '',
      version: '0.1.0',
    },
    state: {
      connected_servers: 0,
      total_servers: 1,
      total_tools: 2,
      servers: [
        {
          name: 'alpha',
          transport: 'stdio',
          connected: false,
          tools_count: 2,
          error: null,
          tools: [
            { name: 'read_file', description: 'Read file' },
            { name: 'write_file', description: 'Write file' },
          ],
        },
      ],
    },
    actions: [
      {
        id: 'add_server',
        entry_id: 'add_server',
        label: 'Add Server',
        tone: 'success',
        input_schema: { type: 'object', properties: {} },
      },
      {
        id: 'connect_server',
        entry_id: 'connect_server',
        label: 'Connect',
        tone: 'primary',
      },
      {
        id: 'disconnect_server',
        entry_id: 'disconnect_server',
        label: 'Disconnect',
        tone: 'warning',
      },
      {
        id: 'remove_servers',
        entry_id: 'remove_servers',
        label: 'Remove Server',
        tone: 'danger',
        confirm: 'Remove these MCP Servers?',
      },
    ],
    i18n: {
      locale: 'en',
      default_locale: 'en',
      messages: {
        en,
      },
    },
  }
}

function executeHostedDocument(
  source: string,
  context: PluginUiContext = baseContext(),
  refreshContext: PluginUiContext = context,
  dependencies: Array<{ path: string; source: string }> = [],
  errorLabels?: HostedTsxErrorLabels,
  sourcePath?: string,
) {
  const messages: any[] = []
  document.documentElement.innerHTML = '<head></head><body><main id="root"></main></body>'
  window.confirm = vi.fn(() => true)
  Object.defineProperty(window, 'parent', {
    value: {
      postMessage(message: any) {
        messages.push(message)
        if (message?.type === 'neko-hosted-surface-request') {
          window.dispatchEvent(new MessageEvent('message', {
            data: {
              type: 'neko-hosted-surface-response',
              requestId: message.requestId,
              ok: true,
              result: message.method === 'refresh' ? refreshContext : { ok: true },
            },
          }))
        }
      },
    },
    configurable: true,
  })

  const html = buildHostedTsxDocument({
    source,
    sourcePath,
    dependencies,
    pluginId: 'demo',
    surface: baseSurface(),
    context,
    locale: 'en',
    errorLabels,
  })

  new Function(extractScript(html)).call(window)
  return {
    root: document.getElementById('root')!,
    messages,
    html,
  }
}

describe('hosted TSX document runtime', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it('renders an online-compiled TSX component with hooks and i18n', async () => {
    const { root } = executeHostedDocument(`
      export default function Panel(props) {
        const [name, setName] = props.useLocalState("name", "")
        return (
          <section>
            <h1>{props.t("title", { name: name || "Neko" })}</h1>
            <input id="name" value={name} onInput={(event) => setName(event.target.value)} />
          </section>
        )
      }
    `)

    expect(root.querySelector('h1')?.textContent).toBe('Title Neko')
    const input = root.querySelector<HTMLInputElement>('#name')!
    input.focus()
    input.value = 'Mika'
    fireEvent.input(input)
    await flushMicrotasks()

    expect(root.querySelector('#name')).toBe(input)
    expect(document.activeElement).toBe(input)
    expect(root.querySelector('h1')?.textContent).toBe('Title Mika')
  })

  it('forwards hosted console messages to the parent frame', () => {
    const { messages } = executeHostedDocument(`
      export default function Panel() {
        console.log("hello from hosted", { ok: true })
        return <div>ready</div>
      }
    `)

    const consoleMessage = messages.find((message) => message.type === 'neko-hosted-surface-console')
    expect(consoleMessage?.payload?.level).toBe('log')
    expect(consoleMessage?.payload?.args).toEqual(['hello from hosted', { ok: true }])
    expect(consoleMessage?.payload?.surface?.surface).toBe('panel:main')
  })

  it('strips multiline and side-effect UI kit imports before executing TSX', () => {
    const { root } = executeHostedDocument(`
      import {
        Page,
        Text,
      } from "@neko/plugin-ui"
      import "@neko/plugin-ui"

      export default function Panel() {
        return <Page title="Imported"><Text>ok</Text></Page>
      }
    `)

    expect(root.textContent).toContain('Imported')
    expect(root.textContent).toContain('ok')
  })

  it('rewrites UI kit aliases and namespaces inside hosted dependencies', () => {
    const { root } = executeHostedDocument(`
      import { label } from "./helper"

      export default function Panel() {
        return <strong>{label}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/helper.tsx',
      source: `
        import { Button as UiButton } from "@neko/plugin-ui"
        import * as UI from "@neko/plugin-ui"

        export const label = typeof UiButton + "-" + typeof UI.Page
      `,
    }])

    expect(root.querySelector('strong')?.textContent).toBe('function-function')
  })

  it('inlines same-plugin relative TSX dependencies before executing', () => {
    const { root } = executeHostedDocument(`
      import { decorate, label } from "./shared"

      export default function Panel() {
        return <strong>{decorate(label)}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/shared.ts',
      source: `
        import type { PluginSurfaceProps } from "@neko/plugin-ui"

        export const label = "shared"
        export function decorate(value: string) {
          return value + " helper"
        }
      `,
    }])

    expect(root.querySelector('strong')?.textContent).toBe('shared helper')
  })

  it('does not resolve type-only relative imports at runtime', () => {
    const { root } = executeHostedDocument(`
      import type { Label } from "./types"

      export default function Panel() {
        const label = "ok" as Label
        return <strong>{label}</strong>
      }
    `)

    expect(root.querySelector('strong')?.textContent).toBe('ok')
  })

  it('does not resolve named type-only relative imports at runtime', () => {
    const { root } = executeHostedDocument(`
      import { type Label } from "./types"

      export default function Panel() {
        const label = "ok" as Label
        return <strong>{label}</strong>
      }
    `)

    expect(root.querySelector('strong')?.textContent).toBe('ok')
  })

  it('preserves runtime import bindings named type', () => {
    const { root } = executeHostedDocument(`
      import { type as kind } from "./helper"

      export default function Panel() {
        return <strong>{kind}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/helper.ts',
      source: 'export const type = "value-binding"',
    }])

    expect(root.querySelector('strong')?.textContent).toBe('value-binding')
  })

  it('still resolves relative imports with mixed runtime and type bindings', () => {
    const { root } = executeHostedDocument(`
      import { type Label, label } from "./types"

      export default function Panel() {
        return <strong>{label as Label}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/types.ts',
      source: `
        export type Label = string
        export const label = "mixed"
      `,
    }])

    expect(root.querySelector('strong')?.textContent).toBe('mixed')
  })

  it('ignores commented and template import text while rewriting hosted TSX', () => {
    const { root } = executeHostedDocument(`
      /*
      import { ghost } from "./missing-comment"
      */
      const sample = \`
      export { ghost } from "./missing-template"
      \`
      import { label } from "./shared"

      export default function Panel() {
        return <strong>{label + sample.includes('ghost')}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/shared.ts',
      source: `
        /*
        export { ghost } from "./missing-reexport"
        */
        const sample = \`
        import { ghost } from "./missing-dependency-template"
        \`
        export const label = "shared"
        export const used = sample.length
      `,
    }])

    expect(root.querySelector('strong')?.textContent).toBe('sharedtrue')
  })

  it('ignores commented and template export text while collecting dependency exports', () => {
    const { root } = executeHostedDocument(`
      import { label } from "./shared"

      export default function Panel() {
        return <strong>{label}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/shared.ts',
      source: `
        /*
        export const ghost = "bad"
        */
        const sample = \`
        export const phantom = "bad"
        \`
        export const label = "shared" + sample.includes("phantom")
      `,
    }])

    expect(root.querySelector('strong')?.textContent).toBe('sharedtrue')
  })

  it('keeps JSX text that looks like hosted imports', () => {
    const { root } = executeHostedDocument(`
      export default function Panel() {
        return <pre>
import ghost from "./missing"
</pre>
      }
    `)

    expect(root.querySelector('pre')?.textContent).toContain('import ghost from "./missing"')
  })

  it('prefers TSX over TS for extensionless hosted imports at runtime', () => {
    const { root } = executeHostedDocument(`
      import { label } from "./shared"

      export default function Panel() {
        return <strong>{label}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/shared.ts',
      source: 'export const label = "ts"',
    }, {
      path: 'ui/shared.tsx',
      source: 'export const label = "tsx"',
    }])

    expect(root.querySelector('strong')?.textContent).toBe('tsx')
  })

  it('resolves dotted basename hosted imports at runtime', () => {
    const { root } = executeHostedDocument(`
      import { label } from "./theme.dark"

      export default function Panel() {
        return <strong>{label}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/theme.dark.ts',
      source: 'export const label = "dark-theme"',
    }])

    expect(root.querySelector('strong')?.textContent).toBe('dark-theme')
  })

  it('orders multi-level hosted dependencies before dependents', () => {
    const { root } = executeHostedDocument(`
      import { value } from "./a"

      export default function Panel() {
        return <strong>{value}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/a.tsx',
      source: `
        import { value as child } from "./b"
        export const value = child + "A"
      `,
    }, {
      path: 'ui/b.tsx',
      source: `
        import { value as child } from "./c"
        export const value = child + "B"
      `,
    }, {
      path: 'ui/c.tsx',
      source: 'export const value = "C"',
    }])

    expect(root.querySelector('strong')?.textContent).toBe('CBA')
  })

  it('stops semicolon-less exported declarations before trailing line comments', () => {
    const { root } = executeHostedDocument(`
      import { first, second } from "./comments"

      export default function Panel() {
        return <strong>{first + second}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/comments.ts',
      source: `
        export const first = "A" // trailing note
        export const second = "B"
      `,
    }])

    expect(root.querySelector('strong')?.textContent).toBe('AB')
  })

  it('links exports that share a line after a semicolon', () => {
    const { root } = executeHostedDocument(`
      import { first, second } from "./inline"

      export default function Panel() {
        return <strong>{first + second}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/inline.ts',
      source: 'export const first = "A"; export const second = "B"\n',
    }])

    expect(root.querySelector('strong')?.textContent).toBe('AB')
  })

  it('treats fully inline type-only named imports as erased', () => {
    const { root } = executeHostedDocument(`
      import { type Foo } from "./types"

      export default function Panel() {
        const value: Foo = "ok"
        return <strong>{value}</strong>
      }
    `, baseContext(), baseContext(), [])

    expect(root.querySelector('strong')?.textContent).toBe('ok')
  })

  it('runs empty named imports for their side effects', () => {
    const { root } = executeHostedDocument(`
      import {} from "./setup"

      export default function Panel() {
        return <strong>{String((window as any).__nekoEmptyImportRan)}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/setup.ts',
      source: '(window as any).__nekoEmptyImportRan = "ran"\n',
    }])

    expect(root.querySelector('strong')?.textContent).toBe('ran')
  })

  it('skips regex literals with braces so later exports still link', () => {
    const { root } = executeHostedDocument(`
      import { pattern, label } from "./re"

      export default function Panel() {
        return <strong>{pattern.test("{") ? label : "miss"}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/re.ts',
      source: 'export const pattern = /[{]/\nexport const label = "ok"\n',
    }])

    expect(root.querySelector('strong')?.textContent).toBe('ok')
  })

  it('trims spaced default plus named hosted imports before executing', () => {
    const { root } = executeHostedDocument(`
      import { label } from "./consumer"

      export default function Panel() {
        return <strong>{label}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/consumer.ts',
      source: `
        import fallback, { suffix } from "./helper"
        export const label = fallback + "-" + suffix
      `,
    }, {
      path: 'ui/helper.ts',
      source: `
        export default "default"
        export const suffix = "named"
      `,
    }])

    expect(root.querySelector('strong')?.textContent).toBe('default-named')
  })

  it('rewrites default plus namespace hosted imports before executing', () => {
    const { root } = executeHostedDocument(`
      import { label } from "./consumer"

      export default function Panel() {
        return <strong>{label}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/consumer.ts',
      source: `
        import fallback, * as helper from "./helper"
        export const label = fallback + "-" + helper.suffix
      `,
    }, {
      path: 'ui/helper.ts',
      source: `
        export default "default"
        export const suffix = "namespace"
      `,
    }])

    expect(root.querySelector('strong')?.textContent).toBe('default-namespace')
  })

  it('rejects missing hosted dependency imports', () => {
    expect(() => executeHostedDocument(`
      import { label } from "./missing"

      export default function Panel() {
        return <strong>{label}</strong>
      }
    `)).toThrow(/Missing hosted TSX dependency: \.\/missing \(from ui\/panel\.tsx:2:29\); no \.tsx\/\.ts\/\.jsx\/\.js file or index file at 'ui\/missing'/)
  })

  it('ignores extra dependency files the backend over-collects but nothing imports', () => {
    // The backend sends every existing relative file it finds mentioned
    // (including in comments); only real imports are linked, so a broken
    // unused file must not fail the surface.
    const { root } = executeHostedDocument(`
      // see also: import { old } from "./legacy"
      import { label } from "./label"
      export default function Panel() { return <strong id="extra">{label}</strong> }
    `, baseContext(), baseContext(), [
      { path: 'ui/label.ts', source: 'export const label = "used"' },
      { path: 'ui/legacy.ts', source: 'this is not valid TypeScript (' },
    ])
    expect(root.querySelector('#extra')?.textContent).toBe('used')
  })

  it('rejects duplicate normalized hosted dependency paths', () => {
    expect(() => executeHostedDocument(`
      import { label } from "./helper"

      export default function Panel() {
        return <strong>{label}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/helper.ts',
      source: 'export const label = "first"',
    }, {
      path: './ui/helper.ts',
      source: 'export const label = "second"',
    }])).toThrow(/Duplicate hosted TSX dependency path: ui\/helper\.ts/)
  })

  it('rejects hosted imports that escape the plugin UI root', () => {
    expect(() => executeHostedDocument(`
      import { label } from "../../escape"

      export default function Panel() {
        return <strong>{label}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'escape.tsx',
      source: 'export const label = "escape"',
    }])).toThrow(/escapes root/)
  })

  it('rejects circular hosted TSX dependencies with the cycle path', () => {
    expect(() => executeHostedDocument(`
      import { value } from "./a"

      export default function Panel() {
        return <strong>{value}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/a.tsx',
      source: `
        import { value as child } from "./b"
        export const value = child + "A"
      `,
    }, {
      path: 'ui/b.tsx',
      source: `
        import { value as child } from "./a"
        export const value = child + "B"
      `,
    }])).toThrow(/Circular hosted TSX dependency: ui\/a\.tsx -> ui\/b\.tsx -> ui\/a\.tsx \(closed by the import at ui\/b\.tsx:2:40\)/)
  })

  it('bridges api.call and api.refresh through parent postMessage', async () => {
    const { root, messages } = executeHostedDocument(`
      export default function Panel(props) {
        const [done, setDone] = props.useLocalState("done", "idle")
        return (
          <button id="run" onClick={async () => {
            await props.api.call("do_it", { value: 1 })
            await props.api.refresh()
            setDone("done")
          }}>{done}</button>
        )
      }
    `)

    fireEvent.click(root.querySelector('#run')!)
    await flushMicrotasks()
    await flushMicrotasks()

    expect(messages.some((message) => message.method === 'call' && message.payload?.actionId === 'do_it')).toBe(true)
    expect(messages.some((message) => message.method === 'refresh')).toBe(true)
    expect(root.querySelector('#run')?.textContent).toBe('done')
  })

  it('keeps local input state when api.refresh updates hosted payload', async () => {
    const initialContext = baseContext()
    initialContext.state = { version: 'before' }
    const nextContext = baseContext()
    nextContext.state = { version: 'after' }
    const { root } = executeHostedDocument(`
      export default function Panel(props) {
        const [name, setName] = props.useLocalState("draft", "")
        return (
          <section>
            <output id="version">{props.state.version || "none"}</output>
            <input id="draft" value={name} onInput={(event) => setName(event.target.value)} />
            <button id="refresh" onClick={() => props.api.refresh()}>refresh</button>
          </section>
        )
      }
    `, initialContext, nextContext)

    expect(root.querySelector('#version')?.textContent).toBe('before')
    const input = root.querySelector<HTMLInputElement>('#draft')!
    input.focus()
    input.value = 'keep me'
    fireEvent.input(input)
    await flushMicrotasks()
    fireEvent.click(root.querySelector('#refresh')!)
    await flushMicrotasks()
    await flushMicrotasks()

    expect(root.querySelector('#draft')).toBe(input)
    expect(document.activeElement).toBe(input)
    expect(input.value).toBe('keep me')
    expect(root.querySelector('#version')?.textContent).toBe('after')
  })

  it('renders the real MCP panel fixture without losing form focus during edits', async () => {
    const panelSource = readFileSync(resolve(repoRoot, 'plugin/plugins/mcp_adapter/ui/panel.tsx'), 'utf8')
    const { root, messages } = executeHostedDocument(panelSource, mcpContext())

    expect(root.textContent).toContain('MCP Adapter')
    expect(root.textContent).toContain('read_file')

    const nameInput = root.querySelector<HTMLInputElement>('input[placeholder="my_server"]')!
    nameInput.focus()
    nameInput.value = 'filesystem'
    fireEvent.input(nameInput)
    await flushMicrotasks()

    expect(root.querySelector('input[placeholder="my_server"]')).toBe(nameInput)
    expect(document.activeElement).toBe(nameInput)
    expect(nameInput.value).toBe('filesystem')

    const textarea = Array.from(root.querySelectorAll<HTMLTextAreaElement>('textarea')).find((item) => item.value.includes('mcp-server-example'))!
    textarea.focus()
    textarea.value = '{"mcpServers":{"fs":{"command":"uvx","args":["mcp-server-filesystem"]}}}'
    fireEvent.input(textarea)
    await flushMicrotasks()

    expect(document.activeElement).toBe(textarea)
    expect(textarea.value).toContain('mcpServers')

    fireEvent.click(root.querySelector('button[data-tone="danger"]')!)
    await flushMicrotasks()
    expect(messages.some((message) => message.method === 'call' && message.payload?.actionId === 'remove_servers')).toBe(false)
    const confirmDialog = document.body.querySelector('[role="dialog"]')
    expect(confirmDialog).not.toBeNull()
    fireEvent.click(confirmDialog!.querySelector('button[data-tone="danger"]')!)
    await flushMicrotasks()
    expect(messages.some((message) => message.method === 'call' && message.payload?.actionId === 'remove_servers')).toBe(true)
  })

  it('imports MCP JSON with string boolean enabled="false" without coercing to true', async () => {
    const panelSource = readFileSync(resolve(repoRoot, 'plugin/plugins/mcp_adapter/ui/panel.tsx'), 'utf8')
    const { root, messages } = executeHostedDocument(panelSource, mcpContext())
    const textarea = Array.from(root.querySelectorAll<HTMLTextAreaElement>('textarea')).find((item) => item.value.includes('mcp-server-example'))!
    textarea.value = JSON.stringify({
      mcpServers: {
        disabled_false: { command: 'uvx', args: ['mcp-a'], enabled: 'false', inject_to_chat: 'false' },
        disabled_zero_str: { command: 'uvx', args: ['mcp-b'], enabled: '0' },
        disabled_off: { command: 'uvx', args: ['mcp-c'], enabled: 'off' },
        disabled_zero_num: { command: 'uvx', args: ['mcp-d'], enabled: 0, inject_to_chat: 0 },
        disabled_null: { command: 'uvx', args: ['mcp-e'], enabled: null, inject_to_chat: null },
        enabled_one_num: { command: 'uvx', args: ['mcp-f'], enabled: 1, inject_to_chat: 1 },
      },
    })
    fireEvent.input(textarea)
    await flushMicrotasks()

    const importButton = Array.from(root.querySelectorAll<HTMLButtonElement>('button')).find(
      (btn) => btn.textContent?.includes('Import JSON'),
    )!
    expect(importButton).toBeTruthy()
    fireEvent.click(importButton)
    await flushMicrotasks()
    await flushMicrotasks()

    const addCalls = messages.filter(
      (message) => message.method === 'call' && message.payload?.actionId === 'add_server',
    )
    expect(addCalls).toHaveLength(6)
    expect(addCalls.map((call) => call.payload.args.enabled)).toEqual([false, false, false, false, false, true])
    expect(addCalls[0].payload.args.inject_to_chat).toBe(false)
    expect(addCalls[3].payload.args.inject_to_chat).toBe(false)
    expect(addCalls[4].payload.args.inject_to_chat).toBe(false)
    expect(addCalls[5].payload.args.inject_to_chat).toBe(true)
  })

  it('uses ConfirmDialog instead of blocked window.confirm for single-server removal', async () => {
    const panelSource = readFileSync(resolve(repoRoot, 'plugin/plugins/mcp_adapter/ui/panel.tsx'), 'utf8')
    const { root, messages } = executeHostedDocument(panelSource, mcpContext())
    window.confirm = vi.fn(() => false)

    fireEvent.click(root.querySelector('button[data-tone="danger"]')!)
    await flushMicrotasks()
    expect(window.confirm).not.toHaveBeenCalled()
    expect(messages.some((message) => message.method === 'call' && message.payload?.actionId === 'remove_servers')).toBe(false)

    const cancelBtn = Array.from(document.body.querySelectorAll<HTMLButtonElement>('[role="dialog"] button')).find(
      (btn) => btn.getAttribute('data-tone') !== 'danger',
    )!
    fireEvent.click(cancelBtn)
    await flushMicrotasks()
    expect(document.body.querySelector('[role="dialog"]')).toBeNull()
    expect(messages.some((message) => message.method === 'call' && message.payload?.actionId === 'remove_servers')).toBe(false)

    fireEvent.click(root.querySelector('button[data-tone="danger"]')!)
    await flushMicrotasks()
    fireEvent.click(document.body.querySelector('[role="dialog"] button[data-tone="danger"]')!)
    await flushMicrotasks()
    expect(messages.some((message) => message.method === 'call' && message.payload?.actionId === 'remove_servers' && JSON.stringify(message.payload?.args?.server_names) === JSON.stringify(['alpha']))).toBe(true)
  })

  it('isolates entry-level function/var declarations so local render does not break state re-renders', async () => {
    const { root } = executeHostedDocument(`
      function render(label: string) {
        return <span id="value">{'local:' + label}</span>
      }
      var api = 'shadowed'

      export default function Panel(props) {
        const [count, setCount] = props.useLocalState('count', 0)
        void api
        return <button id="inc" onClick={() => setCount(count + 1)}>{render(String(count))}</button>
      }
    `)

    expect(root.querySelector('#value')?.textContent).toBe('local:0')
    expect((window as any).render).toBe((window as any).NekoUiKit.render)

    fireEvent.click(root.querySelector('#inc')!)
    await flushMicrotasks()

    expect(root.querySelector('#value')?.textContent).toBe('local:1')
  })

  it('renders fatal fallback when the component throws', () => {
    const { root, messages } = executeHostedDocument(`
      export default function Panel() {
        throw new Error("boom")
      }
    `)

    expect(root.textContent).toContain('boom')
    expect(messages.some((message) => message.type === 'neko-hosted-surface-error' && message.payload?.scope === 'component.render')).toBe(true)
  })

  it('prevents case-insensitive script breakout in payload and compiled TSX', () => {
    const context = baseContext()
    context.plugin = { id: 'demo', name: '</SCRIPT><img src=x onerror=alert(1)>', description: '', version: '0.1.0' }
    context.state = { note: '</ScRiPt><!-- -->' }
    context.i18n = {
      locale: 'en',
      default_locale: 'en',
      messages: { en: { title: '</script><svg onload=alert(1)>' } },
    }
    const tsxSource = `
      export default function Panel(props) {
        const marker = "</SCRIPT><script>window.__xss=1</script>";
        return <div id="safe">{props.plugin.name}|{props.state.note}|{props.t("title")}|{marker}</div>
      }
    `
    const html = buildHostedTsxDocument({
      source: tsxSource,
      dependencies: [],
      pluginId: 'demo',
      surface: baseSurface(),
      context,
      locale: 'en\'"><script>',
    })

    const scriptCloseMatches = html.match(/<\/script/gi) || []
    expect(scriptCloseMatches).toHaveLength(1)
    const parsedDoc = new DOMParser().parseFromString(html, 'text/html')
    expect(parsedDoc.querySelectorAll('script')).toHaveLength(1)
    expect(html).toContain('<html lang="en&#39;&quot;&gt;&lt;script&gt;">')

    const { root } = executeHostedDocument(tsxSource, context)
    expect(root.querySelector('#safe')?.textContent).toBe(
      '</SCRIPT><img src=x onerror=alert(1)>|</ScRiPt><!-- -->|</script><svg onload=alert(1)>|</SCRIPT><script>window.__xss=1</script>',
    )
  })

  it('compiles JSX apostrophes, unmatched parens, nested templates, keyword regexes, and leading comments before exports', () => {
    const { root } = executeHostedDocument(`
      const SAMPLE = "export default function Demo() { return null }"
      function LocalBanner() {
        return <p>Don't worry (step 1)</p>
      }
      /* leading comment */ export const entryMeta: Record<string, number> = { a: 1, b: 2 }

      import { HelperNote, fmtStatus, hasOpenBrace, TAIL_LABEL, SAMPLE_TEMPLATE } from "./tricky"

      export default function Panel() {
        const fakeAccess = ({ export: 'ok' }).
          export
        let localAfterAccess = fakeAccess
        return (
          <div id="out">
            <LocalBanner />
            <HelperNote />
            <span id="meta">{[
              fmtStatus(true),
              String(hasOpenBrace("{")),
              TAIL_LABEL,
              String(entryMeta.a + entryMeta.b),
              localAfterAccess,
              String(SAMPLE.includes("export default function Demo")),
              String(SAMPLE_TEMPLATE.includes("export default function Fake")),
            ].join("|")}</span>
          </div>
        )
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/tricky.tsx',
      source: `
        export const SAMPLE_TEMPLATE = \`
export default function Fake() {}
\`
        export function HelperNote() {
          return <p>It's fine (note</p>
        }
        export function fmtStatus(ok: boolean) {
          return \`state:\${ok ? \`Don't (\` : "idle"}\`
        }
        export function hasOpenBrace(value: string) {
          return /* comment */ /[{]/.test(value)
        }
        export const TAIL_LABEL = "tail-ok"
      `,
    }])

    expect(root.querySelector('#out')?.textContent).toContain("Don't worry")
    expect(root.querySelector('#out')?.textContent).toContain("It's fine (note")
    expect(root.querySelector('#meta')?.textContent).toBe("state:Don't (|true|tail-ok|3|ok|true|true")
  })

  it('supports live export let bindings, export lists, enums, and relative re-exports', () => {
    const { root } = executeHostedDocument(`
      import { counter, bump, Mode, aliasedLabel, starHelper } from "./barrel"

      export default function Panel() {
        const before = counter
        bump()
        const after = counter
        return <strong id="live">{[before, after, Mode.Active, aliasedLabel, starHelper()].join("|")}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/barrel.ts',
      source: `
        export { counter, bump, Mode, rawLabel as aliasedLabel } from "./state"
        export * from "./star"
      `,
    }, {
      path: 'ui/state.ts',
      source: `
        export let counter = 1
        export function bump() {
          counter += 4
        }
        export enum Mode {
          Active = "active",
        }
        const rawLabel = "listed"
        export { rawLabel }
      `,
    }, {
      path: 'ui/star.ts',
      source: `
        export function starHelper() {
          return "starred"
        }
      `,
    }])

    expect(root.querySelector('#live')?.textContent).toBe('1|5|active|listed|starred')
  })

  it('rejects bare external modules, dynamic import(), and unsafe Sucrase export forms at runtime', () => {
    expect(() => executeHostedDocument(`
      import { debounce } from "lodash-es"
      export default function Panel() { return <div>{String(debounce)}</div> }
    `)).toThrow(/bare module 'lodash-es' cannot resolve/)

    expect(() => executeHostedDocument(`
      export default function Panel() {
        const load = () => import("./lazy")
        return <div>{String(load)}</div>
      }
    `)).toThrow(/Dynamic import is not supported in hosted TSX/)

    expect(() => executeHostedDocument(`
      export const first = 1, second = 2
      export default function Panel() { return <div>{first + second}</div> }
    `)).toThrow(/multiple declarators/)

    expect(() => executeHostedDocument(`
      const pair = { a: 1 }
      export const { a } = pair
      export default function Panel() { return <div>{a}</div> }
    `)).toThrow(/destructured exports are not supported/)

    expect(() => executeHostedDocument(`
      export namespace Ns { export const x = 1 }
      export default function Panel() { return <div>{Ns.x}</div> }
    `)).toThrow(/exported namespaces are not supported/)

    expect(() => executeHostedDocument(`
      export const first = 2
        / 2, second = 3
      export default function Panel() { return <div>{first + second}</div> }
    `)).toThrow(/multiple declarators/)
  })

  it('accepts generic-call commas in a single export initializer', () => {
    const { root } = executeHostedDocument(`
      function pair<A, B>(a: A, b: B): string { return String(a) + String(b) }
      export let label = pair<string, number>("x", 1)
      export default function Panel() { return <strong id="label">{label}</strong> }
    `)
    expect(root.querySelector('#label')?.textContent).toBe('x1')
  })

  it('links Unicode default import names', () => {
    const { root } = executeHostedDocument(`
      import 文 from "./helper"
      import café from "./other"
      export default function Panel() { return <strong id="uni">{文 + café}</strong> }
    `, baseContext(), baseContext(), [
      { path: 'ui/helper.ts', source: 'export default "wen"' },
      { path: 'ui/other.ts', source: 'export default "-cafe"' },
    ])
    expect(root.querySelector('#uni')?.textContent).toBe('wen-cafe')

    // Supplementary-plane identifier (U+10400, two UTF-16 code units) and
    // U+037A (ID_Start in JS, excluded from Python's XID_Start).
    const astral = String.fromCodePoint(0x10400)
    const ypogegrammeni = `x${String.fromCodePoint(0x037a)}`
    const { root: astralRoot } = executeHostedDocument(`
      import ${astral} from "./helper"
      import * as ${ypogegrammeni} from "./other"
      export default function Panel() { return <strong id="astral">{${astral} + ${ypogegrammeni}.default}</strong> }
    `, baseContext(), baseContext(), [
      { path: 'ui/helper.ts', source: 'export default "astral"' },
      { path: 'ui/other.ts', source: 'export default "-ns"' },
    ])
    expect(astralRoot.querySelector('#astral')?.textContent).toBe('astral-ns')
  })

  it('treats `of` as an identifier outside for...of so a following `/` is division', () => {
    const prefixes = [
      'const of = 4; const half = of / 2; void half;\n',
      'function f(of: number) { return of / 2 } void f;\n',
      'for (const item of /a}/.exec("a}") || []) { void item }\n',
      'for (const [k] of [[1]]) { void k }\nconst rx = /}/; void rx;\n',
      'type of = number; const half = (4 as of / 2); void half;\n',
      'let x: any; for ((x) of /[(]/.exec("(") || []) { void x }\n',
      'const o: any = {}; for (o.const of /[(]/.exec("(") || []) { void o }\n',
      'for (const of of /[(]/.exec("(") || []) { void of }\n',
      // (not named `h`: that would shadow the JSX factory used by the panel below)
      'async function loadAll() { for await (const v of /[(]/.exec("(") || []) { void v } } void loadAll;\n',
      'function g() { let y: any; for ((y) of /[(]/.exec("(") || []) { void y } const of = 4; return of / 2 } void g;\n',
      'const of = 4; for (let i = of / 2; i < of / 2; i += of / 2) { void i }\n',
      'const of = 4; const o: any = { for: (n: number) => n }; o.for(of / 2);\n',
      'for (let i = 0; i < 1; i++) { void i }\nfor (const m of /[(]/.exec("(") || []) { void m }\n',
      'type of = number; for (let i = 4 as of / 2; i < 1; i++) { void i }\n',
      'let x: any; for (x! of /[(]/.exec("(") || []) { void x }\n',
      // Reported after the token-based rewrite was decided (held until then):
      'let i = 4; const q = i++ / 2; void q;\n',
      'class C { #return = 4; half() { return this.#return / 2 } } void C;\n',
      'const of = 4; for (let i = 0; !of / 2; i++) { void i }\n',
      'for (const f of [] as Array<() => void>) { void f }\nconst re = /[(]/; void re;\n',
    ]
    for (const prefix of prefixes) {
      const { root } = executeHostedDocument(`${prefix}import { tailValue } from "./after"
        export default function Panel() { return <strong id="val">{tailValue}</strong> }
      `, baseContext(), baseContext(), [{
        path: 'ui/after.ts',
        source: 'export const tailValue = "preserved"',
      }])
      expect(root.querySelector('#val')?.textContent).toBe('preserved')
    }
  })

  it('accepts single exports whose initializer has type-argument commas', () => {
    for (const declaration of [
      'export const X = {} as Record<string, number>',
      'export let label = pair<string, number>("x", 1)',
      'export const pick = <K extends string, V>(k: K, v: V) => [k, v] as const',
    ]) {
      expect(() => assertHostedExportContract(`function pair<A, B>(a: A, b: B) { return [a, b] }\n${declaration}\n`, {
        path: 'ui/x.ts',
        allowJsx: false,
      })).not.toThrow()
    }
  })

  it('reports contract violations with file:line:column', () => {
    expect(() => assertHostedExportContract('const a = 1\nexport const first = 1, second = 2\n', { path: 'ui/x.ts', allowJsx: false }))
      .toThrow(/Unsupported hosted TSX export at ui\/x\.ts:2:1: multiple declarators in one `export const`/)
    expect(() => assertHostedImportContract('\nconst load = () => import("./lazy")\n', { path: 'ui/x.ts', allowJsx: false }))
      .toThrow(/Dynamic import is not supported in hosted TSX \(ui\/x\.ts:2:20\); use a static relative import/)
    expect(() => assertHostedImportContract('import { debounce } from "lodash-es"\n', { path: 'ui/x.ts', allowJsx: false }))
      .toThrow(/Unsupported hosted TSX import at ui\/x\.ts:1:26: bare module 'lodash-es' cannot resolve/)
    expect(() => findHostedRelativeImportSpecifiers('const = 1\n', { path: 'ui/x.ts', allowJsx: false }))
      .toThrow(/Hosted TSX syntax error in ui\/x\.ts: .*\(1:\d+\)/)
  })

  it('keeps `type as "string-name"` re-exports as runtime dependencies', () => {
    expect(findHostedRelativeImportSpecifiers(
      'export { type as "kind" } from "./helper"\nexport { type as } from "./types"\n',
      { allowJsx: false },
    )).toEqual({ runtime: ['./helper'], typeOnly: ['./types'] })
  })

  it('ends an uninitialized export declaration at a newline before a parenthesized statement', () => {
    // The export-contract scanner only; Sucrase 3.35 itself joins this `(`
    // line onto `count` as a call, so the module cannot be executed here.
    expect(() => assertHostedExportContract(
      'export let count\n((x: number) => x)(0), ((y: number) => y)(1);\n',
      { allowJsx: false },
    )).not.toThrow()
    expect(() => assertHostedExportContract(
      'export const first = 2\n  / 2, second = 3\n',
      { allowJsx: false },
    )).toThrow(/multiple declarators/)
  })

  it('runs static dependencies before the importing module body, in source order, once', () => {
    const { root } = executeHostedDocument(`
      const seenBeforeImport = (globalThis as any).__hostedOrder.join(",")
      import "./setup"
      import { second } from "./second"
      export default function Panel() {
        return <strong id="order">{seenBeforeImport + "|" + second + "|" + (globalThis as any).__hostedOrder.join(",")}</strong>
      }
    `, baseContext(), baseContext(), [{
      path: 'ui/setup.ts',
      source: '(globalThis as any).__hostedOrder = ["setup"]',
    }, {
      path: 'ui/second.ts',
      source: '(globalThis as any).__hostedOrder.push("second")\nexport const second = "s"',
    }])
    expect(root.querySelector('#order')?.textContent).toBe('setup,second|s|setup,second')
  })

  it('reports a too-deeply nested module as a hosted TSX error instead of a RangeError', () => {
    const depth = 20000
    const nested = '{a:'.repeat(depth) + '1' + '}'.repeat(depth)
    expect(() => executeHostedDocument(`
      const deep = ${nested}
      export default function Panel() { return <div>{String(deep)}</div> }
    `)).toThrow(/nested too deeply to scan/)
  })

  it('uses the served source path as the entry module so a localized entry can import its default sibling', () => {
    const localizedSource = `
      import { Body } from "./panel"
      export default function Panel() { return <strong id="localized">{"zh-TW:"}<Body /></strong> }
    `
    const dependencies = [{
      path: 'ui/panel.tsx',
      source: 'export function Body() { return <em>default</em> }\nexport default function Panel() { return <Body /> }',
    }]
    const { root } = executeHostedDocument(
      localizedSource, baseContext(), baseContext(), dependencies, undefined, 'ui/panel.zh-TW.tsx',
    )
    expect(root.querySelector('#localized')?.textContent).toBe('zh-TW:default')

    // Without the served path the localized source would be registered under the
    // manifest entry `ui/panel.tsx`, colliding with its own dependency.
    expect(() => executeHostedDocument(localizedSource, baseContext(), baseContext(), dependencies))
      .toThrow(/Circular hosted TSX dependency|Duplicate hosted TSX dependency/)
  })

  it('rejects top-level require/exports/module bindings with file:line:column before compiling', () => {
    const cases: Array<[string, RegExp]> = [
      ['const module = 1', /ui\/panel\.tsx:2:13 declares a top-level `module`/],
      ['const exports = {}', /ui\/panel\.tsx:2:13 declares a top-level `exports`/],
      ['let require = 5', /ui\/panel\.tsx:2:11 declares a top-level `require`/],
      ['import exports from "./helper"', /ui\/panel\.tsx:2:14 declares a top-level `exports`/],
      ['const { require } = { require: 1 }', /ui\/panel\.tsx:2:15 declares a top-level `require`/],
      ['function module() { return 1 }', /ui\/panel\.tsx:2:16 declares a top-level `module`/],
    ]
    for (const [declaration, expected] of cases) {
      expect(() => executeHostedDocument(`
      ${declaration}
      export default function Panel() { return <div>x</div> }
    `, baseContext(), baseContext(), [{ path: 'ui/helper.ts', source: 'export default 1' }]))
        .toThrow(expected)
    }
    // The error says how to fix it.
    expect(() => assertHostedReservedBindings('const exports = {}', { path: 'ui/a.ts', allowJsx: false }))
      .toThrow(/reserved by the hosted module linker; rename it \(for example `exportsValue`\)/)
    // Dependency modules are checked with their own path.
    expect(() => executeHostedDocument(`
      import { value } from "./dep"
      export default function Panel() { return <div>{value}</div> }
    `, baseContext(), baseContext(), [{ path: 'ui/dep.ts', source: 'const require = 1\nexport const value = require' }]))
      .toThrow(/ui\/dep\.ts:1:7 declares a top-level `require`/)
  })

  it('rejects reserved top-level bindings written with identifier escapes', () => {
    // Build the backslash at runtime so the escape stays in the plugin source.
    const bs = String.fromCharCode(92)
    for (const [declaration, name] of [
      [`const m${bs}u006fdule = 1`, 'module'],
      [`let ${bs}u{65}xports = {}`, 'exports'],
      [`function r${bs}u0065quire() {}`, 'require'],
    ] as const) {
      expect(() => assertHostedReservedBindings(`${declaration}\nexport default function Panel() { return null }\n`, {
        path: 'ui/x.tsx',
      })).toThrow(new RegExp(`ui/x\\.tsx:1:\\d+ declares a top-level \`${name}\``))
    }
  })

  it('rejects reserved names declared anywhere in the module scope, including hoisted var in blocks', () => {
    for (const [declaration, name] of [
      ['if (true) { var require = 0 }', 'require'],
      ['for (var module of []) { void module }', 'module'],
      ['{ let exports = 1; void exports }', 'exports'],
    ] as const) {
      expect(() => assertHostedReservedBindings(`${declaration}\nexport default function Panel() { return null }\n`, {
        path: 'ui/x.tsx',
      })).toThrow(new RegExp(`declares a top-level \`${name}\``))
    }
    // Inside a nested function the names only shadow locally and stay allowed.
    expect(() => assertHostedReservedBindings(
      'function f() { if (true) { var require = 0 } return require }\nconst g = () => { for (var module of []) { void module } }\n',
      { path: 'ui/x.ts', allowJsx: false },
    )).not.toThrow()
  })

  it('keeps an out-of-range identifier escape from throwing a location-less RangeError', () => {
    const bs = String.fromCharCode(92)
    expect(() => assertHostedReservedBindings(`const ${bs}u{110000} = 1\n`, { path: 'ui/x.ts', allowJsx: false }))
      .not.toThrow(RangeError)
  })

  it('classifies edge-case import and export clauses like Sucrase compiles them', () => {
    // A default binding named `from` keeps the clause a runtime import.
    expect(findHostedRelativeImportSpecifiers('import from, { type T } from "./x"\nvoid from\n', { allowJsx: false }))
      .toEqual({ runtime: ['./x'], typeOnly: [] })
    // `import type {}` is erased, not a side-effect import.
    expect(findHostedRelativeImportSpecifiers('import type {} from "./types"\n', { allowJsx: false }))
      .toEqual({ runtime: [], typeOnly: ['./types'] })
    const { root } = executeHostedDocument(`
      import type {} from "./not-shipped"
      export default function Panel() { return <strong id="erased">ok</strong> }
    `)
    expect(root.querySelector('#erased')?.textContent).toBe('ok')
  })

  it('does not mistake a later statement for a destructuring declarator', () => {
    expect(() => assertHostedExportContract('export const value = 1\nString(0), [2];\n', { path: 'ui/x.ts', allowJsx: false }))
      .not.toThrow()
    expect(() => assertHostedExportContract('export const a = 1, [b] = [2]\n', { path: 'ui/x.ts', allowJsx: false }))
      .toThrow(/multiple declarators in one `export const`/)
  })

  it('rejects export import and empty module specifiers with locations', () => {
    expect(() => assertHostedExportContract('export import Foo = require("./x")\n', { path: 'ui/x.ts', allowJsx: false }))
      .toThrow(/Unsupported hosted TSX export at ui\/x\.ts:1:1: `export import ... =` is not supported/)
    expect(() => assertHostedImportContract('import ""\n', { path: 'ui/x.ts', allowJsx: false }))
      .toThrow(/Unsupported hosted TSX import at ui\/x\.ts:1:8: an empty module specifier cannot resolve/)
  })

  it('links a module that repeats the same import many times', () => {
    const imports = 'import "./side"\n'.repeat(4000)
    const { root } = executeHostedDocument(`${imports}export default function Panel() { return <strong id="many">ok</strong> }`,
      baseContext(), baseContext(), [{ path: 'ui/side.ts', source: 'export {}' }])
    expect(root.querySelector('#many')?.textContent).toBe('ok')
  })

  it('allows the reserved names in nested scopes, as properties, and as erased types', () => {
    const { root } = executeHostedDocument(`
      type exports = { a: number }
      interface module { b: number }
      function pick(require: number) { const exports = require + 1; return exports }
      const holder = { module: 1, exports: 2 }
      export default function Panel() {
        return <strong id="nested">{String(pick(holder.module) + holder.exports)}</strong>
      }
    `)
    expect(root.querySelector('#nested')?.textContent).toBe('4')
  })

  it('treats `type as` / `type as as Alias` specifiers as erased type-only imports', () => {
    for (const clause of ['{ type as as Alias }', '{ type as }']) {
      const { root } = executeHostedDocument(`
        import ${clause} from "./types"
        export default function Panel() { return <strong id="ok">ok</strong> }
      `)
      expect(root.querySelector('#ok')?.textContent).toBe('ok')
    }
  })

  it('keeps scanning imports after export default JSX, boolean JSX extends, and LS/BOM trivia', () => {
    const prefixes = [
      String.fromCharCode(0xfeff),
      `const marker = 0${String.fromCharCode(0x2028)}`,
      "const viewA = <p extends>Don't</p>; void viewA;\n",
    ]
    for (const prefix of prefixes) {
      const { root } = executeHostedDocument(`${prefix}import { tailValue } from "./after"
        export default function Panel() { return <strong id="val">{tailValue}</strong> }
      `, baseContext(), baseContext(), [{
        path: 'ui/after.ts',
        source: 'export const tailValue = "preserved"',
      }])
      expect(root.querySelector('#val')?.textContent).toBe('preserved')
    }

    const { root } = executeHostedDocument(`
      import View from "./view"
      export default function Panel() { return <strong id="val">{View}</strong> }
    `, baseContext(), baseContext(), [{
      path: 'ui/view.tsx',
      source: `export default <p>Don't</p>;
import { tailValue } from "./after"
export const unused = tailValue`,
    }, {
      path: 'ui/after.ts',
      source: 'export const tailValue = "preserved"',
    }])
    expect(root.querySelector('#val')).not.toBeNull()
  })

  it('does not swallow imports or contract violations after TSX type-context generic call signatures', () => {
    const typeContextPrefixes = [
      'type Fn = <T>(x: T) => T',
      'export type Multi =\n  | (<T>(x: T) => T)\n  | { <U>(y: U): U }',
      'interface Call { <T>(x: T): T; prop?: <U>(y: U) => U }',
      'const fn: <T>(x: T) => T = (x) => x; void fn',
      'export const exportedFn: <T>(x: T) => T = (x) => x',
      'type Ctor = new <T>(x: T) => T',
      'function higher(cb: <T>(x: T) => T): { <U>(y: U): U } { type Local = <V>(z: V) => V; return (cb as { <W>(w: W): W }) as unknown as Local as any } void higher',
      "class Holder { fn: <T>(x: T) => T = (x) => x } const ArrowA = (): any => <p>Don't</p>; const ArrowB = (): (() => any) => () => <p>Don't (2</p>; const Ternary = (ok: boolean) => (ok ? <span /> : <code>(x) => don't</code>); void [Holder, ArrowA, ArrowB, Ternary]",
    ]

    for (const prefix of typeContextPrefixes) {
      const { root } = executeHostedDocument(`
        ${prefix}
        import { tailValue } from "./after"
        export default function Panel() {
          return <strong id="val">{tailValue}</strong>
        }
      `, baseContext(), baseContext(), [{
        path: 'ui/after.ts',
        source: 'export const tailValue = "preserved"',
      }])
      expect(root.querySelector('#val')?.textContent).toBe('preserved')

      expect(() => executeHostedDocument(`
        ${prefix}
        export default function Panel() {
          const lazy = () => import("./after")
          return <div>{String(lazy)}</div>
        }
      `, baseContext(), baseContext(), [{
        path: 'ui/after.ts',
        source: 'export const tailValue = "preserved"',
      }])).toThrow(/Dynamic import is not supported in hosted TSX/)
    }
  })

  it('renders localized crash UI labels and neutral English defaults through __showHostedError', () => {
    const fatalModuleSource = `
      throw new Error('fatal init boom')
      export default function Panel() {
        return <div>unreachable</div>
      }
    `
    const defaultRun = executeHostedDocument(fatalModuleSource)
    expect(defaultRun.html).not.toContain('插件界面渲染失败')
    expect(defaultRun.html).not.toContain('重新渲染')
    expect(defaultRun.html).not.toContain('复制错误')
    expect(defaultRun.html).not.toContain('查看日志')
    expect(defaultRun.root.querySelector('.neko-error[role="alert"] strong')?.textContent).toBe(
      'Plugin UI failed to render',
    )
    expect(defaultRun.root.querySelector('.neko-error pre')?.textContent).toContain('fatal init boom')
    expect(
      Array.from(defaultRun.root.querySelectorAll('.neko-error-actions button')).map((btn) => btn.textContent),
    ).toEqual(['Re-render', 'Copy error', 'View logs'])
    expect(
      defaultRun.messages.some(
        (message) => message.type === 'neko-hosted-surface-error' && message.payload?.scope === 'surface.render',
      ),
    ).toBe(true)

    const jaLabels: HostedTsxErrorLabels = {
      renderFailed: 'プラグイン UI のレンダリングに失敗しました',
      rerender: '再レンダリング',
      copyError: 'エラーをコピー',
      openLogs: 'ログを表示',
    }
    const jaRun = executeHostedDocument(fatalModuleSource, baseContext(), baseContext(), [], jaLabels)
    expect(jaRun.root.querySelector('.neko-error[role="alert"] strong')?.textContent).toBe(
      jaLabels.renderFailed,
    )
    expect(
      Array.from(jaRun.root.querySelectorAll('.neko-error-actions button')).map((btn) => btn.textContent),
    ).toEqual([jaLabels.rerender, jaLabels.copyError, jaLabels.openLogs])
  })
})

describe('hosted markdown source helpers', () => {
  it('documents that markdown surfaces are source-backed and escaped by the host frame', () => {
    const source = '# Title\n\n<script>alert(1)</script>\n\n- item'
    const escaped = source
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')

    expect(escaped).toContain('&lt;script&gt;alert(1)&lt;/script&gt;')
    expect(escaped).not.toContain('<script>')
  })
})
