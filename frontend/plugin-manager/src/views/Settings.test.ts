// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick, reactive } from 'vue'
import type { Component } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus from 'element-plus'
import power from '@/i18n/power/en-US'
import words from '@/i18n/settings-console/en-US'
import { ADVANCED_CARDS, COMMON_CARDS, cardElementId } from '@/components/settings/cards'
import SettingsAdvanced from './SettingsAdvanced.vue'
import SettingsCommon from './SettingsCommon.vue'

/** The settings' two pages: every card is there under its name in the list, and a link to a card opens at it. */

const stub = vi.hoisted(() => (id: string) => Promise.all([import('vue'), import('@/components/console/SettingCard.vue')]).then(([vue, card]) => ({
  __esModule: true,
  default: vue.defineComponent({ render: () => vue.h(card.default, { id: `set-${id}`, title: id }) }),
})))
vi.mock('@/components/settings/PowerSwitchCard.vue', () => stub('power'))
vi.mock('@/components/power/BuiltinTab.vue', () => stub('builtin'))
vi.mock('@/components/power/PermissionsTab.vue', () => stub('permissions'))
vi.mock('@/components/settings/PluginPushCard.vue', () => stub('pushes'))
vi.mock('@/components/power/UsageLimitCard.vue', () => stub('usage'))
vi.mock('@/components/power/PlacesTab.vue', () => stub('storage'))
vi.mock('@/components/power/SettingChangesTab.vue', () => stub('changes'))
vi.mock('@/components/power/RoleModelsTab.vue', () => stub('models'))
vi.mock('@/components/power/WindowTab.vue', () => stub('context'))
vi.mock('@/components/power/ChannelsTab.vue', () => stub('channels'))
vi.mock('@/components/power/RemoteUnlockCard.vue', () => stub('remote'))
vi.mock('@/components/power/McpCard.vue', () => stub('tools'))
vi.mock('@/components/power/LandingCard.vue', () => stub('projects'))
vi.mock('@/components/settings/MirrorsCard.vue', () => stub('mirrors'))
const state = vi.hoisted(() => ({ route: { path: '/settings', hash: '' } }))
vi.mock('vue-router', () => ({ useRoute: () => state.route }))

let cleanup = () => {}
afterEach(() => { cleanup(); cleanup = () => {}; vi.restoreAllMocks() })
beforeEach(() => {
  state.route = reactive({ path: '/settings', hash: '' })
  // Nothing is laid out here: every card counts as shown.
  vi.spyOn(Element.prototype, 'getClientRects').mockReturnValue([{}] as unknown as DOMRectList)
})
const scrolled: ScrollToOptions[] = []
const flush = async () => {
  for (let i = 0; i < 6; i++) { await Promise.resolve(); await nextTick() }
  await new Promise((resolve) => requestAnimationFrame(resolve))
  await nextTick()
}

async function mount(page: Component) {
  scrolled.length = 0
  // What scrolls around the page in the console.
  const main = document.createElement('main')
  main.className = 'app-main'
  main.scrollTo = ((options: ScrollToOptions) => { scrolled.push(options) }) as typeof main.scrollTo
  document.body.append(main)
  const app = createApp({ render: () => h(page) })
  app.use(ElementPlus)
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { power } } }))
  app.mount(main)
  cleanup = () => { app.unmount(); main.remove() }
  await flush()
  return main
}
const list = (root: HTMLElement) => [...root.querySelectorAll<HTMLElement>('.page-nav__btn')]
const marked = (root: HTMLElement) => root.querySelector('.page-nav__btn[aria-current="location"]')?.getAttribute('data-nav')

describe('the settings’ pages', () => {
  it.each([['common', SettingsCommon, COMMON_CARDS], ['advanced', SettingsAdvanced, ADVANCED_CARDS]] as const)(
    'has a card for each part listed beside the %s page, in the same order',
    async (_name, page, cards) => {
      const root = await mount(page)
      expect([...root.querySelectorAll('.setting-card')].map((card) => card.id)).toEqual(cards.map(cardElementId))
      expect(list(root).map((button) => button.textContent)).toEqual(cards.map((id) => words.cards[id]))
      expect(list(root).map((button) => button.dataset.nav)).toEqual(cards.map(cardElementId))
    },
  )

  it('opens at the card a link names, at once, and marks it', async () => {
    state.route.hash = '#changes'
    const root = await mount(SettingsCommon)
    expect(scrolled.at(-1)?.behavior).toBe('auto')
    expect(marked(root)).toBe('set-changes')
  })

  it('goes to the card of another link while it is open, and nowhere for one it does not know', async () => {
    const root = await mount(SettingsCommon)
    expect(scrolled).toEqual([])
    state.route.hash = '#nothing'
    await flush()
    expect(scrolled).toEqual([])
    state.route.hash = '#storage'
    await flush()
    expect(scrolled).toHaveLength(1)
    expect(marked(root)).toBe('set-storage')
  })

  it('does not move the page that comes in while it fades out itself', async () => {
    await mount(SettingsCommon)
    state.route.path = '/settings/advanced'
    state.route.hash = '#usage'
    await flush()
    expect(scrolled).toEqual([])
  })

  it('stays at the card of a link while the page above it is still loading in, until the person scrolls', async () => {
    let grow = () => {}
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { grow = callback }
      observe() {}
      disconnect() {}
    })
    state.route.hash = '#changes'
    await mount(SettingsCommon)
    const before = scrolled.length
    grow()
    expect(scrolled.length).toBe(before + 1)
    // On its way out: what it stayed at is not its to scroll to any more.
    state.route.path = '/plugins'
    await flush()
    grow()
    expect(scrolled.length).toBe(before + 1)
    state.route.path = '/settings'
    await flush()
    window.dispatchEvent(new Event('wheel'))
    grow()
    expect(scrolled.length).toBe(before + 1)
    vi.unstubAllGlobals()
  })

  it('lets go of a part chosen in the list once the person scrolls, over the list included, but not by pressing its names', async () => {
    let grow = () => {}
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { grow = callback }
      observe() {}
      disconnect() {}
    })
    const root = await mount(SettingsCommon)
    const button = list(root)[3]!
    button.click()
    const stays = () => { const before = scrolled.length; grow(); return scrolled.length > before }
    expect(stays()).toBe(true)
    button.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    button.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    expect(stays()).toBe(true)
    // A wheel over the list goes on to the page at the list's end; so do the arrow keys.
    button.dispatchEvent(new Event('wheel', { bubbles: true }))
    expect(stays()).toBe(false)
    button.click()
    button.dispatchEvent(new KeyboardEvent('keydown', { key: 'PageDown', bubbles: true }))
    expect(stays()).toBe(false)
    vi.unstubAllGlobals()
  })

  it('keeps the line beside the current part when the list itself was scrolled', async () => {
    const root = await mount(SettingsCommon)
    const nav = root.querySelector('.page-nav') as HTMLElement
    Object.defineProperty(nav, 'scrollTop', { value: 40 })
    list(root)[2]!.click()
    await flush()
    expect((root.querySelector('.page-nav__ink') as HTMLElement).style.transform).toBe('translate(0, 40px)')
  })

  it('goes to a part when it is chosen in the list, smoothly', async () => {
    const root = await mount(SettingsCommon)
    list(root)[5]!.click()
    await flush()
    expect(scrolled.at(-1)?.behavior).toBe('smooth')
    expect(marked(root)).toBe('set-storage')
  })
})
