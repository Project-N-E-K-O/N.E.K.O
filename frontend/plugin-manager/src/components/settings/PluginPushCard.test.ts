// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick, reactive } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus, { ElSelect, ElSwitch } from 'element-plus'
import words from '@/i18n/settings-console/en-US'
import PluginPushCard from './PluginPushCard.vue'

/** What a plugin's push may make her use, a card of the settings. */

const api = vi.hoisted(() => ({ getPushToolScope: vi.fn(), changePushToolScope: vi.fn() }))
vi.mock('@/api/pluginPush', () => api)
const held = vi.hoisted(() => ({ store: {} as Record<string, unknown> }))
vi.mock('@/stores/plugin', () => ({ usePluginStore: () => held.store }))

const flush = async () => { for (let i = 0; i < 8; i++) { await Promise.resolve(); await nextTick() } }
let cleanup = () => {}
beforeEach(() => {
  held.store = reactive({
    pluginSummariesWithStatus: [{ id: 'diary', name: 'Diary' }, { id: 'memo_reminder', name: 'Reminders' }],
    ensurePluginSummaries: vi.fn(async () => {}),
  })
  api.getPushToolScope.mockReset().mockResolvedValue({ own_tools_only: true, exempt: ['memo_reminder', 'gone'] })
  api.changePushToolScope.mockReset().mockResolvedValue({ own_tools_only: false, exempt: ['memo_reminder', 'gone'] })
})
afterEach(() => { cleanup(); cleanup = () => {} })

async function mount() {
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(PluginPushCard)
  app.use(ElementPlus)
  app.use(createI18n({ legacy: false, locale: 'en-US', missingWarn: false, fallbackWarn: false, messages: { 'en-US': {} } }))
  const view = app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  await flush()
  return { root, view }
}

interface VNodeLike { type: unknown; props: Props; children?: unknown; component?: { subTree: VNodeLike } | null }
type Props = Record<string, unknown> & { onChange: (value: boolean) => void; 'onUpdate:modelValue': (ids: string[]) => void }

/** The props and listeners a component of the card has. */
function part(view: unknown, type: unknown): Props {
  const search = (node: VNodeLike | null | undefined): Props | null => {
    if (!node || typeof node !== 'object') return null
    if (node.type === type) return node.props
    const below = Array.isArray(node.children) ? (node.children as VNodeLike[]) : []
    for (const next of [node.component?.subTree, ...below]) {
      const found = search(next)
      if (found) return found
    }
    return null
  }
  return search((view as { $: { subTree: VNodeLike } }).$.subTree)!
}

describe('plugin pushes', () => {
  it('shows what is set, and lists an exempt plugin that is not installed any more', async () => {
    const { root, view } = await mount()
    expect(part(view, ElSwitch)['model-value']).toBe(true)
    expect(part(view, ElSelect)['model-value']).toEqual(['memo_reminder', 'gone'])
    expect(root.textContent).toContain(words.pushes.own)
    expect(root.textContent).toContain(words.pushes.exempt)
  })

  it('switches the limit off with the exemptions kept, which it then has no use to show', async () => {
    const { root, view } = await mount()
    part(view, ElSwitch).onChange(false)
    await flush()
    expect(api.changePushToolScope).toHaveBeenCalledWith({ own_tools_only: false })
    expect(root.querySelector('[data-testid="pushes-exempt"]')).toBeNull()
  })

  it('sends only what was picked or taken off, and shows what the host then has', async () => {
    // Another page took "gone" off and added "chat" meanwhile.
    api.changePushToolScope.mockResolvedValueOnce({ own_tools_only: true, exempt: ['chat', 'diary'] })
    const { view } = await mount()
    part(view, ElSelect)['onUpdate:modelValue'](['gone', 'diary'])
    await flush()
    expect(api.changePushToolScope).toHaveBeenCalledWith({ add: ['diary'], remove: ['memo_reminder'] })
    expect(part(view, ElSelect)['model-value']).toEqual(['chat', 'diary'])
  })

  it('keeps the switch when the host cannot read who is exempt, and offers no list to change', async () => {
    api.getPushToolScope.mockResolvedValueOnce({ own_tools_only: true, exempt: null })
    const { root, view } = await mount()
    expect(part(view, ElSwitch)['model-value']).toBe(true)
    expect(root.querySelector('[data-testid="pushes-exempt"]')).toBeNull()
    expect(root.textContent).toContain(words.pushes.exemptUnread)
    expect(root.textContent).not.toContain(words.pushes.exemptNone)
  })

  it('says so when it is not saved, and shows what the host has, part of the change included', async () => {
    api.changePushToolScope.mockRejectedValueOnce(new Error('no'))
    const { root, view } = await mount()
    api.getPushToolScope.mockResolvedValueOnce({ own_tools_only: true, exempt: ['diary', 'memo_reminder', 'gone'] })
    part(view, ElSelect)['onUpdate:modelValue'](['diary', 'chat'])
    await flush()
    expect(root.querySelector('[data-testid="pushes-error"]')?.textContent).toContain(words.pushes.failed)
    expect(part(view, ElSelect)['model-value']).toEqual(['diary', 'memo_reminder', 'gone'])
  })

  it('says that a restart is needed for a plugin whose install source is not known yet', async () => {
    api.changePushToolScope.mockRejectedValueOnce({
      response: { status: 409, data: { detail: { code: 'PLUGIN_PERMISSION_SOURCE_UNKNOWN' } } },
    })
    const { root, view } = await mount()
    part(view, ElSelect)['onUpdate:modelValue'](['memo_reminder', 'gone', 'diary'])
    await flush()
    const said = root.querySelector('[data-testid="pushes-error"]')?.textContent
    expect(said).toContain(words.pushes.sourceUnknown)
    expect(said).not.toContain(words.pushes.failed)
  })

  it('goes on showing what it had when that cannot be read again either', async () => {
    api.changePushToolScope.mockRejectedValueOnce(new Error('no'))
    const { root, view } = await mount()
    api.getPushToolScope.mockRejectedValueOnce(new Error('no'))
    part(view, ElSwitch).onChange(false)
    await flush()
    expect(root.querySelector('[data-testid="pushes-error"]')?.textContent).toContain(words.pushes.failed)
    expect(part(view, ElSwitch)['model-value']).toBe(true)
  })
})
