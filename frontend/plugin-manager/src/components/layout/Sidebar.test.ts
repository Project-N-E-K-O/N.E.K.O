// @vitest-environment happy-dom

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { getByRole, queryByRole } from '@testing-library/dom'
import { createPinia, setActivePinia } from 'pinia'
import Sidebar from './Sidebar.vue'
import { acquireSidebarGuideReveal } from '@/composables/useSidebarRuntimeState'
import { pendingPluginUpdates } from './pluginUpdateSignal'

/**
 * The sidebar has the four entries (familiars, plugins, knowledge, settings) and the developer
 * center below them. Which one is lit follows the page's entry (consoleNav.ts); the main program's
 * guide moves its cursor onto the plugins entry by `data-yui-guide-id="sidebar-plugins"`.
 */

vi.mock('@/i18n', () => ({
  getLocale: () => 'en-US',
  i18n: { global: { t: (key: string) => key, locale: { value: 'en-US' } } },
}))
const route = vi.hoisted(() => ({ name: 'Home' as string, path: '/', query: {} as Record<string, string>, meta: { section: 'familiars' } as Record<string, unknown> }))
const push = vi.hoisted(() => vi.fn())
vi.mock('vue-router', () => ({ useRoute: () => route, useRouter: () => ({ push }) }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
const getPluginSummaries = vi.hoisted(() => vi.fn(async () => ({ plugins: [], message: '' })))
vi.mock('@/api/plugins', () => ({
  getPlugins: vi.fn(), getPlugin: vi.fn(), getPluginSummaries, getPluginStatus: vi.fn(),
  startPlugin: vi.fn(), stopPlugin: vi.fn(), reloadPlugin: vi.fn(), reloadAllPlugins: vi.fn(),
  refreshPluginsRegistry: vi.fn(), setPluginAutoStart: vi.fn(),
}))
const flash = vi.hoisted(() => vi.fn())
vi.mock('@/motion/nkFlash', () => ({ nkFlash: flash }))

const goTo = (name: string, path: string, section: string, query: Record<string, string> = {}) => {
  Object.assign(route, { name, path, query, meta: { section } })
}

async function mountSidebar(): Promise<{ container: HTMLDivElement; unmount: () => void }> {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const pinia = createPinia()
  setActivePinia(pinia)
  const app = createApp(Sidebar)
  app.use(pinia)
  app.mount(container)
  for (let index = 0; index < 3; index += 1) {
    await Promise.resolve()
    await nextTick()
  }
  return { container, unmount: () => { app.unmount(); container.remove() } }
}

describe('Sidebar navigation', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    goTo('Home', '/', 'familiars')
    push.mockReset().mockImplementation(async (to: string) => {
      // The pages the entries lead to, as the router would land on them.
      const [path, query] = to.split('?')
      const tab = new URLSearchParams(query ?? '').get('tab')
      if (path === '/') goTo('Home', '/', 'familiars')
      else if (path === '/plugins') goTo('PluginList', '/plugins', 'plugins')
      else if (path === '/knowledge') goTo('KnowledgeManager', '/knowledge', 'knowledge')
      else if (path === '/dev') goTo('DevCenter', '/dev', 'developer')
      else if (path === '/settings') goTo('SettingsCommon', path, 'settings')
      else if (path === '/familiars/runtime') goTo('FamiliarRuntime', path, 'developer', tab ? { tab } : {})
    })
    flash.mockReset()
    const saved = new Map<string, string>()
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => saved.get(key) ?? null,
      setItem: (key: string, value: string) => saved.set(key, value),
      removeItem: (key: string) => saved.delete(key),
    })
  })

  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); pendingPluginUpdates.value = 0 })

  it('has the four entries in order and the developer center apart below them', async () => {
    const mounted = await mountSidebar()
    const entries = [...mounted.container.querySelectorAll<HTMLElement>('.sidebar-nav .nav-item')].map((item) => item.dataset.section)
    expect(entries).toEqual(['familiars', 'plugins', 'knowledge', 'settings'])
    const foot = mounted.container.querySelector('.sidebar-foot')!
    expect(getByRole(foot as HTMLElement, 'button', { name: 'nav.developer' }).dataset.section).toBe('developer')
    // No customizing and no "More": four entries need neither.
    expect(mounted.container.textContent).not.toContain('nav.customizeSidebar')
    expect(mounted.container.textContent).not.toContain('nav.moreGroup')
    mounted.unmount()
  })

  it('reads the plugins once at start: the plugins’ head counts them and the developer center lists the adapters', async () => {
    getPluginSummaries.mockClear()
    const mounted = await mountSidebar()
    expect(getPluginSummaries).toHaveBeenCalledTimes(1)
    mounted.unmount()
  })

  it('keeps the plugins entry where the main program’s guide looks for it', async () => {
    const mounted = await mountSidebar()
    const plugins = getByRole(mounted.container, 'button', { name: 'nav.pluginsSection' })
    expect(plugins.getAttribute('data-yui-guide-id')).toBe('sidebar-plugins')
    expect(mounted.container.querySelectorAll('[data-yui-guide-id]')).toHaveLength(1)
    mounted.unmount()
  })

  it('lights the entry of the page shown, the pages opened from it included', async () => {
    const cases: Array<[string, string, string, Record<string, string>, string]> = [
      ['Home', '/', 'familiars', {}, 'nav.familiars'],
      ['Commissions', '/familiars/commissions', 'familiars', {}, 'nav.familiars'],
      ['CommissionDetail', '/familiars/commissions/c1', 'familiars', {}, 'nav.familiars'],
      ['FamiliarRuntime', '/familiars/runtime', 'developer', { tab: 'cron' }, 'nav.familiars'],
      ['PluginDetail', '/plugins/demo', 'plugins', {}, 'nav.pluginsSection'],
      ['PrivacyOverview', '/plugins/_privacy', 'plugins', {}, 'nav.pluginsSection'],
      ['SettingsCommon', '/settings', 'settings', {}, 'nav.settings'],
      ['SettingsAdvanced', '/settings/advanced', 'settings', {}, 'nav.settings'],
      ['Runs', '/runs', 'developer', {}, 'nav.developer'],
      ['FamiliarRuntime', '/familiars/runtime', 'developer', {}, 'nav.developer'],
      ['ModelApi', '/model-api', 'developer', {}, 'nav.developer'],
    ]
    for (const [name, path, section, query, lit] of cases) {
      goTo(name, path, section, query)
      const mounted = await mountSidebar()
      const current = [...mounted.container.querySelectorAll('[aria-current="page"]')]
      expect(current.map((item) => item.getAttribute('aria-label')), `${path} ${JSON.stringify(query)}`).toEqual([lit])
      mounted.unmount()
    }
  })

  it('leads to an entry’s first tab and lights it, without leaving a tab of the entry that is shown', async () => {
    const mounted = await mountSidebar()
    getByRole(mounted.container, 'button', { name: 'nav.settings' }).click()
    await vi.waitFor(() => expect(push).toHaveBeenCalledWith('/settings'))
    await vi.waitFor(() => expect(flash).toHaveBeenCalledTimes(1))
    expect(flash.mock.calls[0][0].getAttribute('aria-label')).toBe('nav.settings')

    // Already on one of the settings' tabs: nothing happens.
    goTo('SettingsAdvanced', '/settings/advanced', 'settings')
    push.mockClear()
    getByRole(mounted.container, 'button', { name: 'nav.settings' }).click()
    await nextTick()
    expect(push).not.toHaveBeenCalled()

    // From a plugin's own page, the plugins entry leads back to the list (no second lighting).
    goTo('PluginDetail', '/plugins/demo', 'plugins')
    flash.mockClear()
    getByRole(mounted.container, 'button', { name: 'nav.pluginsSection' }).click()
    await vi.waitFor(() => expect(push).toHaveBeenCalledWith('/plugins'))
    await nextTick()
    expect(flash).not.toHaveBeenCalled()

    getByRole(mounted.container, 'button', { name: 'nav.developer' }).click()
    await vi.waitFor(() => expect(push).toHaveBeenCalledWith('/dev'))
    mounted.unmount()
  })

  it('does not light an entry the navigation never reached', async () => {
    push.mockImplementation(async () => new Error('aborted'))
    const mounted = await mountSidebar()
    getByRole(mounted.container, 'button', { name: 'nav.knowledge' }).click()
    await vi.waitFor(() => expect(push).toHaveBeenCalledWith('/knowledge'))
    await nextTick()
    expect(flash).not.toHaveBeenCalled()
    mounted.unmount()
  })

  it('collapses to an icon rail on the desktop and remembers it; the icons still have names', async () => {
    let mounted = await mountSidebar()
    const toggle = getByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' })
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    toggle.click()
    await nextTick()
    expect(getByRole(mounted.container, 'button', { name: 'nav.expandSidebar' }).getAttribute('aria-expanded')).toBe('false')
    expect(mounted.container.querySelector('.sidebar')!.classList.contains('sidebar--collapsed')).toBe(true)
    expect(getByRole(mounted.container, 'button', { name: 'nav.pluginsSection' }).getAttribute('title')).toBe('nav.pluginsSection')
    expect(getByRole(mounted.container, 'button', { name: 'nav.developer' }).getAttribute('title')).toBe('nav.developer')
    mounted.unmount()

    mounted = await mountSidebar()
    expect(getByRole(mounted.container, 'button', { name: 'nav.expandSidebar' }).getAttribute('aria-expanded')).toBe('false')
    mounted.unmount()
  })

  it('shows the names while a guide points at the entries, then goes back to the rail', async () => {
    const mounted = await mountSidebar()
    getByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' }).click()
    await nextTick()
    const release = acquireSidebarGuideReveal()
    await nextTick()
    expect(mounted.container.querySelector('.sidebar')!.classList.contains('sidebar--collapsed')).toBe(false)
    release()
    await nextTick()
    expect(mounted.container.querySelector('.sidebar')!.classList.contains('sidebar--collapsed')).toBe(true)
    mounted.unmount()
  })

  it('uses the icon rail in a narrow window, keeps the desktop choice and moves focus off the handle', async () => {
    const media = new EventTarget() as MediaQueryList
    Object.defineProperty(media, 'matches', { value: false, writable: true })
    vi.spyOn(window, 'matchMedia').mockReturnValue(media)
    const mounted = await mountSidebar()
    getByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' }).focus()
    Object.assign(media, { matches: true })
    media.dispatchEvent(Object.assign(new Event('change'), { matches: true }))
    await nextTick()
    expect(queryByRole(mounted.container, 'button', { name: 'nav.expandSidebar' })).toBeNull()
    expect(queryByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' })).toBeNull()
    expect(getByRole(mounted.container, 'button', { name: 'nav.familiars' }).getAttribute('title')).toBe('nav.familiars')
    expect(document.activeElement).toBe(getByRole(mounted.container, 'button', { name: 'nav.familiars' }))
    Object.assign(media, { matches: false })
    media.dispatchEvent(Object.assign(new Event('change'), { matches: false }))
    await nextTick()
    expect(getByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' }).getAttribute('aria-expanded')).toBe('true')
    mounted.unmount()
  })

  it('still collapses and expands when storage is refused', async () => {
    vi.stubGlobal('localStorage', {
      getItem: () => { throw new DOMException('Access denied', 'SecurityError') },
      setItem: () => { throw new DOMException('Access denied', 'SecurityError') },
    })
    const mounted = await mountSidebar()
    getByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' }).click()
    await nextTick()
    expect(getByRole(mounted.container, 'button', { name: 'nav.expandSidebar' }).getAttribute('aria-expanded')).toBe('false')
    getByRole(mounted.container, 'button', { name: 'nav.expandSidebar' }).click()
    await nextTick()
    expect(getByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' })).toBeTruthy()
    mounted.unmount()
  })

  it('puts a small dot on the plugins entry while updates wait, and says so to a screen reader', async () => {
    const mounted = await mountSidebar()
    const plugins = () => mounted.container.querySelector<HTMLElement>('.nav-item[data-section="plugins"]')!
    expect(plugins().querySelector('[data-testid="nav-updates-dot"]')).toBeNull()
    expect(plugins().getAttribute('aria-label')).toBe('nav.pluginsSection')

    pendingPluginUpdates.value = 2
    await nextTick()
    expect(plugins().querySelector('[data-testid="nav-updates-dot"]')).not.toBeNull()
    expect(plugins().getAttribute('aria-label')).toBe('nav.pluginsSection · console.pluginsHaveUpdates')
    expect(mounted.container.querySelectorAll('[data-testid="nav-updates-dot"]')).toHaveLength(1)

    pendingPluginUpdates.value = 0
    await nextTick()
    expect(plugins().querySelector('[data-testid="nav-updates-dot"]')).toBeNull()
    mounted.unmount()
  })
})

