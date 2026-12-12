// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import { usePluginStore } from '@/stores/plugin'
import DevCenter from './DevCenter.vue'
import enUS from '@/i18n/dev-center/en-US'
import zhCN from '@/i18n/dev-center/zh-CN'

/**
 * The developer center's landing page: the pages that were in the sidebar before (runs, server logs,
 * the forge, packaging, feedback, the overview, the model slots called Plugin API, MCP, the second
 * runtime, the adapters' own pages), one row each, in three groups.
 */

vi.mock('@/api/plugins', () => ({
  getPlugins: vi.fn(), getPlugin: vi.fn(), getPluginSummaries: vi.fn(async () => ({ plugins: [], message: '' })), getPluginStatus: vi.fn(),
  startPlugin: vi.fn(), stopPlugin: vi.fn(), reloadPlugin: vi.fn(), reloadAllPlugins: vi.fn(),
  refreshPluginsRegistry: vi.fn(), setPluginAutoStart: vi.fn(),
}))
vi.mock('@/i18n', () => ({ getLocale: () => 'en-US', i18n: { global: { t: (key: string) => key } } }))

let cleanup = () => {}
afterEach(() => { cleanup(); cleanup = () => {} })

async function mount(locale = 'en-US', adapters: Array<{ id: string; name: string }> = []) {
  const root = document.createElement('div')
  document.body.append(root)
  const pinia = createPinia()
  setActivePinia(pinia)
  const store = usePluginStore()
  store.pluginSummaries = [
    ...adapters.map((adapter) => ({ ...adapter, type: 'adapter', version: '1.0.0' })),
    { id: 'study_companion', name: 'Not an adapter', type: 'plugin', version: '1.0.0' },
  ] as never
  store.pluginSummarySnapshotLoaded = true
  const app = createApp(DevCenter)
  app.use(pinia)
  app.use(createI18n({ legacy: false, locale, fallbackLocale: 'zh-CN', messages: { 'en-US': {}, 'zh-CN': {} } }))
  // router-link's `to` does not reach the DOM (custom + v-slot): a stand-in that shows it.
  app.component('RouterLink', defineComponent({
    props: { to: { type: String, required: true }, custom: Boolean },
    setup(props, { slots }) { return () => slots.default?.({ href: props.to, navigate: () => {} }) },
  }))
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  await nextTick()
  return root
}
const rows = (root: HTMLElement) => [...root.querySelectorAll<HTMLAnchorElement>('.dev-row')]

describe('the developer center', () => {
  it('leads to every page it took over from the sidebar, in three groups', async () => {
    const root = await mount()
    expect([...root.querySelectorAll<HTMLElement>('.dev-group')].map((group) => group.dataset.group)).toEqual(['build', 'run', 'connect'])
    expect(Object.fromEntries(rows(root).map((row) => [row.dataset.row, row.getAttribute('href')]))).toEqual({
      forge: '/plugins/_forge',
      packages: '/packages',
      feedback: '/workbench/feedback',
      runs: '/runs',
      logs: '/logs/_server',
      overview: '/plugins/_overview',
      runtimeScheduler: '/plugins/_runtime?view=developer',
      models: '/model-api',
      mcp: '/plugins/mcp_adapter',
      runtime: '/familiars/runtime',
      platforms: '/adapters',
    })
    const forge = root.querySelector('[data-row="forge"]')!
    expect(forge.querySelector('.dev-row__title')?.textContent).toBe(enUS.rows.forge.title)
    expect(forge.querySelector('.dev-row__line')?.textContent).toBe(enUS.rows.forge.line)
    expect(root.querySelector('[data-row="models"] .dev-row__title')?.textContent).toBe(enUS.rows.models.title)
  })

  it('reads the plugins when nobody did yet, to know the adapters', async () => {
    const { getPluginSummaries } = await import('@/api/plugins')
    const root = document.createElement('div')
    document.body.append(root)
    setActivePinia(createPinia())
    vi.mocked(getPluginSummaries).mockClear()
    const app = createApp(DevCenter)
    app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': {} } }))
    app.component('RouterLink', defineComponent({ setup: (_, { slots }) => () => slots.default?.({ href: '', navigate: () => {} }) }))
    app.mount(root)
    cleanup = () => { app.unmount(); root.remove() }
    await nextTick()
    expect(getPluginSummaries).toHaveBeenCalledTimes(1)
  })

  it('keeps the two rows the plugin tutorial points at', async () => {
    const root = await mount()
    expect(root.querySelector('[data-yui-guide-id="dev-center-runs"]')?.getAttribute('href')).toBe('/runs')
    expect(root.querySelector('[data-yui-guide-id="dev-center-server-logs"]')?.getAttribute('href')).toBe('/logs/_server')
  })

  it('keeps platform adapters in one catalog beside MCP', async () => {
    // `#`, `?` or `/` left as they are would break the address and open an empty page.
    const root = await mount('en-US', [
      { id: 'adapter#demo', name: 'Hash adapter' },
      { id: 'adapter?demo/next', name: 'Odd adapter' },
      { id: 'adapter_demo', name: 'Plain adapter' },
      { id: 'mcp_adapter', name: 'MCP adapter' },
    ])
    const adapters = rows(root).filter((row) => row.dataset.row?.startsWith('adapter:'))
    expect(adapters.map((row) => [row.querySelector('.dev-row__title')?.textContent, row.getAttribute('href')])).toEqual([
      ['MCP adapter', '/adapter/mcp_adapter/ui'],
    ])
    expect(root.querySelector('[data-row="platforms"]')?.getAttribute('href')).toBe('/adapters')
    expect(root.textContent).not.toContain('Hash adapter')
    expect(root.textContent).not.toContain('Odd adapter')
    expect(root.textContent).not.toContain('Not an adapter')
  })

  it('speaks the page’s language with words of its own', async () => {
    const root = await mount('zh-CN')
    expect(root.querySelector('[data-group="build"] .dev-group__title')?.textContent).toBe(zhCN.groups.build)
    expect(root.querySelector('[data-row="runtime"] .dev-row__title')?.textContent).toBe(zhCN.rows.runtime.title)
    // A language it has no words for falls back to Chinese.
    cleanup()
    const other = await mount('fr')
    expect(other.querySelector('[data-row="logs"] .dev-row__title')?.textContent).toBe(zhCN.rows.logs.title)
  })
})

