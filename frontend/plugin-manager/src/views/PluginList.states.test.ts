// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, inject, nextTick, provide, reactive, ref } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { ElMessage } from 'element-plus'
import PluginList from './PluginList.vue'
import { installedHandoff, MarketHandoffDialog, useMarketHandoff } from '@/composables/useMarketHandoff'
import InstalledHeadActions from '@/components/plugin/console/InstalledHeadActions.vue'
import { installedView, resetInstalledView } from '@/components/plugin/console/installedView'
import { usePluginStore } from '@/stores/plugin'
import { deletePlugin, getPluginStatus, getPluginSummaries, refreshPluginsRegistry } from '@/api/plugins'

/**
 * The Installed tab as it is used: its head buttons (InstalledHeadActions) and the page
 * (PluginList) side by side, with the real plugin store and search.
 */

const push = vi.fn()
const replace = vi.fn()
const route = reactive({ path: '/plugins', query: {} as Record<string, string>, hash: '' })
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string, values?: unknown) => (values && typeof values === 'object' ? `${key} ${JSON.stringify(values)}` : key), locale: ref('en-US'), te: () => false }) }))
vi.mock('@/i18n', () => ({ getLocale: () => 'en-US', i18n: { global: { t: (key: string) => key } } }))
vi.mock('vue-router', () => ({
  useRoute: () => route,
  useRouter: () => ({ replace, push, resolve: (to: unknown) => ({ href: typeof to === 'string' ? to : JSON.stringify(to) }) }),
}))
vi.mock('@/components/plugin/MarketHandoffDialog.vue', () => ({ default: defineComponent({
  props: ['handoff'],
  emits: ['installed', 'finished'],
  setup: (props, { emit }) => () => h('button', {
    'data-testid': 'finish-handoff',
    onClick: () => {
      emit('installed', { pluginId: 'demo' })
      emit('finished', props.handoff.nonce)
    },
  }, JSON.stringify(props.handoff)),
}) }))
vi.mock('@/api/plugins', () => ({ getPlugin: vi.fn(), getPlugins: vi.fn(), getPluginSummaries: vi.fn(), getPluginStatus: vi.fn(), refreshPluginsRegistry: vi.fn(), startPlugin: vi.fn(), stopPlugin: vi.fn(), reloadPlugin: vi.fn(), reloadAllPlugins: vi.fn(), setPluginAutoStart: vi.fn(), deletePlugin: vi.fn() }))
const pendingPermissions = vi.hoisted(() => vi.fn())
vi.mock('@/api/pluginPermissions', async (original) => ({ ...await original<typeof import('@/api/pluginPermissions')>(), getPendingPermissions: pendingPermissions }))
const updates = reactive({ checking: false, busy: false, candidates: [] as Array<{ pluginId: string }>, openFromButton: vi.fn() })
vi.mock('@/stores/pluginUpdates', () => ({ usePluginUpdatesStore: () => updates }))
vi.mock('@/composables/usePluginStartGate', () => ({ usePluginStartGate: () => ({ startWithReview: vi.fn(async () => true) }) }))
vi.mock('@/components/plugin/PluginImportDialog.vue', () => ({ default: defineComponent({
  props: ['visible'],
  emits: ['installed', 'busy-change', 'update:visible'],
  setup: (props, { emit }) => () => h('div', { 'data-testid': 'import-dialog', 'data-visible': String(Boolean(props.visible)) }, [
    h('button', { 'data-testid': 'installation-completed', onClick: () => emit('installed') }),
    h('button', { 'data-testid': 'import-busy-start', onClick: () => emit('busy-change', true) }),
    h('button', { 'data-testid': 'import-busy-end', onClick: () => emit('busy-change', false) }),
  ]),
}) }))
vi.mock('@/components/plugin/PluginDangerConfirmDialog.vue', () => ({ default: defineComponent({
  props: ['visible'],
  emits: ['confirm', 'close'],
  setup: (props, { emit }) => () => h('div', { 'data-testid': 'danger-dialog', 'data-visible': String(Boolean(props.visible)) }, [
    h('button', { 'data-testid': 'danger-confirm', onClick: () => emit('confirm') }),
  ]),
}) }))
const openExternalUrl = vi.fn()
vi.mock('@/utils/openExternal', async (original) => ({ ...await original<typeof import('@/utils/openExternal')>(), openExternalUrl: (url: string) => openExternalUrl(url) }))
vi.mock('@/components/console/ConsoleEmpty.vue', () => ({ default: defineComponent({
  props: ['text', 'hint'],
  setup: (props, { slots, attrs }) => () => h('div', attrs, [props.text, slots.default?.()]),
}) }))

let cleanup = () => {}
const demo = { id: 'demo', name: 'Demo', version: '1.0.0', type: 'plugin', status: 'running', short_description: 'Does a demo' }
const broken = { id: 'broken', name: 'Broken', version: '1.0.0', type: 'plugin', status: 'crashed' }
const helper = { id: 'helper', name: 'Helper', version: '1.0.0', type: 'adapter', status: 'stopped' }
async function flush() { for (let i = 0; i < 40; i++) { await Promise.resolve(); await nextTick() } }

const DROPDOWN = Symbol('dropdown')
function stubs(app: ReturnType<typeof createApp>) {
  const pass = defineComponent({ inheritAttrs: false, setup: (_, { slots, attrs }) => () => h('div', attrs, [slots.prefix?.(), slots.default?.()]) })
  for (const name of ['ElIcon', 'ElTag', 'ElDropdownMenu', 'ElDrawer']) app.component(name, pass)
  app.component('ElDropdown', defineComponent({
    emits: ['command', 'visible-change'],
    setup: (_, { slots, attrs, emit, expose }) => {
      provide(DROPDOWN, (cmd: unknown) => emit('command', cmd))
      expose({ handleOpen: () => emit('visible-change', true), handleClose: () => emit('visible-change', false) })
      return () => h('div', attrs, [slots.default?.(), slots.dropdown?.()])
    },
  }))
  app.component('ElDropdownItem', defineComponent({
    props: { command: String, disabled: Boolean, divided: Boolean },
    setup: (props, { slots, attrs }) => {
      const dispatch = inject<(cmd: unknown) => void>(DROPDOWN)
      return () => h('button', { ...attrs, 'data-command': props.command, disabled: props.disabled, onClick: () => { if (!props.disabled) dispatch?.(props.command) } }, slots.default?.())
    },
  }))
  app.component('ElButton', defineComponent({ setup: (_, { slots, attrs }) => () => h('button', attrs, slots.default?.()) }))
  app.component('ElSwitch', defineComponent({
    props: { modelValue: Boolean, loading: Boolean, disabled: Boolean },
    emits: ['update:modelValue'],
    setup: (props, { attrs, emit }) => () => h('button', { ...attrs, role: 'switch', 'aria-checked': String(props.modelValue), disabled: props.disabled, onClick: () => emit('update:modelValue', !props.modelValue) }),
  }))
  app.component('ElInput', defineComponent({
    props: { modelValue: String },
    emits: ['update:modelValue'],
    setup: (props, { attrs, emit }) => () => h('input', { ...attrs, value: props.modelValue, onInput: (event: Event) => emit('update:modelValue', (event.target as HTMLInputElement).value) }),
  }))
  app.component('ElSelect', defineComponent({
    props: { modelValue: String },
    emits: ['update:modelValue'],
    setup: (props, { attrs, emit, slots }) => () => h('select', { ...attrs, value: props.modelValue, onChange: (event: Event) => emit('update:modelValue', (event.target as HTMLSelectElement).value) }, slots.default?.()),
  }))
  app.component('ElOption', defineComponent({ props: { value: String, label: String }, setup: props => () => h('option', { value: props.value }, props.label) }))
  app.component('RouterLink', defineComponent({ props: ['to'], setup: (props, { slots, attrs }) => () => h('a', { ...attrs, href: typeof props.to === 'string' ? props.to : JSON.stringify(props.to) }, slots.default?.()) }))
}

async function mount() {
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp({ setup() {
    const { handoff, finishHandoff } = useMarketHandoff()
    return () => h('div', [
      h('header', [h(InstalledHeadActions)]), h(PluginList),
      handoff.value && h(MarketHandoffDialog, {
        handoff: handoff.value,
        onFinished: finishHandoff,
        onInstalled: (result: { pluginId: string | null }) => { installedHandoff.value = result },
      }),
    ])
  } })
  app.use(createPinia())
  stubs(app)
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  await flush()
  return { root, store: usePluginStore() }
}

const menuItem = (root: HTMLElement, id: string) => root.querySelector(`[data-testid="installed-head-actions"] [data-command="${id}"]`) as HTMLButtonElement
const cards = (root: HTMLElement) => [...root.querySelectorAll('[data-plugin-id]')].map((card) => card.getAttribute('data-plugin-id'))

beforeEach(() => {
  vi.clearAllMocks()
  route.query = {}
  setActivePinia(createPinia())
  resetInstalledView()
  updates.candidates = []
  vi.mocked(getPluginSummaries).mockResolvedValue({ plugins: [demo], message: '' } as never)
  vi.mocked(getPluginStatus).mockResolvedValue({ plugins: { demo: { status: 'running' } } } as never)
  vi.mocked(refreshPluginsRegistry).mockResolvedValue({ success: true, failed: [] } as never)
  vi.spyOn(console, 'warn').mockImplementation(() => {})
  vi.spyOn(console, 'error').mockImplementation(() => {})
})
afterEach(async () => {
  cleanup(); cleanup = () => {}; vi.restoreAllMocks()
  // A refresh with a failed part raises an ElMessage toast on document.body, outside the app, with
  // a 3s auto-close timer: close it while happy-dom is still up (see the old list's test).
  ElMessage.closeAll()
  await vi.waitFor(() => expect(document.querySelector('.el-message')).toBeNull())
})

describe('the Installed tab through its real store and search', () => {
  it('consumes a result that arrived before the Installed tab was mounted only once', async () => {
    const scroll = vi.spyOn(HTMLElement.prototype, 'scrollIntoView').mockImplementation(() => {})
    installedHandoff.value = { pluginId: 'demo' }
    const { root } = await mount()
    await vi.waitFor(() => expect(root.querySelector('.installed__located')).not.toBeNull())
    expect(scroll).toHaveBeenCalledTimes(1)
    expect(installedHandoff.value).toBeNull()
  })

  it('consumes a reused window request once and reveals the installed tile through active filters', async () => {
    const info = vi.spyOn(ElMessage, 'info').mockImplementation(() => ({ close: vi.fn() }))
    const scroll = vi.spyOn(HTMLElement.prototype, 'scrollIntoView').mockImplementation(() => {})
    const { root } = await mount()
    installedView.query = 'no-such-plugin'
    installedView.filter = 'error'
    route.query = { marketPluginId: '58', marketVersion: '0.0.1', v: 'keep' }
    const button = () => root.querySelector<HTMLButtonElement>('[data-testid="finish-handoff"]')
    await vi.waitFor(() => expect(button()).not.toBeNull())
    expect(JSON.parse(button()!.textContent!)).toEqual({ pluginId: '58', version: '0.0.1', nonce: 1 })
    expect(replace).toHaveBeenCalledWith({ path: '/plugins', query: { v: 'keep' }, hash: '' })
    route.query = { v: 'keep' }
    await flush()
    expect(cards(root)).toEqual([])
    button()!.click()
    await flush()
    expect(info).toHaveBeenCalledWith('market.handoff.filtersClearedToLocate')
    expect(root.querySelector('.installed__located')?.getAttribute('data-plugin-id')).toBe('demo')
    expect(scroll).toHaveBeenCalledWith({ behavior: 'smooth', block: 'center' })
    expect(replace).toHaveBeenCalledTimes(1)
    route.query = { marketPluginId: '58', marketVersion: '0.0.1' }
    await flush()
    expect(JSON.parse(button()!.textContent!).nonce).toBe(2)
  })

  it('opens the dedicated Market tab for a legacy drawer request', async () => {
    route.query = { openMarket: '1', v: 'keep' }
    await mount()
    expect(replace).toHaveBeenCalledWith({ path: '/market', query: { v: 'keep' }, hash: '' })
  })

  it('suppresses an older refresh warning after the newest refresh succeeds', async () => {
    const warning = vi.spyOn(ElMessage, 'warning').mockImplementation(() => ({ close: vi.fn() }))
    const { root } = await mount()
    let release!: (value: never) => void
    vi.mocked(refreshPluginsRegistry)
      .mockReturnValueOnce(new Promise(resolve => { release = resolve }))
      .mockResolvedValueOnce({ success: true, failed: [] } as never)
    menuItem(root, 'refresh').click()
    await flush()
    ;(root.querySelector('[data-testid="installation-completed"]') as HTMLButtonElement).click()
    await flush()
    warning.mockClear()
    release({ success: false, failed: [{ plugin_id: 'old', error: 'stale failure' }] } as never)
    await flush()
    expect(warning).not.toHaveBeenCalled()
  })

  it('shows a retryable load error instead of claiming there are no plugins', async () => {
    vi.mocked(getPluginSummaries).mockRejectedValue(new Error('offline'))
    const { root } = await mount()
    expect(root.textContent).toContain('plugins.listLoadFailed')
    expect(root.textContent).not.toContain('installed.empty')
    vi.mocked(getPluginSummaries).mockResolvedValue({ plugins: [demo], message: '' } as never)
    ;([...root.querySelectorAll('button')].find(button => button.textContent === 'market.retry')!).click()
    await flush()
    expect(cards(root)).toEqual(['demo'])
    expect(root.textContent).not.toContain('plugins.listLoadFailed')
  })

  it('preserves loaded data and says a refresh did not finish, with a retry', async () => {
    const { root, store } = await mount()
    vi.mocked(getPluginSummaries).mockRejectedValue(new Error('offline'))
    menuItem(root, 'refresh').click()
    await flush()
    expect(store.pluginSummaries).toHaveLength(1)
    expect(cards(root)).toEqual(['demo'])
    expect(root.querySelector('[data-testid="plugin-list-feedback"]')?.textContent).toContain('messages.refreshPartialFailure')
  })

  it('tells a successful empty registry from a search with no match', async () => {
    const { root } = await mount()
    const search = root.querySelector('[data-testid="installed-search"]') as HTMLInputElement
    search.value = 'no-such-plugin'
    search.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    expect(root.querySelector('[data-testid="installed-no-match"]')).not.toBeNull()
    expect(root.textContent).not.toContain('installed.empty')
    ;([...root.querySelectorAll('button')].find(button => button.textContent === 'installed.clear')!).click()
    await flush()
    expect(cards(root)).toEqual(['demo'])
    expect(installedView.query).toBe('')
  })

  it('only says there are no plugins after a successful empty snapshot', async () => {
    vi.mocked(getPluginSummaries).mockResolvedValue({ plugins: [], message: '' })
    const { root } = await mount()
    expect(root.querySelector('[data-testid="installed-empty"]')).not.toBeNull()
    expect(root.textContent).not.toContain('plugins.listLoadFailed')
  })

  it('renders loading rather than empty while the first list request is pending', async () => {
    let finish!: (value: never) => void
    vi.mocked(getPluginSummaries).mockReturnValue(new Promise(resolve => { finish = resolve }))
    const { root } = await mount()
    expect(root.textContent).toContain('common.loading')
    expect(root.querySelector('[data-testid="installed-empty"]')).toBeNull()
    finish({ plugins: [], message: '' } as never)
    await flush()
    expect(root.querySelector('[data-testid="installed-empty"]')).not.toBeNull()
  })

  it('keeps a successful summary visible when its accompanying status refresh fails', async () => {
    const { root } = await mount()
    vi.mocked(getPluginStatus).mockRejectedValue(new Error('status offline'))
    menuItem(root, 'refresh').click()
    await flush()
    expect(cards(root)).toEqual(['demo'])
    expect(root.textContent).toContain('messages.refreshPartialFailure')
    expect(root.textContent).not.toContain('plugins.listLoadFailed')
  })

  it('puts importing in the head’s "more" menu and disables it while an import runs', async () => {
    const { root } = await mount()
    expect([...root.querySelectorAll('[data-testid="installed-head-actions"] [data-command]')].map((item) => item.getAttribute('data-command')))
      .toEqual(['checkUpdates', 'import', 'refresh', 'reloadAll', 'packages'])
    const importItem = menuItem(root, 'import')
    expect(importItem.disabled).toBe(false)
    const importDialog = root.querySelector('[data-testid="import-dialog"]')!
    expect(importDialog.getAttribute('data-visible')).toBe('false')
    importItem.click()
    await flush()
    expect(importDialog.getAttribute('data-visible')).toBe('true')

    ;(root.querySelector('[data-testid="import-busy-start"]') as HTMLButtonElement).click()
    await flush()
    expect(menuItem(root, 'import').disabled).toBe(true)
    expect(menuItem(root, 'import').textContent).toContain('installed.menu.importing')
    ;(root.querySelector('[data-testid="import-busy-end"]') as HTMLButtonElement).click()
    await flush()
    expect(menuItem(root, 'import').disabled).toBe(false)
  })

  it('opens the list of updates from "check for updates", and packaging leads to its own page', async () => {
    const { root } = await mount()
    menuItem(root, 'checkUpdates').click()
    expect(updates.openFromButton).toHaveBeenCalledTimes(1)
    menuItem(root, 'packages').click()
    await flush()
    expect(push).toHaveBeenCalledWith('/packages')
    expect(installedView.drawer).toBeNull()
  })

  it('filters by state, and says what needs a look in one line', async () => {
    vi.mocked(getPluginSummaries).mockResolvedValue({ plugins: [demo, broken, helper], message: '' } as never)
    vi.mocked(getPluginStatus).mockResolvedValue({ plugins: {} } as never)
    updates.candidates = [{ pluginId: 'demo' }]
    const { root } = await mount()
    expect(cards(root)).toEqual(['demo', 'broken', 'helper'])
    const line = root.querySelector('[data-testid="installed-attention"]')!
    expect(line.textContent).toContain('installed.attention.updates')
    expect(line.textContent).toContain('installed.attention.errors')

    ;(root.querySelector('[data-testid="installed-attention-errors"]') as HTMLButtonElement).click()
    await flush()
    expect(installedView.filter).toBe('error')
    expect(cards(root)).toEqual(['broken'])

    const filter = root.querySelector('[data-testid="installed-filter"]') as HTMLSelectElement
    for (const [value, expected] of [['running', ['demo']], ['stopped', ['helper']], ['update', ['demo']], ['all', ['demo', 'broken', 'helper']]] as const) {
      filter.value = value
      filter.dispatchEvent(new Event('change', { bubbles: true }))
      await flush()
      expect(cards(root)).toEqual(expected)
    }

    ;(root.querySelector('[data-testid="installed-attention-updates"]') as HTMLButtonElement).click()
    expect(updates.openFromButton).toHaveBeenCalledTimes(1)
  })

  it('says nothing needs a look when nothing does', async () => {
    const { root } = await mount()
    expect(root.querySelector('[data-testid="installed-attention"]')).toBeNull()
  })

  it('opens a plugin’s own page from its card menu, in its details when the action has no address', async () => {
    const withUi = { ...demo, list_actions: [
      { id: 'open_ui', kind: 'ui', open_in: 'same_tab' },
    ] }
    vi.mocked(getPluginSummaries).mockResolvedValue({ plugins: [withUi], message: '' } as never)
    const { root } = await mount()
    const item = root.querySelector('[data-plugin-id="demo"] [data-action="open_ui"]') as HTMLButtonElement
    expect(item).not.toBeNull()
    item.click()
    await flush()
    expect(push).toHaveBeenCalledWith({ path: '/plugins/demo', query: { tab: 'ui' } })

    push.mockClear()
    vi.mocked(getPluginSummaries).mockResolvedValue({ plugins: [{ ...demo, list_actions: [{ id: 'open_ui', kind: 'ui' }] }], message: '' } as never)
    menuItem(root, 'refresh').click()
    await flush()
    ;(root.querySelector('[data-plugin-id="demo"] [data-action="open_ui"]') as HTMLButtonElement).click()
    await flush()
    expect(push).not.toHaveBeenCalled()
    expect(openExternalUrl).toHaveBeenCalledWith(JSON.stringify({ path: '/plugins/demo', query: { tab: 'ui' } }))
  })

  it('removes a plugin only after the hold-to-confirm dialog', async () => {
    vi.mocked(deletePlugin).mockResolvedValue({ success: true } as never)
    const { root } = await mount()
    const dialog = root.querySelector('[data-testid="danger-dialog"]')!
    expect(dialog.getAttribute('data-visible')).toBe('false')
    ;(root.querySelector('[data-plugin-id="demo"] [data-action="delete"]') as HTMLButtonElement).click()
    await flush()
    expect(dialog.getAttribute('data-visible')).toBe('true')
    expect(deletePlugin).not.toHaveBeenCalled()
    ;(root.querySelector('[data-testid="danger-confirm"]') as HTMLButtonElement).click()
    await flush()
    expect(deletePlugin).toHaveBeenCalledWith('demo')
  })

  it('offers the old right-click menu’s actions on each card, removing last', async () => {
    const { root } = await mount()
    const items = [...root.querySelectorAll('[data-plugin-id="demo"] [data-action]')].map((item) => item.getAttribute('data-action'))
    expect(items).toEqual(['open_detail', 'open_config', 'open_logs', 'stop', 'reload', 'build', 'delete'])
  })

  it('says how many plugins have a permission to decide, and leads to where it is decided', async () => {
    vi.mocked(getPluginSummaries).mockResolvedValue({ plugins: [demo, { ...broken, status: 'stopped' }], message: '' } as never)
    vi.mocked(getPluginStatus).mockResolvedValue({ plugins: { demo: { status: 'running' }, broken: { status: 'stopped' } } } as never)
    pendingPermissions.mockResolvedValue({
      to_confirm: [{ plugin_id: 'demo', items: ['a'] }],
      upgraded: [],
      // The same installed plugin is counted just once across categories.
      inferred_high: [{ plugin_id: 'demo', items: ['a'] }],
      first_use: [{ plugin_id: 'gone', permission: 'a', at: '', count: 1, count_is_lower_bound: false }],
      incomplete: [],
    })
    const one = await mount()
    const line = () => document.querySelector('[data-testid="installed-attention"]')!
    expect(line().textContent).toContain('installed.attention.undecided {"count":1}')
    const link = () => document.querySelector('[data-testid="installed-attention-undecided"]')!.getAttribute('href')
    expect(link()).toBe(JSON.stringify({ path: '/plugins/demo', query: { tab: 'permissions' } }))
    cleanup()
    one.root.remove()

    pendingPermissions.mockResolvedValue({
      to_confirm: [{ plugin_id: 'demo', items: ['a'] }], upgraded: [{ plugin_id: 'broken', items: ['b'] }],
      first_use: [{ plugin_id: 'broken', permission: 'b', at: '', count: 1, count_is_lower_bound: false }], incomplete: [],
    })
    await mount()
    expect(line().textContent).toContain('installed.attention.undecided {"count":2}')
    expect(link()).toBe('/plugins/_privacy')
  })

  it('asks about permissions to decide once the plugins were read, and again after a refresh from the head', async () => {
    vi.mocked(getPluginSummaries).mockResolvedValue({ plugins: [demo], message: '' } as never)
    vi.mocked(getPluginStatus).mockResolvedValue({ plugins: { demo: { status: 'running' } } } as never)
    pendingPermissions.mockResolvedValue({ to_confirm: [], upgraded: [], first_use: [], incomplete: [] })
    let known!: (value: never) => void
    vi.mocked(refreshPluginsRegistry).mockReturnValueOnce(new Promise((resolve) => { known = resolve }))
    const { root } = await mount()
    // A plugin new on the disk is not known to the server yet.
    expect(pendingPermissions).not.toHaveBeenCalled()
    known({ success: true, failed: [] } as never)
    await flush()
    expect(pendingPermissions).toHaveBeenCalledTimes(1)
    pendingPermissions.mockResolvedValue({ to_confirm: [{ plugin_id: 'demo', items: ['a'] }], upgraded: [], first_use: [], incomplete: [] })
    menuItem(root, 'refresh').click()
    await flush()
    expect(pendingPermissions).toHaveBeenCalledTimes(2)
    expect(document.querySelector('[data-testid="installed-attention-undecided"]')).not.toBeNull()
  })

  it('keeps the later answer about permissions to decide when an earlier one comes back late', async () => {
    vi.mocked(getPluginSummaries).mockResolvedValue({ plugins: [demo], message: '' } as never)
    vi.mocked(getPluginStatus).mockResolvedValue({ plugins: { demo: { status: 'running' } } } as never)
    let late: (value: unknown) => void = () => {}
    pendingPermissions.mockImplementationOnce(() => new Promise((resolve) => { late = resolve }))
    const { root } = await mount()
    expect(pendingPermissions).toHaveBeenCalledTimes(1)
    pendingPermissions.mockResolvedValue({ to_confirm: [{ plugin_id: 'demo', items: ['a'] }], upgraded: [], first_use: [], incomplete: [] })
    ;(root.querySelector('[data-testid="installation-completed"]') as HTMLButtonElement).click()
    await flush()
    const line = () => document.querySelector('[data-testid="installed-attention-undecided"]')
    expect(line()).not.toBeNull()
    late({ to_confirm: [], upgraded: [], first_use: [], incomplete: [] })
    await flush()
    expect(line()).not.toBeNull()
  })

  it('does not keep importing refused after the page went away mid-upload', async () => {
    const { root } = await mount()
    ;(root.querySelector('[data-testid="import-busy-start"]') as HTMLButtonElement).click()
    await flush()
    expect(installedView.importing).toBe(true)
    cleanup(); cleanup = () => {}
    expect(installedView.importing).toBe(false)
    const again = await mount()
    expect(menuItem(again.root, 'import').disabled).toBe(false)
  })
})

