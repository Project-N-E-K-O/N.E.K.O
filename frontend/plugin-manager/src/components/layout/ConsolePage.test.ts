// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Teleport, createApp, defineComponent, h, nextTick, onBeforeUnmount, ref } from 'vue'
import type { Ref } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import router from '@/router'
import { usePluginStore } from '@/stores/plugin'
import { flipPower, powerEnabled } from '@/composables/usePowerState'
import ConsolePage from './ConsolePage.vue'
import { useConsoleEmbedded, useConsoleHead } from './consoleNav'

/**
 * Under the titlebar: an entry's head and tabs above its old pages (their own heading left out),
 * or a page opened from an entry as it was, the developer center's with a way back.
 */

vi.mock('vue-i18n', async (original) => ({
  ...await original<typeof import('vue-i18n')>(),
  useI18n: () => ({ t: (key: string, named?: Record<string, unknown>) => (named ? `${key} ${JSON.stringify(named)}` : key) }),
}))

let cleanup = () => {}
afterEach(() => { cleanup(); cleanup = () => {}; powerEnabled.value = null; flipPower.value = null })

const embeddedSeen: Ref<boolean | null> = ref(null)
const OldPage = defineComponent({
  setup() {
    const embedded = useConsoleEmbedded()
    return () => {
      embeddedSeen.value = embedded.value
      return h('div', { class: 'old-page' }, embedded.value ? 'body' : [h('h1', 'own heading'), 'body'])
    }
  },
})

/** A page that says where things stand in the head, and puts a button of its own there. */
const pageStatus = ref<string | null>('3 busy, 1 waiting for you')
const SayingPage = defineComponent({
  setup() {
    const head = useConsoleHead()
    const sync = () => { if (head) head.status.value = pageStatus.value }
    sync()
    onBeforeUnmount(() => { if (head) head.status.value = null })
    return () => {
      sync()
      return h('div', { class: 'saying-page' }, [
        h(Teleport, { to: head?.actions.value ?? 'body', disabled: !head?.actions.value }, [h('button', { 'data-testid': 'page-button' }, 'Summon')]),
        'body',
      ])
    }
  },
})

async function mount(path: string, prepare?: () => void, page = OldPage) {
  const root = document.createElement('div')
  document.body.append(root)
  const pinia = createPinia()
  setActivePinia(pinia)
  prepare?.()
  const route = router.resolve(path)
  const app = createApp({ render: () => h(ConsolePage, { route }, { default: () => h(page) }) })
  app.use(pinia)
  app.component('RouterLink', defineComponent({
    props: { to: { type: String, required: true }, custom: Boolean },
    setup(props, { slots }) { return () => slots.default?.({ href: props.to, navigate: () => {} }) },
  }))
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  await nextTick()
  await nextTick()
  return root
}

describe('the console page', () => {
  it('puts an entry’s head and tabs over its tab, and leaves the old page’s heading out', async () => {
    const root = await mount('/familiars/commissions')
    expect(root.querySelector('.console-head__title')?.textContent).toBe('nav.familiars')
    expect(root.querySelector('[data-testid="console-status"]')?.textContent).toBe('console.familiarsStatus')
    const tabs = [...root.querySelectorAll<HTMLAnchorElement>('.console-tabs__tab')]
    expect(tabs.map((tab) => [tab.dataset.tab, tab.getAttribute('href')])).toEqual([
      ['now', '/'], ['commissions', '/familiars/commissions'], ['cron', '/familiars/runtime?tab=cron'], ['rules', '/familiars/space'],
    ])
    expect(root.querySelector('[aria-current="page"]')?.getAttribute('data-tab')).toBe('commissions')
    expect(embeddedSeen.value).toBe(true)
    expect(root.querySelector('.old-page h1')).toBeNull()
    expect(root.querySelector('.console-page--staged')).not.toBeNull()
    expect(root.querySelector('.console-page--wide')).toBeNull()
  })

  it('says what the home page says of where things stand, and the entry’s own line on its other tabs', async () => {
    let root = await mount('/', undefined, SayingPage)
    expect(root.querySelector('[data-testid="console-status"]')?.textContent).toBe('3 busy, 1 waiting for you')
    // The page’s button is in the head, beside that line.
    expect(root.querySelector('.console-head__actions [data-testid="page-button"]')).not.toBeNull()
    // Nothing said yet (the board not read): the entry’s own line.
    pageStatus.value = null
    cleanup()
    root = await mount('/', undefined, SayingPage)
    expect(root.querySelector('[data-testid="console-status"]')?.textContent).toBe('console.familiarsStatus')
    pageStatus.value = '3 busy, 1 waiting for you'
    cleanup()
    // On another tab of the entry, what a page says there is not the home page’s line.
    root = await mount('/familiars/commissions', undefined, SayingPage)
    expect(root.querySelector('[data-testid="console-status"]')?.textContent).toBe('console.familiarsStatus')
    cleanup()
    // NekoPower off: they sleep, whatever the page says.
    root = await mount('/', () => { powerEnabled.value = false }, SayingPage)
    expect(root.querySelector('[data-testid="console-status"]')?.textContent).toBe('console.familiarsStatusOff')
  })

  it('says the familiars sleep while NekoPower is off', async () => {
    const root = await mount('/', () => { powerEnabled.value = false })
    expect(root.querySelector('[data-testid="console-status"]')?.textContent).toBe('console.familiarsStatusOff')
  })

  it('offers to wake them while they sleep, and only on their own pages', async () => {
    const wake = (root: HTMLElement) => root.querySelector<HTMLElement>('[data-testid="console-wake"]')
    for (const on of [true, null]) {
      expect(wake(await mount('/', () => { powerEnabled.value = on }))).toBeNull()
      cleanup()
    }
    expect(wake(await mount('/plugins', () => { powerEnabled.value = false }))).toBeNull()
    cleanup()
    const flip = vi.fn(async () => { powerEnabled.value = true; return '' })
    flipPower.value = flip
    const root = await mount('/familiars/commissions', () => { powerEnabled.value = false })
    wake(root)!.click()
    expect(flip).toHaveBeenCalledExactlyOnceWith(true)
    for (let index = 0; index < 4; index += 1) await nextTick()
    expect(wake(root)).toBeNull()
  })

  it('counts the plugins once both what is installed and what runs were read', async () => {
    let root = await mount('/plugins')
    expect(root.querySelector('.console-head__title')?.textContent).toBe('nav.pluginsSection')
    expect(root.querySelector('[data-testid="console-status"]')).toBeNull()
    cleanup()
    root = await mount('/plugins/_privacy', () => {
      const store = usePluginStore()
      store.pluginSummaries = [
        { id: 'a', type: 'plugin', status: 'running' }, { id: 'b', type: 'plugin', status: 'stopped' }, { id: 'c', type: 'adapter', status: 'running' },
      ] as never
      store.pluginSummarySnapshotLoaded = true
      store.pluginStatusSnapshotLoaded = true
    })
    expect(root.querySelector('[data-testid="console-status"]')?.textContent).toBe('console.pluginsStatus {"count":3,"running":2}')
    expect(root.querySelector('[aria-current="page"]')?.getAttribute('data-tab')).toBe('privacy')
    // The plugins are on the stage like every entry, so their head lines up with the others'.
    expect(root.querySelector('.console-page--staged')).not.toBeNull()
    expect(root.querySelector('.console-page--wide')).toBeNull()
  })

  it('adds the plugins that stopped by an error to the count, and says nothing on the market', async () => {
    const plugins = () => {
      const store = usePluginStore()
      store.pluginSummaries = [
        { id: 'a', type: 'plugin', status: 'running' }, { id: 'b', type: 'plugin', status: 'crashed' },
        { id: 'c', type: 'plugin', status: 'load_failed' }, { id: 'd', type: 'plugin', status: 'stopped' },
      ] as never
      store.pluginSummarySnapshotLoaded = true
      store.pluginStatusSnapshotLoaded = true
    }
    let root = await mount('/plugins', plugins)
    expect(root.querySelector('[data-testid="console-status"]')?.textContent)
      .toBe('console.pluginsStatusFailed {"count":4,"running":1,"failed":2}')
    cleanup()
    root = await mount('/market', plugins)
    expect(root.querySelector('[data-testid="console-status"]')).toBeNull()
  })

  it('puts the tab’s own buttons in the head, and none on a tab without them', async () => {
    let root = await mount('/plugins')
    expect(root.querySelector('.console-head__actions')?.getAttribute('data-head-actions')).toBe('installed')
    cleanup()
    root = await mount('/market')
    expect(root.querySelector('.console-head__actions')?.getAttribute('data-head-actions')).toBe('market')
    cleanup()
    // The place stays (a page may teleport its buttons there), empty and hidden.
    root = await mount('/plugins/_privacy')
    expect(root.querySelector('.console-head__actions')?.hasAttribute('data-head-actions')).toBe(false)
    expect(root.querySelector('.console-head__actions')?.children).toHaveLength(0)
    cleanup()
    root = await mount('/familiars/commissions')
    expect(root.querySelector('.console-head__actions')?.hasAttribute('data-head-actions')).toBe(false)
    expect(root.querySelector('.console-head__actions')?.children).toHaveLength(0)
  })

  it('shows no row of tabs for an entry of one page', async () => {
    const root = await mount('/dev')
    expect(root.querySelector('.console-head__title')?.textContent).toBe('nav.developer')
    expect(root.querySelector('.console-tabs')).toBeNull()
    expect(embeddedSeen.value).toBe(true)
  })

  it('has the knowledge base’s three tabs in the head’s row, its buttons on each, and the line its page says', async () => {
    let root = await mount('/knowledge?tab=packs')
    const tabs = [...root.querySelectorAll<HTMLAnchorElement>('.console-tabs__tab')]
    expect(tabs.map((tab) => [tab.dataset.tab, tab.getAttribute('href')])).toEqual([
      ['overview', '/knowledge'], ['entries', '/knowledge?tab=entries'], ['packs', '/knowledge?tab=packs'],
    ])
    expect(root.querySelector('[aria-current="page"]')?.getAttribute('data-tab')).toBe('packs')
    expect(root.querySelector('[data-testid="console-status"]')?.textContent).toBe('console.knowledgeStatus')
    for (const path of ['/knowledge', '/knowledge?tab=entries', '/knowledge?tab=packs']) {
      cleanup()
      root = await mount(path)
      expect(root.querySelector('.console-head__actions')?.hasAttribute('data-head-actions'), path).toBe(true)
    }
    cleanup()
    root = await mount('/knowledge?tab=packs', undefined, SayingPage)
    expect(root.querySelector('[data-testid="console-status"]')?.textContent).toBe(pageStatus.value)
    cleanup()
    root = await mount('/knowledge/diagnostics')
    expect(root.querySelector('.console-head')).toBeNull()
    expect(embeddedSeen.value).toBe(false)
  })

  it('leaves a page opened from an entry as it was', async () => {
    const root = await mount('/plugins/demo')
    expect(root.querySelector('.console-head')).toBeNull()
    expect(embeddedSeen.value).toBe(false)
    expect(root.querySelector('.old-page h1')?.textContent).toBe('own heading')
    // One sheet that scrolls with the window's main area, not bound to its height.
    expect(root.querySelector('.console-page--fill')).toBeNull()
  })

  it('leaves the developer center’s pages as they were too', async () => {
    const root = await mount('/runs')
    expect(root.querySelector('.console-head')).toBeNull()
    expect(root.querySelector('.console-page--staged')).toBeNull()
    expect(embeddedSeen.value).toBe(false)
    expect(root.querySelector('.console-page')?.getAttribute('data-section')).toBe('developer')
    // The runs' two columns scroll on their own: bound to the window's height.
    expect(root.querySelector('.console-page--fill')).not.toBeNull()
  })
})
