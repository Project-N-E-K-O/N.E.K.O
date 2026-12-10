// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, inject, nextTick, provide, type Component } from 'vue'
import PluginTile from './PluginTile.vue'
import MarketTile from './MarketTile.vue'
import type { ResolvedPluginListAction } from '@/composables/usePluginListContextActions'

/** The two kinds of card on the plugins' tabs: an installed plugin, a plugin of the market. */

vi.mock('vue-i18n', async (original) => ({
  ...await original<typeof import('vue-i18n')>(),
  useI18n: () => ({ t: (key: string, values?: Record<string, unknown>) => (values ? `${key} ${JSON.stringify(values)}` : key) }),
}))
vi.mock('./words', () => ({ usePluginConsoleWords: () => ({ w: (key: string, values?: Record<string, unknown>) => (values ? `${key} ${JSON.stringify(values)}` : key) }) }))

const opened = vi.fn()
const COMMAND = Symbol('command')
const provideCommand = (send: (cmd: unknown) => void) => provide(COMMAND, send)
const useCommand = () => inject<(cmd: unknown) => void>(COMMAND)
let cleanup = () => {}
afterEach(() => { cleanup(); cleanup = () => {}; opened.mockClear() })

async function mount(component: Component, props: Record<string, unknown>) {
  const root = document.createElement('div')
  document.body.append(root)
  const events: Array<[string, unknown[]]> = []
  const listeners = Object.fromEntries(['onToggle', 'onAction', 'onOpen', 'onInstall', 'onUpgrade', 'onProgress', 'onCancel', 'onSource']
    .map((name) => [name, (...args: unknown[]) => events.push([name, args])]))
  const app = createApp({ render: () => h(component, { ...props, ...listeners }) })
  app.component('RouterLink', defineComponent({ props: ['to'], setup: (p, { slots, attrs }) => () => h('a', { ...attrs, href: typeof p.to === 'string' ? p.to : `${p.to.path}?tab=${p.to.query.tab}` }, slots.default?.()) }))
  app.component('ElSwitch', defineComponent({ props: { modelValue: Boolean, disabled: Boolean }, emits: ['update:modelValue'], setup: (p, { attrs, emit }) => () => h('button', { ...attrs, 'aria-checked': String(p.modelValue), disabled: p.disabled, onClick: () => emit('update:modelValue', !p.modelValue) }) }))
  app.component('ElButton', defineComponent({ setup: (_, { slots, attrs }) => () => h('button', attrs, slots.default?.()) }))
  app.component('ElDropdownMenu', defineComponent({ setup: (_, { slots, attrs }) => () => h('div', attrs, slots.default?.()) }))
  app.component('ElDropdown', defineComponent({ emits: ['command'], setup: (_, { slots, attrs, expose, emit }) => { expose({ handleOpen: opened, handleClose: () => {} }); provideCommand((cmd) => emit('command', cmd)); return () => h('div', attrs, [slots.default?.(), slots.dropdown?.()]) } }))
  app.component('ElDropdownItem', defineComponent({ props: { command: String, divided: Boolean, disabled: Boolean }, setup: (p, { slots, attrs }) => { const send = useCommand(); return () => h('div', { ...attrs, 'data-command': p.command, 'data-divided': String(p.divided), onClick: () => send?.(p.command) }, slots.default?.()) } }))
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  await nextTick()
  return { root, events }
}

const action = (id: string, sectionKey: ResolvedPluginListAction['sectionKey'], source: 'builtin' | 'plugin' = 'builtin'): ResolvedPluginListAction => ({
  id, kind: source === 'plugin' ? 'route' : 'builtin', label: id, disabled: false, source, sectionKey, sectionLabel: '', sectionTone: 'slate',
})
const ACTIONS = [
  action('open_detail', 'navigation'), action('open_config', 'navigation'), action('open_logs', 'navigation'),
  action('stop', 'runtime'), action('reload', 'runtime'),
  action('build', 'plugin'), action('delete', 'plugin'),
  action('open_panel', 'navigation', 'plugin'), action('quiz_now', 'plugin', 'plugin'),
]
const installed = (over: Record<string, unknown> = {}) => ({
  id: 'word book', name: 'Word book', displayName: 'Word book', type: 'plugin', status: 'running',
  displayShortDescription: 'Asks you new words', description: '', version: '1', install_source: { source: 'builtin' }, ...over,
})

describe('an installed plugin’s card', () => {
  it('is its name and one line, a state, a switch and a menu; the whole card opens it', async () => {
    const { root } = await mount(PluginTile, { plugin: installed(), actions: ACTIONS })
    expect(root.querySelector('[data-card-open]')?.getAttribute('href')).toBe('/plugins/word%20book')
    expect(root.querySelector('.console-card__desc')?.textContent).toBe('Asks you new words')
    expect(root.querySelector('[data-state]')?.getAttribute('data-state')).toBe('on')
    expect(root.querySelector('[data-testid="plugin-tile-switch"]')?.getAttribute('aria-checked')).toBe('true')
    expect(root.querySelector('[data-testid="plugin-tile-adapter"]')).toBeNull()
  })

  it('has no line at all for a plugin that says nothing about itself', async () => {
    const { root } = await mount(PluginTile, { plugin: installed({ displayShortDescription: '', displayDescription: '' }), actions: [] })
    expect(root.querySelector('.console-card__desc')).toBeNull()
  })

  it('says a plugin stopped by an error is stopped, with a link to look into it', async () => {
    for (const status of ['crashed', 'load_failed', 'source_missing']) {
      const { root } = await mount(PluginTile, { plugin: installed({ status }), actions: [] })
      expect(root.querySelector('[data-state]')?.getAttribute('data-state')).toBe('error')
      expect(root.querySelector('.state-dot')?.textContent).toBe('installed.state.stopped')
      expect(root.querySelector('[data-testid="plugin-tile-diagnose"]')?.getAttribute('href')).toBe('/plugins/word%20book?tab=logs')
      cleanup()
    }
  })

  it('tells the other states apart, and puts a newer version before running', async () => {
    const cases: Array<[Record<string, unknown>, string]> = [
      [{ status: 'stopped' }, 'off'], [{ status: 'disabled' }, 'off'], [{ status: 'loading' }, 'wait'],
      [{ status: 'dependencies_pending' }, 'wait'], [{ status: 'running' }, 'on'],
    ]
    for (const [over, kind] of cases) {
      const { root } = await mount(PluginTile, { plugin: installed(over), actions: [] })
      expect(root.querySelector('[data-state]')?.getAttribute('data-state')).toBe(kind)
      expect(root.querySelector('[data-testid="plugin-tile-diagnose"]')).toBeNull()
      cleanup()
    }
    const { root } = await mount(PluginTile, { plugin: installed(), actions: [], hasUpdate: true })
    expect(root.querySelector('[data-state]')?.getAttribute('data-state')).toBe('update')
  })

  it('shows a plugin set to start with N.E.K.O as in use even while it is stopped, and holds the switch while it starts', async () => {
    let tile = await mount(PluginTile, { plugin: installed({ status: 'stopped', autoStart: true }), actions: [] })
    expect(tile.root.querySelector('[data-testid="plugin-tile-switch"]')?.getAttribute('aria-checked')).toBe('true')
    expect(tile.root.querySelector('.state-dot')?.textContent).toBe('installed.state.stopped')
    cleanup()
    tile = await mount(PluginTile, { plugin: installed({ status: 'crashed', autoStart: true }), actions: [] })
    expect(tile.root.querySelector('[data-testid="plugin-tile-switch"]')?.getAttribute('aria-checked')).toBe('true')
    cleanup()
    tile = await mount(PluginTile, { plugin: installed({ status: 'stopped' }), actions: [] })
    expect(tile.root.querySelector('[data-testid="plugin-tile-switch"]')?.getAttribute('aria-checked')).toBe('false')
    expect(tile.root.querySelector('.state-dot')?.textContent).toBe('installed.state.off')
    cleanup()
    for (const status of ['loading', 'pending']) {
      tile = await mount(PluginTile, { plugin: installed({ status }), actions: [] })
      expect(tile.root.querySelector('[data-testid="plugin-tile-switch"]')?.hasAttribute('disabled')).toBe(true)
      cleanup()
    }
    // Missing dependencies: turning it on is how they get installed (the start review asks for them).
    tile = await mount(PluginTile, { plugin: installed({ status: 'dependencies_pending' }), actions: [] })
    expect(tile.root.querySelector('[data-testid="plugin-tile-switch"]')?.hasAttribute('disabled')).toBe(false)
  })

  it('marks an adapter with a small tag instead of a section of its own', async () => {
    const { root } = await mount(PluginTile, { plugin: installed({ type: 'adapter' }), actions: [] })
    expect(root.querySelector('[data-testid="plugin-tile-adapter"]')?.textContent).toBe('installed.adapter')
  })

  it('groups the menu: where to go, the process, the plugin’s own, then packing and removing last', async () => {
    const { root, events } = await mount(PluginTile, { plugin: installed(), actions: ACTIONS })
    const items = [...root.querySelectorAll('[data-action]')]
    expect(items.map((item) => item.getAttribute('data-action'))).toEqual([
      'open_detail', 'open_config', 'open_logs', 'open_panel', 'stop', 'reload', 'quiz_now', '__source', 'build', 'delete',
    ])
    expect(items.filter((item) => item.getAttribute('data-divided') === 'true').map((item) => item.getAttribute('data-action')))
      .toEqual(['stop', 'quiz_now', '__source'])
    expect(items.at(-1)?.classList.contains('action-menu__item--danger')).toBe(true)

    root.querySelector('[data-testid="plugin-tile-switch"]')!.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    expect(events).toContainEqual(['onToggle', [false]])
  })

  it('keeps the old card’s marks: the id when two share a name, and what could not all be confirmed', async () => {
    const { root, events } = await mount(PluginTile, {
      plugin: installed({ consent: { blind_spots: 2 } }), actions: ACTIONS, showId: true,
    })
    expect(root.querySelector('[data-testid="plugin-identity"]')?.textContent).toBe('ID: word book')
    expect(root.querySelector('[data-testid="plugin-blind-spots"]')?.textContent?.trim()).toBe('pluginConsent.findings.partialTag')
    root.querySelector<HTMLElement>('[data-action="__source"]')!.click()
    expect(events).toContainEqual(['onSource', []])
    cleanup()
    const plain = await mount(PluginTile, { plugin: installed({ install_source: { source: 'unknown' } }), actions: ACTIONS })
    expect(plain.root.querySelector('[data-testid="plugin-identity"]')).toBeNull()
    expect(plain.root.querySelector('[data-testid="plugin-blind-spots"]')).toBeNull()
    expect(plain.root.querySelector('[data-action="__source"]')).toBeNull()
  })

  it('keeps a plugin’s own action apart from the card’s source entry, whatever its id', async () => {
    const own = action('__source', 'plugin', 'plugin')
    const { root, events } = await mount(PluginTile, { plugin: installed(), actions: [...ACTIONS, own] })
    expect(root.querySelectorAll('[data-action="__source"]')).toHaveLength(2)
    const ours = root.querySelector<HTMLElement>('[data-command="tile:source"]')
    const theirs = root.querySelector<HTMLElement>('[data-command="action:__source"]')
    theirs!.click()
    expect(events).toContainEqual(['onAction', [own]])
    expect(events.some(([name]) => name === 'onSource')).toBe(false)
    ours!.click()
    expect(events).toContainEqual(['onSource', []])
  })

  it('opens the same menu on a right click', async () => {
    const { root } = await mount(PluginTile, { plugin: installed(), actions: ACTIONS })
    const event = new MouseEvent('contextmenu', { bubbles: true, cancelable: true })
    root.querySelector('.console-card')!.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(true)
    expect(opened).toHaveBeenCalledTimes(1)
  })
})

const marketItem = (over: Record<string, unknown> = {}) => ({
  id: '101', rawId: 101, slug: 'quick_translate', name: 'Quick translate', description: 'Translates a line', author: { name: 'Tea club' },
  tags: ['words', 'tools', 'third'], downloads: 1280, likes: 0, version: '1.2.0', created_at: '', updated_at: '', has_release: true, ...over,
})
const marketAction = (kind: string, installed = false) => ({ kind, effectiveSource: 'market', currentVersion: '1.0.0', targetVersion: '1.2.0', installed })

describe('a market plugin’s card', () => {
  it('says how often it was downloaded, and shows two tags', async () => {
    const { root } = await mount(MarketTile, { plugin: marketItem(), action: marketAction('install') })
    expect(root.querySelector('.console-card__meta')?.textContent).toContain('market.downloads {"count":"1.3k"}')
    expect([...root.querySelectorAll('.market-tile__tag')].map((tag) => tag.textContent)).toEqual(['words', 'tools'])
  })

  it('offers install, update, or says it is installed, the built-in one is used, or there is no version', async () => {
    const label = async (kind: string) => {
      const { root } = await mount(MarketTile, { plugin: marketItem(), action: marketAction(kind) })
      const text = root.querySelector('[data-testid="market-tile-action"]')?.textContent?.trim()
      cleanup()
      return text
    }
    expect(await label('install')).toBe('market.action.install')
    expect(await label('upgrade')).toBe('market.action.upgrade {"version":"v1.2.0"}')
    expect(await label('override_builtin')).toBe('market.action.upgrade {"version":"v1.2.0"}')
    expect(await label('installed')).toBe('market.action.installed')
    expect(await label('builtin')).toBe('market.action.builtin')
    expect(await label('blocked')).toBe('market.action.blocked')
    expect(await label('unavailable')).toBe('market.action.unavailable')
  })

  it('shows an install under way on the card, with details and cancel, and holds the button', async () => {
    const { root, events } = await mount(MarketTile, {
      plugin: marketItem(), action: marketAction('install'), progress: { percent: 42, stage: 'market.installStage.download', cancellable: true },
    })
    const progress = root.querySelector('[data-testid="market-tile-progress"]')!
    expect(progress.textContent).toContain('42%')
    expect((progress.querySelector('.market-tile__bar > span') as HTMLElement).style.width).toBe('42%')
    expect(root.querySelector('[data-testid="market-tile-action"]')?.hasAttribute('disabled')).toBe(true)
    ;(root.querySelector('[data-testid="market-tile-progress-cancel"]') as HTMLButtonElement).click()
    ;(root.querySelector('[data-testid="market-tile-progress-details"]') as HTMLButtonElement).click()
    expect(events.map(([name]) => name)).toEqual(['onCancel', 'onProgress'])
  })

  it('opens its drawer from the card', async () => {
    const { root, events } = await mount(MarketTile, { plugin: marketItem(), action: marketAction('install') })
    ;(root.querySelector('[data-card-open]') as HTMLButtonElement).click()
    expect(events).toContainEqual(['onOpen', []])
  })
})
