// @vitest-environment happy-dom

import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, ref } from 'vue'
import MarketPluginDrawer from './MarketPluginDrawer.vue'
import type { MarketWorkbenchItem } from '@/composables/useMarketWorkbench'

const apiMocks = vi.hoisted(() => ({
  fetchMarketPlugin: vi.fn(),
  fetchMarketPluginReadme: vi.fn(),
  fetchMarketPluginVersions: vi.fn(),
}))
const readMarketComments = vi.hoisted(() => vi.fn())
// The app's language, set apart from the browser's on purpose.
const appLocale = vi.hoisted(() => ({ value: 'zh-CN' }))

vi.mock('@/api/market', () => apiMocks)
vi.mock('@/api/marketConversations', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/marketConversations')>()),
  readMarketComments,
}))
vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string) => key, te: () => false, locale: appLocale }),
}))
vi.mock('dompurify', () => ({ default: { sanitize: (value: string) => value } }))
vi.mock('marked', () => ({ marked: { parse: (value: string) => value } }))
vi.mock('@element-plus/icons-vue', () => ({
  Download: defineComponent(() => () => h('span')),
  Loading: defineComponent(() => () => h('span')),
  Star: defineComponent(() => () => h('span')),
  User: defineComponent(() => () => h('span')),
}))

const plugin = {
  id: '15',
  rawId: 15,
  name: 'Comments plugin',
  description: 'Test plugin',
  author: { name: 'NEKO' },
  tags: [],
  downloads: 0,
  likes: 0,
  version: '1.0.0',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  has_release: true,
} as MarketWorkbenchItem

async function flush(): Promise<void> {
  await Promise.resolve()
  await Promise.resolve()
  await nextTick()
}

async function mountDialog(visible = ref(true)) {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const app = createApp(defineComponent(() => () => h(MarketPluginDrawer, {
    visible: visible.value,
    plugin,
    channel: 'stable',
  })))
  const slotStub = defineComponent((_, { slots }) => () => h('div', slots.default?.()))
  // The drawer's layer: its content is there while it is open.
  app.component('el-drawer', defineComponent({
    props: { modelValue: Boolean, destroyOnClose: Boolean },
    setup: (props, { slots }) => () => (props.modelValue ? h('div', { class: 'stub-drawer', 'data-destroy-on-close': String(props.destroyOnClose) }, slots.default?.()) : null),
  }))
  app.component('el-avatar', slotStub)
  app.component('el-button', slotStub)
  app.component('el-icon', slotStub)
  app.component('el-tag', slotStub)
  app.component('el-alert', slotStub)
  app.component('el-empty', slotStub)
  app.directive('loading', {})
  app.mount(container)
  await flush()
  return {
    container,
    unmount() {
      app.unmount()
      container.remove()
    },
  }
}

describe('a market plugin’s drawer', () => {
  afterEach(() => vi.restoreAllMocks())

  it('loads comments only after the comments tab is opened', async () => {
    apiMocks.fetchMarketPlugin.mockResolvedValue({ ...plugin, id: 15 })
    apiMocks.fetchMarketPluginVersions.mockResolvedValue([])
    apiMocks.fetchMarketPluginReadme.mockResolvedValue(null)
    readMarketComments.mockResolvedValue({ data: { messages: [], next_cursor: null }, session: null })

    const dialog = await mountDialog()
    expect(readMarketComments).not.toHaveBeenCalled()

    ;(dialog.container.querySelector('[data-tab="comments"]') as HTMLButtonElement).click()
    await flush()
    expect(readMarketComments).toHaveBeenCalledWith(15, expect.any(AbortSignal), undefined, undefined)
    dialog.unmount()
  })

  it('shows one section at a time under four section tabs, starting with what it is', async () => {
    apiMocks.fetchMarketPlugin.mockResolvedValue({ ...plugin, id: 15 })
    apiMocks.fetchMarketPluginVersions.mockResolvedValue([
      { id: 1, plugin_id: 15, version: '1.0.0', channel: 'stable', changelog: 'First', is_latest: true, yanked_at: null, yanked_reason: null, created_at: '2026-01-01T00:00:00Z' },
    ])
    apiMocks.fetchMarketPluginReadme.mockResolvedValue({ availability: 'available', content: 'Hello readme' })

    const drawer = await mountDialog()
    await flush()
    const tabs = [...drawer.container.querySelectorAll('[role="tab"]')]
    expect(tabs.map((tab) => tab.getAttribute('data-tab'))).toEqual(['readme', 'versions', 'comments', 'issues'])
    expect(drawer.container.querySelector('[role="tab"][aria-selected="true"]')?.getAttribute('data-tab')).toBe('readme')
    expect(drawer.container.querySelectorAll('[data-section]')).toHaveLength(1)
    expect(drawer.container.textContent).toContain('Hello readme')

    ;(drawer.container.querySelector('[data-tab="versions"]') as HTMLButtonElement).click()
    await flush()
    // The section that leaves fades out in place while the new one comes in; then only one is left.
    await vi.waitFor(() => expect(drawer.container.querySelectorAll('[data-section]')).toHaveLength(1))
    expect(drawer.container.querySelector('[role="tabpanel"]')?.getAttribute('aria-labelledby')).toBe('market-plugin-tab-versions')
    const panel = drawer.container.querySelector('[data-section]')!
    expect(panel.getAttribute('data-section')).toBe('versions')
    expect(panel.querySelectorAll('.market-plugin-detail__version')).toHaveLength(1)
    // Dates follow the app's language, whatever the browser's is (the day itself is the local one).
    const shown = panel.querySelector('.market-plugin-detail__version time')?.textContent
    expect(shown).toBe(new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium' }).format(new Date('2026-01-01T00:00:00Z')))
    expect(shown).toMatch(/^\d{4}年\d{1,2}月\d{1,2}日$/)
    expect(drawer.container.textContent).not.toContain('Hello readme')
    drawer.unmount()
  })

  it('keeps the comments it opened while the drawer stays open, and starts over on the next opening', async () => {
    apiMocks.fetchMarketPlugin.mockResolvedValue({ ...plugin, id: 15 })
    apiMocks.fetchMarketPluginVersions.mockResolvedValue([])
    apiMocks.fetchMarketPluginReadme.mockResolvedValue(null)
    readMarketComments.mockReset().mockResolvedValue({ data: { messages: [], next_cursor: null }, session: null })
    const visible = ref(true)
    const drawer = await mountDialog(visible)
    // Closed, nothing of it stays mounted (no list reading in the background).
    expect(drawer.container.querySelector('.stub-drawer')?.getAttribute('data-destroy-on-close')).toBe('true')
    const go = async (tab: string) => {
      ;(drawer.container.querySelector(`[data-tab="${tab}"]`) as HTMLButtonElement).click()
      await flush()
      await vi.waitFor(() => expect(drawer.container.querySelectorAll('[data-section]')).toHaveLength(1))
    }
    await go('comments')
    expect(readMarketComments).toHaveBeenCalledTimes(1)
    const list = drawer.container.querySelector('[data-section="comments"]')!.firstElementChild
    await go('versions')
    await go('comments')
    // The same list, not a new one reading again: a comment sent meanwhile stays in it.
    expect(readMarketComments).toHaveBeenCalledTimes(1)
    expect(drawer.container.querySelector('[data-section="comments"]')!.firstElementChild).toBe(list)

    visible.value = false
    await flush()
    visible.value = true
    await flush()
    await go('comments')
    expect(readMarketComments).toHaveBeenCalledTimes(2)
    drawer.unmount()
  })
})

