// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, ref } from 'vue'
import PluginConfigData from './PluginConfigData.vue'

/** The "configuration data" dialog. */

const drafts = vi.hoisted(() => ({ current: null as unknown as Record<string, unknown> }))
vi.mock('@/composables/usePluginConfigDrafts', () => ({ usePluginConfigDrafts: () => drafts.current }))
vi.mock('@/composables/useConfigEditorI18n', () => ({ useConfigEditorI18n: () => ({ t: (key: string) => key }) }))

const loadAll = vi.fn(async () => {})
const loading = ref(false)
const ready = ref(false)
let cleanup = () => {}
beforeEach(() => {
  vi.clearAllMocks()
  loading.value = false
  ready.value = false
  drafts.current = {
    schema: ref(undefined), effective: ref({ greeting: 'hello' }), selected: ref('everyday'), current: ref({ original: { greeting: 'hi' } }),
    loading, ready, error: ref(null), configPath: ref('plugin.toml'), lastModified: ref(null), loadAll,
  }
})
afterEach(() => cleanup())

async function mount() {
  const visible = ref(true)
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp({ render: () => h(PluginConfigData, { pluginId: 'demo', visible: visible.value }) })
  app.component('el-dialog', defineComponent({ props: ['modelValue'], setup: (props, { slots }) => () => (props.modelValue ? h('div', slots.default?.()) : null) }))
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  await nextTick()
  return { root, reopen: async () => { visible.value = false; await nextTick(); visible.value = true; await nextTick() } }
}

describe('a plugin’s configuration as data', () => {
  it('shows what is in force, and what the profile sets', async () => {
    ready.value = true
    const { root } = await mount()
    expect(root.querySelector('pre')!.textContent).toContain('"hello"')
    ;(root.querySelector('[data-tab="overlay"]') as HTMLButtonElement).click()
    await nextTick()
    expect(root.querySelector('pre')!.textContent).toContain('"hi"')
  })

  it('is read again each time it is opened, also after a reading that failed, but not while one is under way', async () => {
    const { reopen } = await mount()
    expect(loadAll).not.toHaveBeenCalled()
    await reopen()
    expect(loadAll).toHaveBeenCalledExactlyOnceWith(true)
    loading.value = true
    await reopen()
    expect(loadAll).toHaveBeenCalledTimes(1)
  })
})
