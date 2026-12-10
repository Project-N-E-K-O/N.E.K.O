// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick } from 'vue'
import Header from './Header.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
const themeToggleSpy = vi.hoisted(() => vi.fn())
vi.mock('@/composables/useDarkMode', async () => {
  const { ref } = await import('vue')
  return {
    useDarkMode: () => ({
      isDark: ref(false),
      palette: ref('qingchuang'),
      setDarkMode: vi.fn(),
      toggleDarkMode: themeToggleSpy,
      setPalette: vi.fn(),
    }),
  }
})
vi.mock('@/components/common/LanguageSwitcher.vue', () => ({ default: { render: () => h('span', { 'data-testid': 'language-switcher' }) } }))

let cleanup = () => {}
function mountHeader() {
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(Header)
  app.component('ElIcon', defineComponent({ setup: (_, { slots }) => () => h('span', slots.default?.()) }))
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  return root
}
afterEach(() => { cleanup(); cleanup = () => {}; vi.clearAllMocks() })

describe('the titlebar’s language and day/night', () => {
  it('toggles between 晴窗 and 星辉 with a single lightweight button click', async () => {
    const root = mountHeader()
    const themeBtn = root.querySelector('[data-testid="theme-switcher"]') as HTMLButtonElement
    expect(themeBtn).toBeTruthy()
    expect(themeBtn.getAttribute('aria-label')).toBe('common.switchToDark')
    expect(themeBtn.hasAttribute('aria-pressed')).toBe(false)
    themeBtn.click()
    await nextTick()
    expect(themeToggleSpy).toHaveBeenCalledOnce()
  })

  it('has the language and day/night only: refreshing the plugins moved to the plugin list', () => {
    // The plugin list's "More" menu refreshes; after the service comes back the console reads the
    // plugins again by itself (useReconnectRefresh.test.ts).
    const root = mountHeader()
    expect(root.querySelector('[data-testid="language-switcher"]')).not.toBeNull()
    expect(root.querySelectorAll('button')).toHaveLength(1)
    expect(root.querySelector('[aria-label="common.refresh"]')).toBeNull()
  })
})
