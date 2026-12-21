// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, createApp, defineComponent, h, nextTick, provide, ref } from 'vue'
import type { Ref } from 'vue'
import ElementPlus from 'element-plus'
import { createI18n } from 'vue-i18n'
import power from '@/i18n/power/en-US'
import { CONSOLE_PLACE, type ConsolePlace } from '@/components/layout/consoleNav'
import FamiliarRuntime from './FamiliarRuntime.vue'

/**
 * The runtime page's tabs are spread over two entries of the console: the schedule under the familiars,
 * the runtime itself and its plugins in the developer center (what were settings are cards of the
 * settings' pages now, see settingsLinks.test.ts). Under a head, the head's tab chooses; once the head
 * moved on to a tab of another page, this page is on its way out and keeps showing the tab it was
 * opened on (not an empty one while it fades).
 */

const stub = vi.hoisted(() => (name: string) => import('vue').then(({ defineComponent: define, h: render }) => ({
  __esModule: true,
  default: define({ name, render: () => render('div', { 'data-stub': name }, name) }),
})))
vi.mock('@/components/power/DshPluginsTab.vue', () => stub('plugins'))
vi.mock('@/components/power/RuntimeTab.vue', () => stub('runtime'))
vi.mock('@/components/power/CronTab.vue', () => stub('cron'))
const route = vi.hoisted(() => ({ query: {} as Record<string, string> }))
const replace = vi.hoisted(() => vi.fn())
vi.mock('vue-router', () => ({ useRoute: () => route, useRouter: () => ({ replace }) }))

let cleanup = () => {}
afterEach(() => { cleanup(); cleanup = () => {} })
beforeEach(() => { route.query = {}; replace.mockReset() })

async function flush() { for (let i = 0; i < 8; i++) { await Promise.resolve(); await nextTick() } }

async function mount(place: Ref<ConsolePlace> | null) {
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(defineComponent({
    setup() {
      if (place) provide(CONSOLE_PLACE, computed(() => place.value))
      return () => h(FamiliarRuntime)
    },
  }))
  app.use(ElementPlus)
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { power } } }))
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  await flush()
  return root
}
/** The page's own row of tabs (el-tabs renders a lazy pane only once it was opened). */
const tabNames = (root: HTMLElement) => [...root.querySelectorAll<HTMLElement>('.el-tabs__item')].map((tab) => tab.id.replace('tab-', ''))
/** The tab pane shown (el-tabs hides the others with display: none). */
const shown = (root: HTMLElement) => [...root.querySelectorAll<HTMLElement>('.el-tab-pane')]
  .filter((pane) => pane.style.display !== 'none').map((pane) => pane.id.replace('pane-', ''))

describe('the runtime page under the console’s heads', () => {
  it('shows the schedule under the familiars’ head, without its own heading and tabs', async () => {
    const root = await mount(ref<ConsolePlace>({ section: 'familiars', tab: 'cron' }))
    expect(shown(root)).toEqual(['cron'])
    expect(root.querySelector('.page-heading')).toBeNull()
    expect(root.querySelector('.runtime-tabs--bare')).not.toBeNull()
    // The developer center's two tabs are not among the familiars' panes.
    expect(root.querySelector('#pane-runtime')).toBeNull()
    expect(root.querySelector('#pane-plugins')).toBeNull()
  })

  it('keeps the schedule while it fades out after the familiars’ head moved on', async () => {
    const place = ref<ConsolePlace>({ section: 'familiars', tab: 'cron' })
    const root = await mount(place)
    expect(shown(root)).toEqual(['cron'])
    place.value = { section: 'familiars', tab: 'rules' }
    await flush()
    expect(shown(root)).toEqual(['cron'])
  })

  it('is the page it always was in the developer center, with the runtime and its plugins only', async () => {
    route.query = { tab: 'plugins' }
    const root = await mount(ref<ConsolePlace>({ section: 'developer', tab: null }))
    expect(root.querySelector('.page-heading')).not.toBeNull()
    expect(tabNames(root)).toEqual(['runtime', 'plugins'])
    expect(shown(root)).toEqual(['plugins'])
  })

  it('is the whole page outside the console (a link straight to it, a test)', async () => {
    route.query = { tab: 'plugins' }
    const root = await mount(null)
    expect(root.querySelector('.page-heading')).not.toBeNull()
    expect(tabNames(root)).toEqual(['runtime', 'plugins', 'cron'])
    expect(shown(root)).toEqual(['plugins'])
  })
})
