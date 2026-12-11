// @vitest-environment happy-dom

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, reactive, ref } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import PluginDetail from './PluginDetail.vue'
import type { PluginUiSurface } from '@/types/api'
import { usePluginStore } from '@/stores/plugin'
import { useWorkspaceFocus } from '@/composables/useWorkspaceFocus'

const workspaceFocus = useWorkspaceFocus()

const apiMocks = vi.hoisted(() => ({
  getPluginUiSurfaceInfo: vi.fn(),
  get: vi.fn(),
  getPlugin: vi.fn(),
  getPlugins: vi.fn(),
  getPluginStatus: vi.fn(),
}))
const routerMocks = vi.hoisted(() => ({
  push: vi.fn(),
  replace: vi.fn(),
  route: {
    name: 'PluginDetail' as string,
    params: { id: 'study_companion' } as Record<string, string>,
    query: {} as Record<string, string>,
  },
}))
const hostedFrameMocks = vi.hoisted(() => ({ refreshContext: vi.fn() }))
const menuMocks = vi.hoisted(() => ({ asked: [] as boolean[] }))
const configEditorMocks = vi.hoisted(() => ({ confirmDiscard: vi.fn(async () => true), release: vi.fn(), mounts: 0, sections: [] as Array<{ name: string; label: string; target: string }> }))
const localeRef = ref('en-US')

vi.mock('@/api/plugins', () => ({
  getPluginUiSurfaceInfo: apiMocks.getPluginUiSurfaceInfo,
  getPlugin: apiMocks.getPlugin,
  getPlugins: apiMocks.getPlugins,
  getPluginStatus: apiMocks.getPluginStatus,
}))
vi.mock('@/api', () => ({ get: apiMocks.get }))
vi.mock('@/i18n', () => ({ getLocale: () => 'en-US' }))
vi.mock('vue-router', () => ({
  useRoute: () => routerMocks.route,
  useRouter: () => ({ push: routerMocks.push, replace: routerMocks.replace }),
}))
vi.mock('vue-i18n', () => ({
  useI18n: () => ({ locale: localeRef, t: (key: string, values?: Record<string, unknown>) => (values ? `${key} ${JSON.stringify(values)}` : key) }),
}))
const navMocks = vi.hoisted(() => ({ jumpTo: vi.fn(() => true) }))
vi.mock('@/components/console/NavPage.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      props: { items: Array },
      setup(props, { slots, expose }) {
        expose({ jumpTo: navMocks.jumpTo, refresh: () => {} })
        return () => h('div', [
          h('nav', (props.items as Array<{ id: string; subs?: Array<{ id: string }> }>).flatMap((item) => [item, ...(item.subs ?? [])]).map((item) => h('a', { 'data-nav': item.id }))),
          slots.before?.(), slots.head?.(), slots.default?.(),
        ])
      },
    }),
  }
})
const updatesMock = vi.hoisted(() => ({ candidates: [] as Array<{ pluginId: string; latestVersion: string }>, openFromButton: vi.fn() }))
vi.mock('@/stores/pluginUpdates', () => ({ usePluginUpdatesStore: () => updatesMock }))
const gateMock = vi.hoisted(() => ({ startWithReview: vi.fn(async () => true) }))
vi.mock('@/composables/usePluginStartGate', () => ({ usePluginStartGate: () => gateMock }))
vi.mock('@/components/plugin/PluginPermissions.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return { default: defineComponent({ setup: (_, { expose }) => { expose({ load: async () => {} }); return () => h('div', { 'data-testid': 'permissions' }) } }) }
})
vi.mock('@/components/plugin/detail/PluginDetailMenu.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return { default: defineComponent({
    props: { profile: String, beforeRemove: Function },
    emits: ['removing', 'removed'],
    setup: (props, { emit }) => () => h('div', { 'data-testid': 'detail-menu', 'data-profile': props.profile }, [
      h('button', { 'data-testid': 'menu-ask', onClick: () => { void (props.beforeRemove as () => Promise<boolean>)().then((ok) => { menuMocks.asked.push(ok) }) } }),
      h('button', { 'data-testid': 'menu-removing', onClick: () => emit('removing', true) }),
      h('button', { 'data-testid': 'menu-removed', onClick: () => emit('removed') }),
    ]),
  }) }
})
vi.mock('@/components/plugin/HostedSurfaceFrame.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      props: { surface: Object, active: Boolean, activationRevision: Number },
      emits: ['message', 'openLogs'],
      setup(props, { emit, expose }) {
        expose({
          sendSurfaceMessage: vi.fn(),
          refreshContext: () => hostedFrameMocks.refreshContext((props.surface as PluginUiSurface)?.id),
        })
        return () => h('button', {
          'data-surface-id': (props.surface as PluginUiSurface)?.id,
          'data-active': String(props.active),
          'data-activation-revision': String(props.activationRevision),
          onClick: () => emit('message', {
            type: 'neko-study-open-surface',
            payload: {
              surfaceId: 'practice',
              kind: 'panel',
              activationRevision: 7,
            },
          }),
          onDblclick: () => emit('message', {
            type: 'neko-study-open-surface',
            payload: {
              surfaceId: 'practice',
              kind: 'panel',
              activationRevision: '7',
              prompt: 'do not forward this free text',
            },
          }),
          onContextmenu: () => emit('message', { type: 'neko-plugin-context-invalidated' }),
          onFocus: () => emit('openLogs'),
        })
      },
    }),
  }
})
vi.mock('@/components/plugin/PluginConfigEditor.vue', async () => {
  const { defineComponent, h, onMounted } = await import('vue')
  return { default: defineComponent({
    emits: ['sections', 'profile'],
    setup(_, { emit, slots, expose }) {
      expose({ confirmDiscard: configEditorMocks.confirmDiscard, release: configEditorMocks.release })
      onMounted(() => { configEditorMocks.mounts += 1; emit('sections', configEditorMocks.sections); emit('profile', 'everyday') })
      return () => h('div', { 'data-testid': 'config-editor' }, slots.title?.())
    },
  }) }
})
vi.mock('@/components/plugin/PluginModelBindings.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return { default: defineComponent({
    props: { pluginId: String },
    emits: ['shown'],
    setup(props, { emit }) {
      emit('shown', true)
      return () => h('div', { 'data-model-bindings-plugin': props.pluginId })
    },
  }) }
})
type MountedDetail = { container: HTMLDivElement; unmount: () => void }

function surface(overrides: Partial<PluginUiSurface>): PluginUiSurface {
  return {
    id: 'main',
    kind: 'panel',
    mode: 'hosted-tsx',
    title: 'Hosted panel',
    available: true,
    ...overrides,
  }
}

async function mountDetail(surfaces: PluginUiSurface[], { seedStore = true, over = {} }: { seedStore?: boolean; over?: Record<string, unknown> } = {}): Promise<MountedDetail> {
  apiMocks.getPluginUiSurfaceInfo.mockResolvedValue({ surfaces, warnings: [] })
  apiMocks.get.mockResolvedValue({ has_ui: true })
  const plugin = {
    id: 'study_companion',
    name: 'Study Companion',
    description: 'Study Companion',
    version: '1.0.0',
    status: 'running',
    ...over,
  }
  apiMocks.getPlugins.mockResolvedValue({ plugins: [plugin] })
  apiMocks.getPluginStatus.mockResolvedValue({ plugin_id: plugin.id, status: { status: plugin.status } })
  const container = document.createElement('div')
  document.body.appendChild(container)
  const pinia = createPinia()
  setActivePinia(pinia)
  const store = usePluginStore()
  if (seedStore) store.pluginDetails = { [plugin.id]: plugin }
  const app = createApp(PluginDetail)
  app.use(pinia)
  app.config.globalProperties.$t = (key: string) => key
  const passthrough = defineComponent({
    setup(_props, { slots }) {
      return () => h('div', slots.default?.())
    },
  })
  app.component('router-link', defineComponent({ props: { to: [String, Object] }, setup: (props, { slots, attrs }) => () => h('a', { ...attrs, href: typeof props.to === 'string' ? props.to : `${props.to?.path}${new URLSearchParams(props.to?.query ?? {}).size ? `?${new URLSearchParams(props.to?.query)}` : ''}` }, slots.default?.()) }))
  app.component('el-switch', defineComponent({ props: { modelValue: Boolean, disabled: Boolean }, emits: ['update:modelValue'], setup: (props, { attrs, emit }) => () => h('button', { ...attrs, 'aria-checked': String(props.modelValue), disabled: props.disabled, onClick: () => emit('update:modelValue', !props.modelValue) }) }))
  app.component('el-icon', passthrough)
  app.component('el-button', passthrough)
  app.mount(container)
  for (let index = 0; index < 10; index += 1) {
    await Promise.resolve()
    await nextTick()
  }
  return { container, unmount: () => { app.unmount(); container.remove() } }
}

describe('PluginDetail surface selection', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    apiMocks.getPluginUiSurfaceInfo.mockReset()
    apiMocks.get.mockReset()
    apiMocks.getPlugins.mockReset()
    apiMocks.getPluginStatus.mockReset()
    routerMocks.push.mockReset()
    routerMocks.replace.mockReset()
    hostedFrameMocks.refreshContext.mockReset()
    configEditorMocks.mounts = 0
    localeRef.value = 'en-US'
    routerMocks.route.query = {}
  })

  it('falls back to the not-found state without an unhandled rejection when the detail fails to load', async () => {
    apiMocks.getPlugin.mockRejectedValue(new Error('network down'))
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const unhandled = vi.fn()
    process.on('unhandledRejection', unhandled)

    const mounted = await mountDetail([], { seedStore: false })
    await new Promise(resolve => setTimeout(resolve, 0))

    expect(mounted.container.querySelector('[data-testid="config-editor"]')).toBeNull()
    expect(apiMocks.getPluginUiSurfaceInfo).not.toHaveBeenCalled()
    expect(warn).toHaveBeenCalled()
    expect(unhandled).not.toHaveBeenCalled()
    process.off('unhandledRejection', unhandled)
    warn.mockRestore()
    mounted.unmount()
  })

  it('goes on showing its plugin, and sends no request, while the route is cleared on leave', async () => {
    const originalRoute = routerMocks.route
    const route = reactive({ name: 'PluginDetail', params: { id: 'study_companion' } as Record<string, string>, query: {} })
    routerMocks.route = route as typeof routerMocks.route
    try {
      const mounted = await mountDetail([surface({ id: 'main' })])
      apiMocks.getPlugin.mockClear()
      apiMocks.getPlugins.mockClear()
      apiMocks.getPluginStatus.mockClear()
      apiMocks.getPluginUiSurfaceInfo.mockClear()

      ;(mounted.container.querySelector('[data-testid="focus-enter"]') as HTMLElement).click()
      await nextTick()
      expect(workspaceFocus.focused.value).toBe(true)
      Object.assign(route, { name: 'PluginList', params: {} })
      for (let index = 0; index < 10; index += 1) {
        await Promise.resolve()
        await nextTick()
      }

      expect(apiMocks.getPlugin).not.toHaveBeenCalled()
      expect(apiMocks.getPlugins).not.toHaveBeenCalled()
      expect(apiMocks.getPluginStatus).not.toHaveBeenCalled()
      expect(apiMocks.getPluginUiSurfaceInfo).not.toHaveBeenCalled()

      expect(mounted.container.querySelector('[data-testid="config-editor"]')).not.toBeNull()
      expect(mounted.container.querySelector('.plugin-detail__loading')).toBeNull()
      // The window is given back at once, not only when the page has faded out.
      expect(workspaceFocus.focused.value).toBe(false)

      // A locale change while it fades out must not reach the API either.
      localeRef.value = 'zh-CN'
      for (let index = 0; index < 10; index += 1) {
        await Promise.resolve()
        await nextTick()
      }
      expect(apiMocks.getPlugin).not.toHaveBeenCalled()
      expect(apiMocks.getPluginUiSurfaceInfo).not.toHaveBeenCalled()
      mounted.unmount()
    } finally {
      routerMocks.route = originalRoute
    }
  })

  it.each([
    ['Logs', '_server'],
    ['AdapterUI', 'demo_adapter'],
  ])('keeps to its own plugin when leaving for the sibling %s route', async (name, id) => {
    const originalRoute = routerMocks.route
    const route = reactive({ name: 'PluginDetail', params: { id: 'study_companion' } as Record<string, string>, query: {} })
    routerMocks.route = route as typeof routerMocks.route
    try {
      const mounted = await mountDetail([surface({ id: 'main' })])
      apiMocks.getPlugin.mockClear()
      apiMocks.getPlugins.mockClear()
      apiMocks.getPluginStatus.mockClear()
      apiMocks.getPluginUiSurfaceInfo.mockClear()

      // Vue Router swaps the whole location; this view is still mounted.
      Object.assign(route, { name, params: { id } })
      for (let index = 0; index < 10; index += 1) {
        await Promise.resolve()
        await nextTick()
      }

      expect(apiMocks.getPlugin).not.toHaveBeenCalled()
      expect(apiMocks.getPlugins).not.toHaveBeenCalled()
      expect(apiMocks.getPluginStatus).not.toHaveBeenCalled()
      expect(apiMocks.getPluginUiSurfaceInfo).not.toHaveBeenCalled()
      mounted.unmount()
    } finally {
      routerMocks.route = originalRoute
    }
  })

  it('keeps the detail card and its drafts mounted when only the locale changes', async () => {
    const mounted = await mountDetail([surface({ id: 'main' })])
    expect(configEditorMocks.mounts).toBe(1)

    localeRef.value = 'zh-CN'
    for (let index = 0; index < 10; index += 1) {
      await Promise.resolve()
      await nextTick()
    }

    expect(mounted.container.querySelector('[data-testid="config-editor"]')).not.toBeNull()
    expect(configEditorMocks.mounts).toBe(1)
    expect(apiMocks.getPluginUiSurfaceInfo).toHaveBeenLastCalledWith('study_companion', 'zh-CN', expect.anything())
    mounted.unmount()
  })

  it('keeps legacy compatibility main next to the panels the plugin declares, all in one part of the page', async () => {
    const mounted = await mountDetail([
      surface({ id: 'main' }),
      surface({ id: 'legacy-main', mode: 'static', legacy_static_compat: true }),
    ])

    expect(mounted.container.querySelector('#panel [data-surface-id="main"]')).not.toBeNull()
    expect(mounted.container.querySelector('#panel [data-surface-id="legacy-main"]')).not.toBeNull()
    expect([...mounted.container.querySelectorAll('#panel [role="tab"]')].map((tab) => tab.getAttribute('data-tab'))).toEqual(['main', 'legacy-main'])
    expect(mounted.container.querySelector('#models [data-model-bindings-plugin="study_companion"]')).not.toBeNull()
    mounted.unmount()
  })

  it('renders only the legacy compatibility panel when no declared hosted panel exists', async () => {
    const mounted = await mountDetail([
      surface({ id: 'legacy-main', mode: 'static', legacy_static_compat: true }),
    ])

    expect(mounted.container.querySelector('#panel [data-surface-id="legacy-main"]')).not.toBeNull()
    expect(mounted.container.querySelectorAll('#panel')).toHaveLength(1)
    expect(mounted.container.querySelector('[role="tab"]')).toBeNull()
    mounted.unmount()
  })

  it('activates the requested surface with a validated activation revision', async () => {
    const mounted = await mountDetail([
      surface({ id: 'knowledge-map' }),
      surface({ id: 'practice' }),
    ])

    const source = mounted.container.querySelector('[data-surface-id="knowledge-map"]') as HTMLButtonElement
    source.click()
    await nextTick()

    expect(mounted.container.querySelector('[data-surface-id="knowledge-map"]')?.getAttribute('data-active')).toBe('false')
    expect(mounted.container.querySelector('[data-surface-id="practice"]')?.getAttribute('data-active')).toBe('true')
    expect(mounted.container.querySelector('[data-surface-id="practice"]')?.getAttribute('data-activation-revision')).toBe('7')
    mounted.unmount()
  })

  it('does not accept a string revision or forward free-form activation data', async () => {
    const mounted = await mountDetail([
      surface({ id: 'knowledge-map' }),
      surface({ id: 'practice' }),
    ])

    const source = mounted.container.querySelector('[data-surface-id="knowledge-map"]') as HTMLButtonElement
    source.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))
    await nextTick()

    expect(mounted.container.querySelector('[data-surface-id="practice"]')?.getAttribute('data-active')).toBe('true')
    expect(mounted.container.querySelector('[data-surface-id="practice"]')?.getAttribute('data-activation-revision')).toBe('0')
    mounted.unmount()
  })

  it('enters focus mode from the panel and leaves it with the exit button or Esc', async () => {
    const mounted = await mountDetail([surface({ id: 'main' })])
    const root = mounted.container.querySelector('.plugin-detail') as HTMLElement
    const enter = () => (mounted.container.querySelector('[data-testid="focus-enter"]') as HTMLElement).click()

    expect(root.classList.contains('plugin-detail--focus')).toBe(false)
    expect(mounted.container.querySelector('[data-testid="focus-bar"]')).toBeNull()

    enter()
    await nextTick()
    expect(root.classList.contains('plugin-detail--focus')).toBe(true)
    expect(workspaceFocus.focused.value).toBe(true)

    ;(mounted.container.querySelector('[data-testid="focus-exit"]') as HTMLElement).click()
    await nextTick()
    expect(root.classList.contains('plugin-detail--focus')).toBe(false)
    expect(workspaceFocus.focused.value).toBe(false)

    enter()
    await nextTick()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await nextTick()
    expect(root.classList.contains('plugin-detail--focus')).toBe(false)
    mounted.unmount()
  })

  it('stays as it is while its plugin is removed, after asking about changes not saved', async () => {
    const mounted = await mountDetail([surface({ id: 'main' })])
    const click = async (id: string) => {
      ;(mounted.container.querySelector(`[data-testid="${id}"]`) as HTMLElement).click()
      for (let index = 0; index < 5; index += 1) { await Promise.resolve(); await nextTick() }
    }
    configEditorMocks.confirmDiscard.mockResolvedValueOnce(false)
    menuMocks.asked.length = 0
    await click('menu-ask')
    await click('menu-ask')
    expect(menuMocks.asked).toEqual([false, true])

    await click('menu-removing')
    const store = usePluginStore()
    store.pluginDetails = {}
    store.pluginSummaries = []
    await nextTick()
    expect(store.getPluginById('study_companion')).toBeNull()
    expect(mounted.container.querySelector('[data-testid="config-editor"]')).not.toBeNull()
    expect(mounted.container.textContent).not.toContain('plugins.pluginNotFound')
    expect(configEditorMocks.release).not.toHaveBeenCalled()
    await click('menu-removed')
    expect(configEditorMocks.release).toHaveBeenCalledTimes(1)
    mounted.unmount()
  })

  it('says the plugin is not found when it is gone for another reason', async () => {
    const mounted = await mountDetail([surface({ id: 'main' })])
    const store = usePluginStore()
    store.pluginDetails = {}
    store.pluginSummaries = []
    await nextTick()
    expect(mounted.container.textContent).toContain('plugins.pluginNotFound')
    mounted.unmount()
  })

  it('releases workspace focus when the detail page unmounts', async () => {
    const mounted = await mountDetail([surface({ id: 'main' })])
    ;(mounted.container.querySelector('[data-testid="focus-enter"]') as HTMLElement).click()
    await nextTick()
    expect(workspaceFocus.focused.value).toBe(true)

    mounted.unmount()
    expect(workspaceFocus.focused.value).toBe(false)
  })

  it('offers no focus button when the plugin has no panel', async () => {
    const mounted = await mountDetail([])

    expect(mounted.container.querySelector('[data-testid="focus-enter"]')).toBeNull()
    mounted.unmount()
  })

  it('refreshes every mounted panel context when a static UI invalidates plugin context', async () => {
    const mounted = await mountDetail([
      surface({ id: 'legacy-main', mode: 'static' }),
      surface({ id: 'note-exporter' }),
    ])

    mounted.container.querySelector<HTMLButtonElement>('[data-surface-id="legacy-main"]')
      ?.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true }))
    await nextTick()

    expect(hostedFrameMocks.refreshContext).toHaveBeenCalledWith('legacy-main')
    expect(hostedFrameMocks.refreshContext).toHaveBeenCalledWith('note-exporter')
    mounted.unmount()
  })

  it('refreshes each frame exactly once on invalidation, with no retry chain', async () => {
    const mounted = await mountDetail([
      surface({ id: 'legacy-main', mode: 'static' }),
      surface({ id: 'note-exporter' }),
    ])
    hostedFrameMocks.refreshContext.mockClear()

    // The plugin that emitted this is alive and already done with its
    // mutation; the boot-latency retry chain would only triple the IPC.
    vi.useFakeTimers()
    mounted.container.querySelector<HTMLButtonElement>('[data-surface-id="legacy-main"]')
      ?.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true }))
    await nextTick()
    await vi.runAllTimersAsync()
    vi.useRealTimers()

    expect(hostedFrameMocks.refreshContext).toHaveBeenCalledTimes(2)
    mounted.unmount()
  })

  it.each([
    ['single guide', [{ id: 'quickstart', kind: 'guide' as const }]],
    ['tabbed guides', [{ id: 'quickstart', kind: 'guide' as const }, { id: 'faq', kind: 'guide' as const }]],
  ])('also refreshes hosted guide contexts (%s)', async (_label, guides) => {
    // Guides get a context id just like panels and can be hosted-tsx, so a
    // runtime change leaves them just as stale as a panel.
    const mounted = await mountDetail([
      surface({ id: 'legacy-main', mode: 'static' }),
      ...guides.map((guide) => surface(guide)),
    ])

    mounted.container.querySelector<HTMLButtonElement>('[data-surface-id="legacy-main"]')
      ?.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true }))
    await nextTick()

    for (const guide of guides) {
      expect(hostedFrameMocks.refreshContext).toHaveBeenCalledWith(guide.id)
    }
    mounted.unmount()
  })
})

describe('PluginDetail: one sheet', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    routerMocks.route.query = {}
    configEditorMocks.sections = []
    updatesMock.candidates = []
    localeRef.value = 'en-US'
    navMocks.jumpTo.mockReturnValue(true)
  })
  const nav = (mounted: MountedDetail) => [...mounted.container.querySelectorAll('[data-nav]')].map((item) => item.getAttribute('data-nav'))

  it('lists the parts the plugin has, and its setting groups under the settings', async () => {
    configEditorMocks.sections = [{ name: 'common', label: 'Common', target: '.a' }, { name: 'remind', label: 'Reminders', target: '.b' }]
    const full = await mountDetail([surface({ id: 'main' }), surface({ id: 'quickstart', kind: 'guide' })])
    expect(nav(full)).toEqual(['intro', 'panel', 'guide', 'settings', 'settings:common', 'settings:remind', 'permissions', 'models', 'diagnose'])
    full.unmount()
    configEditorMocks.sections = [{ name: 'common', label: 'Common', target: '.a' }]
    const plain = await mountDetail([])
    expect(nav(plain)).toEqual(['intro', 'settings', 'permissions', 'models', 'diagnose'])
    expect(plain.container.querySelector('#panel')).toBeNull()
    expect(plain.container.querySelector('#guide')).toBeNull()
    plain.unmount()
  })

  it.each([
    ['config', 'settings'],
    ['permissions', 'permissions'],
    ['panel', 'panel'],
    ['ui', 'panel'],
    ['guide', 'guide'],
  ])('opens at the part an old address names (?tab=%s)', async (tab, section) => {
    routerMocks.route.query = { tab }
    // A panel or a guide is on the page once the plugin's own pages were read: until then it is not found.
    navMocks.jumpTo.mockImplementation(((id: string) => document.querySelector(`#${id}`) !== null) as never)
    const mounted = await mountDetail([surface({ id: 'main' }), surface({ id: 'quickstart', kind: 'guide' })])
    expect(navMocks.jumpTo).toHaveBeenLastCalledWith(section, { instant: true })
    mounted.unmount()
  })

  it('goes to the panel an old address names once the plugin’s pages, not read at first, are', async () => {
    routerMocks.route.query = { tab: 'panel' }
    navMocks.jumpTo.mockImplementation(((id: string) => document.querySelector(`#${id}`) !== null) as never)
    let fail: (error: Error) => void = () => {}
    apiMocks.getPluginUiSurfaceInfo.mockImplementationOnce(() => new Promise((_resolve, reject) => { fail = reject }))
    const mounted = await mountDetail([surface({ id: 'main' })])
    fail(new Error('offline'))
    for (let index = 0; index < 10; index += 1) { await Promise.resolve(); await nextTick() }
    const retry = mounted.container.querySelector<HTMLElement>('[data-testid="surfaces-retry"]')!
    expect(navMocks.jumpTo.mock.results.some((result) => result.value === true)).toBe(false)
    navMocks.jumpTo.mockClear()
    retry.click()
    for (let index = 0; index < 10; index += 1) { await Promise.resolve(); await nextTick() }
    expect(navMocks.jumpTo).toHaveBeenCalledWith('panel', { instant: true })
    expect(navMocks.jumpTo.mock.results.at(-1)!.value).toBe(true)
    // Once there, reading the pages again does not take the page back to it.
    navMocks.jumpTo.mockClear()
    localeRef.value = 'zh-CN'
    for (let index = 0; index < 10; index += 1) { await Promise.resolve(); await nextTick() }
    expect(navMocks.jumpTo).not.toHaveBeenCalled()
    mounted.unmount()
  })

  it('opens at the top without one', async () => {
    const mounted = await mountDetail([surface({ id: 'main' })])
    expect(navMocks.jumpTo).not.toHaveBeenCalled()
    mounted.unmount()
  })

  it('uses the switch for using the plugin or not: start reviewed, then set to start with N.E.K.O', async () => {
    const mounted = await mountDetail([], { over: { status: 'stopped' } })
    const store = usePluginStore()
    const setAutoStart = vi.spyOn(store, 'setAutoStart').mockResolvedValue(undefined as never)
    const button = () => mounted.container.querySelector<HTMLButtonElement>('[data-testid="plugin-detail-switch"]')!
    expect(button().getAttribute('aria-checked')).toBe('false')
    button().click()
    for (let index = 0; index < 10; index += 1) await nextTick()
    expect(gateMock.startWithReview).toHaveBeenCalledWith('study_companion')
    expect(setAutoStart).toHaveBeenCalledWith('study_companion', true)
    mounted.unmount()
  })

  it('reads the panels again also after a switch that did not work out: the plugin was restarted on the way', async () => {
    const mounted = await mountDetail([surface({ id: 'main' })], { over: { status: 'running', runtime_auto_start: true } })
    const store = usePluginStore()
    const setAutoStart = vi.spyOn(store, 'setAutoStart').mockRejectedValue(new Error('offline'))
    vi.spyOn(store, 'stop').mockResolvedValue(undefined as never)
    vi.spyOn(store, 'start').mockResolvedValue(undefined as never)
    hostedFrameMocks.refreshContext.mockClear()
    mounted.container.querySelector<HTMLButtonElement>('[data-testid="plugin-detail-switch"]')!.click()
    await vi.waitFor(() => expect(hostedFrameMocks.refreshContext).toHaveBeenCalledWith('main'))
    expect(setAutoStart).toHaveBeenCalledWith('study_companion', false)
    mounted.unmount()
  })

  it('says a plugin stopped by an error is stopped, with a link to its diagnosis', async () => {
    const mounted = await mountDetail([], { over: { status: 'crashed' } })
    expect(mounted.container.querySelector('[data-testid="detail-state"]')!.textContent).toBe('installed.state.stopped')
    expect(mounted.container.querySelector('[data-testid="detail-diagnose"]')!.getAttribute('href')).toBe('/dev/plugin/study_companion')
    mounted.unmount()
  })

  it('says when a newer version waits, and opens the list of updates', async () => {
    updatesMock.candidates = [{ pluginId: 'study_companion', latestVersion: '2.0.0' }]
    const mounted = await mountDetail([])
    const line = mounted.container.querySelector('[data-testid="detail-update"]')!
    expect(line.textContent).toContain('"version":"2.0.0"')
    line.querySelector('button')!.click()
    expect(updatesMock.openFromButton).toHaveBeenCalledTimes(1)
    mounted.unmount()
    updatesMock.candidates = [{ pluginId: 'another', latestVersion: '2.0.0' }]
    const other = await mountDetail([])
    expect(other.container.querySelector('[data-testid="detail-update"]')).toBeNull()
    other.unmount()
  })

  it('leads to the diagnosis page for the log, the entry points, the performance and the manifest', async () => {
    const mounted = await mountDetail([surface({ id: 'main' })])
    expect([...mounted.container.querySelectorAll('#diagnose a')].map((link) => link.getAttribute('href'))).toEqual([
      '/dev/plugin/study_companion?tab=logs', '/dev/plugin/study_companion?tab=entries', '/dev/plugin/study_companion?tab=metrics',
      '/dev/plugin/study_companion?tab=manifest', '/dev/plugin/study_companion?tab=info', '/runs',
    ])
    // A panel asking for the log goes there too.
    mounted.container.querySelector<HTMLButtonElement>('[data-surface-id="main"]')!.dispatchEvent(new Event('focus'))
    expect(routerMocks.push).toHaveBeenCalledWith({ path: '/dev/plugin/study_companion', query: { tab: 'logs' } })
    mounted.unmount()
  })
})
