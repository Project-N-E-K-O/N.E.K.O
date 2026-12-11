// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, reactive, ref } from 'vue'
import PluginDiagnose from './PluginDiagnose.vue'
import { panel } from '@/utils/permissionTab.fixtures'

/** Developer center · plugin diagnosis. */

const routerMocks = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn(), route: null as unknown as { name: string; params: Record<string, string>; query: Record<string, string> } }))
vi.mock('vue-router', () => ({ useRoute: () => routerMocks.route, useRouter: () => ({ push: routerMocks.push, replace: routerMocks.replace }) }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key, locale: ref('en-US'), te: () => true, getLocaleMessage: () => ({}), mergeLocaleMessage: () => {} }) }))
const api = vi.hoisted(() => ({ getPermissionPanel: vi.fn(), getPluginScan: vi.fn() }))
vi.mock('@/api/pluginPermissions', () => ({ getPermissionPanel: api.getPermissionPanel }))
vi.mock('@/api/pluginScan', () => ({ getPluginScan: api.getPluginScan }))
vi.mock('@/i18n', () => ({ hasConsentWord: () => true, getLocale: () => 'en-US' }))
const plugins = vi.hoisted(() => ({
  demo: { id: 'demo', name: 'Demo', version: '1.2.0', sdk_version: '0.2.5', type: 'plugin', description: '', status: 'running', author: { name: 'Tea club' }, entries: [{ id: 'go', name: 'go', description: '' }] },
  other: { id: 'other', name: 'Other', version: '1', type: 'adapter', description: '', status: 'stopped' },
}) as Record<string, Record<string, unknown>>)
const store = vi.hoisted(() => ({
  pluginSummarySnapshotLoaded: true,
  pluginSummariesWithStatus: [] as unknown[],
  getPluginById: (id: string) => plugins[id],
  ensurePlugin: vi.fn(async () => undefined),
  fetchPluginStatus: vi.fn(async () => undefined),
  fetchPluginSummaries: vi.fn(async () => undefined),
}))
vi.mock('@/stores/plugin', () => ({ usePluginStore: () => store }))
const review = vi.hoisted(() => ({ store: null as unknown as { saved: { pluginId: string; revision: number } | null } }))
vi.mock('@/stores/permissionStartDialog', async () => {
  const { reactive: live } = await import('vue')
  review.store = live({ saved: null })
  return { usePermissionStartDialog: () => review.store }
})
const part = vi.hoisted(() => async (name: string) => {
  const { defineComponent, h } = await import('vue')
  return { default: defineComponent({ inheritAttrs: false, props: ['pluginId', 'entries', 'pluginStatus', 'visible'], setup: (props) => () => h('div', { 'data-part': name, 'data-plugin': props.pluginId, 'data-status': props.pluginStatus, 'data-visible': String(props.visible) }) }) }
})
vi.mock('@/components/logs/LogViewer.vue', () => part('log'))
vi.mock('@/components/metrics/MetricsCard.vue', () => part('metrics'))
vi.mock('@/components/plugin/EntryList.vue', () => part('entries'))
vi.mock('@/components/plugin/PluginActions.vue', () => part('actions'))
vi.mock('@/components/plugin/PluginConfigData.vue', () => part('config-data'))
vi.mock('@/components/console/ConsoleEmpty.vue', () => ({ default: defineComponent({ props: ['text'], setup: (props, { attrs }) => () => h('p', attrs, props.text) }) }))
vi.mock('@/motion/MotionTransition.vue', () => ({ default: defineComponent({ props: ['preset', 'side'], setup: (props, { slots }) => () => h('div', { 'data-side': String(props.side) }, slots.default?.()) }) }))

let cleanup = () => {}
const flush = async () => { for (let n = 0; n < 10; n++) { await Promise.resolve(); await nextTick() } }
async function mount(id: string, query: Record<string, string> = {}) {
  routerMocks.route = reactive({ name: 'PluginDiagnose', params: id ? { id } : {}, query }) as typeof routerMocks.route
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(PluginDiagnose)
  app.component('el-select', defineComponent({ props: { modelValue: String }, emits: ['change'], setup: (props, { slots, attrs, emit }) => () => h('select', { ...attrs, value: props.modelValue, onChange: (event: Event) => emit('change', (event.target as HTMLSelectElement).value) }, slots.default?.()) }))
  app.component('el-option', defineComponent({ props: { value: String, label: String }, setup: (props) => () => h('option', { value: props.value }, props.label) }))
  app.component('el-button', defineComponent({ setup: (_, { slots, attrs }) => () => h('button', attrs, slots.default?.()) }))
  app.component('router-link', defineComponent({ props: ['to'], setup: (props, { slots, attrs }) => () => h('a', { ...attrs, href: props.to }, slots.default?.()) }))
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  await flush()
  return root
}
const shown = (root: HTMLElement) => root.querySelector('[data-section]')?.getAttribute('data-section')

beforeEach(() => {
  vi.clearAllMocks()
  store.pluginSummariesWithStatus = [plugins.demo, plugins.other]
  if (review.store) review.store.saved = null
  api.getPermissionPanel.mockResolvedValue(panel({ developer: { findings: {}, blind_spots: [], not_analyzed: [], manifest_permissions: { ask: { 'system.network:connect': 'fetch' } } } }))
  api.getPluginScan.mockResolvedValue(null)
})
afterEach(() => { cleanup(); cleanup = () => {} })

describe('one plugin looked into', () => {
  it('opens on its own log, and on the part the address names', async () => {
    let root = await mount('demo')
    expect(shown(root)).toBe('logs')
    expect(root.querySelector('[data-part="log"]')!.getAttribute('data-plugin')).toBe('demo')
    expect(root.querySelector('[data-part="actions"]')!.getAttribute('data-plugin')).toBe('demo')
    cleanup()
    root = await mount('demo', { tab: 'entries' })
    expect(shown(root)).toBe('entries')
    expect(root.querySelector('[data-part="entries"]')!.getAttribute('data-status')).toBe('running')
    cleanup()
    // A part it does not have: the log.
    expect(shown(await mount('demo', { tab: 'nonsense' }))).toBe('logs')
  })

  it('keeps the part in the address, and swaps to it from the side its tab is on', async () => {
    const root = await mount('demo', { tab: 'metrics' })
    ;(root.querySelector('[data-tab="manifest"]') as HTMLButtonElement).click()
    expect(routerMocks.replace).toHaveBeenCalledWith({ path: '/dev/plugin/demo', query: { tab: 'manifest' } })
    routerMocks.route.query = { tab: 'manifest' }
    await flush()
    expect(shown(root)).toBe('manifest')
    expect(root.querySelector('[data-side]')!.getAttribute('data-side')).toBe('1')
    routerMocks.route.query = { tab: 'entries' }
    await flush()
    expect(root.querySelector('[data-side]')!.getAttribute('data-side')).toBe('-1')
  })

  it('reads the manifest only when it is looked at, and offers to try again when it cannot', async () => {
    api.getPermissionPanel.mockRejectedValueOnce(new Error('down'))
    const root = await mount('demo')
    expect(api.getPermissionPanel).not.toHaveBeenCalled()
    routerMocks.route.query = { tab: 'manifest' }
    await flush()
    expect(root.textContent).toContain('pluginConsent.tab.loadFailed')
    ;([...root.querySelectorAll('button')].find((button) => button.textContent!.includes('pluginConsent.tab.retry')) as HTMLButtonElement).click()
    await flush()
    expect(root.querySelector('.perm-dev__toml')!.textContent).toContain('[permissions.ask]')
    expect(root.querySelector('[data-test="source-line"]')!.textContent).toContain('pluginConsent.tab.developer.fingerprint')
  })

  it('says what it is, and opens its configuration as data', async () => {
    const root = await mount('demo', { tab: 'info' })
    const facts = [...root.querySelectorAll('dd')].map((value) => value.textContent)
    expect(facts).toEqual(['demo', 'plugins.pluginTypeNormal', '1.2.0', '0.2.5', 'Tea club'])
    expect(root.querySelector('[data-part="config-data"]')).toBeNull()
    ;(root.querySelector('[data-testid="diagnose-config-data"]') as HTMLButtonElement).click()
    await flush()
    expect(root.querySelector('[data-part="config-data"]')!.getAttribute('data-visible')).toBe('true')
  })

  it('goes on to another plugin, keeping the part, and goes on showing its own while it fades out', async () => {
    let root = await mount('demo', { tab: 'manifest' })
    const pick = root.querySelector<HTMLSelectElement>('[data-testid="diagnose-pick"]')!
    pick.value = 'other'
    pick.dispatchEvent(new Event('change'))
    expect(routerMocks.push).toHaveBeenCalledWith({ path: '/dev/plugin/other', query: { tab: 'manifest' } })
    // The route is the next page's by now (it is another one, with the other plugin's id).
    Object.assign(routerMocks.route, { params: { id: 'other' }, query: { tab: 'logs' } })
    await flush()
    expect(shown(root)).toBe('manifest')
    expect(root.querySelector('[data-part="actions"]')!.getAttribute('data-plugin')).toBe('demo')
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(1)
    Object.assign(routerMocks.route, { name: 'PluginList', params: {}, query: {} })
    await flush()
    expect(root.querySelector('[data-testid="diagnose-empty"]')).toBeNull()
    expect(root.querySelector('[data-part="actions"]')!.getAttribute('data-plugin')).toBe('demo')
    cleanup()
    root = await mount('other', { tab: 'manifest' })
    expect(api.getPermissionPanel).toHaveBeenLastCalledWith('other')
    expect(root.querySelector('[data-test="source-line"]')).not.toBeNull()
  })

  it('asks for a plugin when the address names none, and says when it is not installed', async () => {
    let root = await mount('')
    expect(root.querySelector('[data-testid="diagnose-empty"]')!.textContent).toBe('diagnose.pick')
    expect(store.ensurePlugin).not.toHaveBeenCalled()
    cleanup()
    // One that was removed may have left its log behind.
    root = await mount('gone')
    expect(root.querySelector('[data-testid="diagnose-missing"]')!.textContent).toBe('plugins.pluginNotFound')
    expect(root.querySelector('[data-part="log"]')!.getAttribute('data-plugin')).toBe('gone')
    expect(root.querySelector('[data-part="actions"]')).toBeNull()
  })
})

describe('its manifest', () => {
  const failedLine = (root: HTMLElement) => root.querySelector('[data-testid="diagnose-manifest-failed"]')
  const retry = async (root: HTMLElement) => {
    ;(failedLine(root)!.querySelector('button') as HTMLButtonElement).click()
    await flush()
  }

  it('is shown without the scan’s warnings when those could not be read, and says so', async () => {
    api.getPluginScan.mockRejectedValueOnce(new Error('down'))
    const root = await mount('demo', { tab: 'manifest' })
    expect(root.querySelector('[data-test="source-line"]')).not.toBeNull()
    expect(failedLine(root)).not.toBeNull()
    api.getPluginScan.mockResolvedValue({ analysis: { warnings: [{ code: 'budget' }] } })
    await retry(root)
    expect(failedLine(root)).toBeNull()
    // No report yet is no failure.
    cleanup()
    api.getPluginScan.mockResolvedValue(null)
    expect(failedLine(await mount('demo', { tab: 'manifest' }))).toBeNull()
  })

  it('is read again on coming back to it while the scan was running, not once it is done', async () => {
    api.getPermissionPanel.mockResolvedValueOnce(panel({ analysis: { status: 'running', analyzer_version: null, analyzed_at: null, declarations: 'declared' } as never }))
    const go = async (tab: string) => { routerMocks.route.query = { tab }; await flush() }
    await mount('demo', { tab: 'manifest' })
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(1)
    await go('logs')
    await go('manifest')
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
    await go('logs')
    await go('manifest')
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
  })

  it('keeps the later reading when an earlier one comes back late', async () => {
    let late: (value: unknown) => void = () => {}
    api.getPermissionPanel.mockImplementationOnce(() => new Promise((resolve) => { late = resolve }))
    const root = await mount('demo', { tab: 'manifest' })
    routerMocks.route.query = { tab: 'logs' }
    await flush()
    routerMocks.route.query = { tab: 'manifest' }
    await flush()
    expect(root.querySelector('[data-test="source-line"]')).not.toBeNull()
    late(null)
    await flush()
    expect(failedLine(root)).toBeNull()
  })

  it('follows the answers given in the review before a start of this plugin', async () => {
    await mount('demo', { tab: 'manifest' })
    review.store.saved = { pluginId: 'other', revision: 1 }
    await flush()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(1)
    review.store.saved = { pluginId: 'demo', revision: 2 }
    await flush()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
    cleanup()
    // Not looked at yet: it is read when it is.
    vi.clearAllMocks()
    await mount('demo', { tab: 'logs' })
    review.store.saved = { pluginId: 'demo', revision: 3 }
    await flush()
    expect(api.getPermissionPanel).not.toHaveBeenCalled()
  })
})
