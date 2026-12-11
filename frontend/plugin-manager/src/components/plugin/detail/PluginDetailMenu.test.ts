// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, inject, nextTick, provide, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import PluginDetailMenu from './PluginDetailMenu.vue'

/** "More" on a plugin's own page. */

const push = vi.hoisted(() => vi.fn())
const store = vi.hoisted(() => ({ reload: vi.fn(), setAutoStart: vi.fn() }))
const cli = vi.hoisted(() => ({ buildPluginCli: vi.fn(), downloadPluginPackage: vi.fn() }))
const executeAction = vi.hoisted(() => vi.fn())
const openExternalUrl = vi.hoisted(() => vi.fn())
vi.mock('vue-router', () => ({ useRouter: () => ({ push, resolve: (to: { path: string; query: { tab: string } }) => ({ href: `${to.path}?tab=${to.query.tab}` }) }) }))
vi.mock('vue-i18n', async (original) => ({ ...await original<typeof import('vue-i18n')>(), useI18n: () => ({ t: (key: string, values?: unknown) => (values && typeof values === 'object' ? `${key} ${JSON.stringify(values)}` : key), locale: ref('en-US') }) }))
vi.mock('@/stores/plugin', () => ({ usePluginStore: () => store }))
vi.mock('@/api/pluginCli', () => cli)
vi.mock('@/utils/openExternal', () => ({ openExternalUrl }))
vi.mock('@/composables/usePluginListContextActions', () => ({
  usePluginListContextActions: () => ({
    buildActions: (plugin: { id: string; list_actions?: Array<Record<string, unknown>> }) => [
      { id: 'delete', kind: 'builtin', source: 'builtin', label: 'delete', disabled: false },
      ...(plugin.list_actions ?? []).map((action) => ({ disabled: false, ...action, source: 'plugin' })),
    ],
    executeAction,
  }),
}))
vi.mock('@/components/plugin/PluginDangerConfirmDialog.vue', () => ({ default: defineComponent({
  props: ['visible'],
  emits: ['confirm', 'close'],
  setup: (props, { emit }) => () => h('div', { 'data-testid': 'danger', 'data-visible': String(Boolean(props.visible)) }, [h('button', { 'data-testid': 'danger-confirm', onClick: () => emit('confirm') })]),
}) }))

const COMMAND = Symbol('command')
let cleanup = () => {}
const flush = async () => { for (let n = 0; n < 10; n++) { await Promise.resolve(); await nextTick() } }
async function mount(plugin: Record<string, unknown> = {}, props: Record<string, unknown> = {}) {
  const root = document.createElement('div')
  document.body.append(root)
  const events: string[] = []
  const on: Record<string, (value?: boolean) => unknown> = Object.fromEntries(['onRefresh', 'onProfiles', 'onOpenPanel', 'onRuntimeChanged', 'onRemoved', 'onEnlarge'].map((name) => [name, () => events.push(name)]))
  on.onUse = (on?: boolean) => events.push(`onUse ${on}`)
  const app = createApp({
    render: () => h(PluginDetailMenu, {
      plugin: { id: 'word book', name: 'Word book', status: 'running', version: '1', description: '', ...plugin } as never, name: 'Word book', ...props, ...on,
    }),
  })
  app.component('ElDropdown', defineComponent({ emits: ['command'], setup: (_, { slots, emit }) => { provide(COMMAND, (cmd: unknown) => emit('command', cmd)); return () => h('div', [slots.default?.(), slots.dropdown?.()]) } }))
  app.component('ElDropdownMenu', defineComponent({ setup: (_, { slots }) => () => h('div', slots.default?.()) }))
  app.component('ElDropdownItem', defineComponent({
    props: { command: String, disabled: Boolean },
    setup: (p, { slots, attrs }) => { const send = inject<(cmd: unknown) => void>(COMMAND); return () => h('button', { ...attrs, disabled: p.disabled, onClick: () => { if (!p.disabled) send?.(p.command) } }, slots.default?.()) },
  }))
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  await nextTick()
  const item = (id: string) => root.querySelector<HTMLButtonElement>(`[data-action="${id}"]`)
  return { root, events, item }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.spyOn(ElMessage, 'success').mockImplementation(() => ({ close: () => {} }) as never)
  vi.spyOn(ElMessage, 'error').mockImplementation(() => ({ close: () => {} }) as never)
  vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as never)
})
afterEach(() => { cleanup(); cleanup = () => {} })

describe('what a plugin’s page offers under "more"', () => {
  it('has restarting, refreshing, the profiles, starting with N.E.K.O, exporting and removing', async () => {
    const { root, events, item } = await mount({}, { profile: 'everyday' })
    expect([...root.querySelectorAll('[data-action]')].map((entry) => entry.getAttribute('data-action')))
      .toEqual(['reload', 'refresh', 'profiles', 'autoStart', 'export', 'delete'])
    expect(item('profiles')!.textContent).toContain('"name":"everyday"')
    item('refresh')!.click()
    item('profiles')!.click()
    expect(events).toEqual(['onRefresh', 'onProfiles'])
  })

  it('has the switch and enlarging on top where the bar has no room for them', async () => {
    const ids = (root: Element) => [...root.querySelectorAll('[data-action]')].map((entry) => entry.getAttribute('data-action')).slice(0, 3)
    const enlarge = await mount({}, { enlarge: true })
    expect(ids(enlarge.root)).toEqual(['enlarge', 'reload', 'refresh'])
    cleanup()
    const both = await mount({}, { enlarge: true, use: { on: true, disabled: false } })
    expect(ids(both.root)).toEqual(['use', 'enlarge', 'reload'])
    expect(both.item('use')!.textContent).toContain('installed.switchLabel {"name":"Word book"}')
    both.item('enlarge')!.click()
    both.item('use')!.click()
    expect(both.events).toEqual(['onEnlarge', 'onUse false'])
    cleanup()
    const busy = await mount({}, { use: { on: false, disabled: true } })
    expect(busy.item('use')!.disabled).toBe(true)
  })

  it('restarts the plugin after asking', async () => {
    vi.mocked(ElMessageBox.confirm).mockRejectedValueOnce('cancel')
    const { events, item } = await mount()
    item('reload')!.click()
    await flush()
    expect(store.reload).not.toHaveBeenCalled()
    item('reload')!.click()
    await flush()
    expect(store.reload).toHaveBeenCalledWith('word book')
    expect(events).toEqual(['onRuntimeChanged'])
  })

  it('packs the plugin and hands the file over', async () => {
    cli.buildPluginCli.mockResolvedValue({ built: [{ plugin_id: 'word book', package_path: 'D:\\out\\word.neko-plugin' }], failed: [] })
    const { item } = await mount()
    item('export')!.click()
    await flush()
    expect(cli.buildPluginCli).toHaveBeenCalledWith({ mode: 'single', plugin: 'word book' })
    expect(cli.downloadPluginPackage).toHaveBeenCalledWith('D:\\out\\word.neko-plugin')
    expect(ElMessage.success).toHaveBeenCalledWith('menu.exported {"name":"word.neko-plugin"}')
  })

  it('says why when packing produced nothing', async () => {
    cli.buildPluginCli.mockResolvedValue({ built: [], failed: [{ plugin: 'word book', error: 'no manifest' }] })
    const { item } = await mount()
    item('export')!.click()
    await flush()
    expect(cli.downloadPluginPackage).not.toHaveBeenCalled()
    expect(ElMessage.error).toHaveBeenCalledWith('no manifest')
  })

  it('removes the plugin only after the hold, then goes back to the plugins', async () => {
    const removing = vi.fn()
    const { root, item, events } = await mount({}, { onRemoving: removing })
    item('delete')!.click()
    await flush()
    expect(root.querySelector('[data-testid="danger"]')!.getAttribute('data-visible')).toBe('true')
    expect(executeAction).not.toHaveBeenCalled()
    ;(root.querySelector('[data-testid="danger-confirm"]') as HTMLButtonElement).click()
    await flush()
    expect(executeAction).toHaveBeenCalledWith(expect.objectContaining({ id: 'delete', source: 'builtin' }), expect.objectContaining({ id: 'word book' }))
    expect(push).toHaveBeenCalledWith('/plugins')
    // The page is told before and after: it keeps showing the plugin, and lets go of what was not saved.
    expect(removing.mock.calls).toEqual([[true]])
    expect(events).toEqual(['onRemoved'])
  })

  it('asks the page before removing, and says when it could not be done', async () => {
    const removing = vi.fn()
    const beforeRemove = vi.fn().mockResolvedValueOnce(false).mockResolvedValue(true)
    const { root, item, events } = await mount({}, { beforeRemove, onRemoving: removing })
    const shown = () => root.querySelector('[data-testid="danger"]')!.getAttribute('data-visible')
    item('delete')!.click()
    await flush()
    expect(shown()).toBe('false')
    item('delete')!.click()
    await flush()
    expect(shown()).toBe('true')
    executeAction.mockRejectedValueOnce(new Error('in use'))
    ;(root.querySelector('[data-testid="danger-confirm"]') as HTMLButtonElement).click()
    await flush()
    expect(removing.mock.calls).toEqual([[true], [false]])
    expect(events).toEqual([])
    expect(push).not.toHaveBeenCalled()
  })
})

describe('"start with N.E.K.O"', () => {
  it('shows whether it does, and can be turned off alone', async () => {
    const { item } = await mount({ autoStart: true })
    expect(item('autoStart')!.getAttribute('data-checked')).toBe('true')
    item('autoStart')!.click()
    await flush()
    expect(store.setAutoStart).toHaveBeenCalledExactlyOnceWith('word book', false)
    // The plugin goes on running: only the next start changes.
    expect(store.reload).not.toHaveBeenCalled()
    expect(ElMessage.success).toHaveBeenCalledWith('menu.autoStartOff {"name":"Word book"}')
  })

  it.each([
    ['its approval is awaited', { autostart_pending: true }, true],
    ['the plugin is turned off', { runtime_enabled: false }, false],
  ])('shows it off while %s; choosing it turns it on', async (_why, over, awaited) => {
    const { item } = await mount({ autoStart: true, ...over })
    expect(item('autoStart')!.getAttribute('data-checked')).toBe('false')
    expect(item('autoStart')!.textContent!.includes('menu.autoStartHeld')).toBe(awaited)
    // One that is turned off is turned on by it too.
    expect(item('autoStart')!.textContent!.includes('menu.autoStartDisabled')).toBe(!awaited)
    item('autoStart')!.click()
    await flush()
    expect(store.setAutoStart).toHaveBeenCalledWith('word book', true)
  })

  it('is not offered for a workbench project, which never starts by itself', async () => {
    const { item } = await mount({ source: 'project', autoStart: true })
    expect(item('autoStart')!.disabled).toBe(true)
    expect(item('autoStart')!.textContent).toContain('menu.autoStartProject')
  })

  it('says so when it could not be saved', async () => {
    store.setAutoStart.mockRejectedValueOnce(new Error('offline'))
    const { item } = await mount({ autoStart: true })
    item('autoStart')!.click()
    await flush()
    expect(ElMessage.error).toHaveBeenCalledTimes(1)
    expect(ElMessage.success).not.toHaveBeenCalled()
  })
})

describe('the plugin’s own actions', () => {
  const actions = [
    { id: 'open_ui', kind: 'ui', label: 'Open', open_in: 'same_tab' },
    { id: 'quiz', kind: 'url', label: 'Quiz', target: '/plugin/word/quiz' },
    { id: 'open_panel', kind: 'route', label: 'Panel', target: '/plugins/word%20book?tab=panel' },
  ]

  it('come first, without those that only lead to this page', async () => {
    const { root } = await mount({ list_actions: actions })
    expect([...root.querySelectorAll('[data-action]')].slice(0, 3).map((entry) => entry.getAttribute('data-action'))).toEqual(['open_ui', 'quiz', 'reload'])
  })

  it('keep those that lead to another plugin, also one whose id begins the same', async () => {
    const route = (id: string, target: string) => ({ id, kind: 'route', label: id, target })
    const { root } = await mount({
      id: 'foo',
      list_actions: [
        route('here', '/plugins/foo'), route('part', '/plugins/foo?tab=config'), route('below', '/plugins/foo/x'), route('mark', '/plugins/foo#settings'),
        route('longer', '/plugins/foobar'), route('tools', '/plugins/foo-tools?tab=panel'), route('other', '/plugins/bar'),
      ],
    })
    expect([...root.querySelectorAll('[data-action]')].slice(0, 4).map((entry) => entry.getAttribute('data-action'))).toEqual(['longer', 'tools', 'other', 'reload'])
  })

  it('"open" without an address of its own goes to the panel here, or in a window of its own', async () => {
    const here = await mount({ list_actions: actions })
    here.item('open_ui')!.click()
    await flush()
    expect(here.events).toEqual(['onOpenPanel'])
    cleanup()
    const away = await mount({ list_actions: [{ ...actions[0], open_in: undefined }] })
    away.item('open_ui')!.click()
    await flush()
    expect(openExternalUrl).toHaveBeenCalledWith('/plugins/word%20book?tab=panel')
    expect(executeAction).not.toHaveBeenCalled()
  })

  it('others are done as the list does them', async () => {
    const { item } = await mount({ list_actions: actions })
    item('quiz')!.click()
    await flush()
    expect(executeAction).toHaveBeenCalledWith(expect.objectContaining({ id: 'quiz' }), expect.objectContaining({ id: 'word book' }))
  })
})
