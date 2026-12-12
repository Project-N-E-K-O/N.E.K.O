// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, reactive } from 'vue'
import PluginDetailBar from './PluginDetailBar.vue'

/** The bar over a plugin's page: how the plugin stands, and the card out of it that its own switch is on. */

vi.mock('vue-i18n', async (original) => ({ ...await original<typeof import('vue-i18n')>(), useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('./words', () => ({ usePluginDetailWords: () => ({ d: (key: string) => key }) }))
vi.mock('@/components/plugin/console/words', () => ({ usePluginConsoleWords: () => ({ w: (key: string) => key }) }))
vi.mock('@/motion/MotionTransition.vue', () => ({ default: defineComponent({ setup: (_, { slots }) => () => slots.default?.() }) }))

let cleanup = () => {}
afterEach(() => { cleanup(); cleanup = () => {} })

async function mount(over: Record<string, unknown> = {}) {
  const root = document.createElement('div')
  document.body.append(root)
  const props = reactive<Record<string, unknown>>({
    name: 'Word book', state: { kind: 'on', text: 'running' }, diagnoseTo: null, sides: [], side: null, idPrefix: 'p',
    used: true, busy: false, starting: false, once: false, ...over,
  })
  const flips: boolean[] = []
  const app = createApp({ render: () => h(PluginDetailBar, { ...props, onFlip: (on: boolean) => flips.push(on) } as never) })
  app.component('router-link', defineComponent({ props: ['to'], setup: (p, { slots }) => () => h('a', { href: String(p.to) }, slots.default?.()) }))
  app.component('el-switch', defineComponent({
    props: { modelValue: Boolean }, emits: ['update:modelValue'],
    setup: (p, { emit }) => () => h('button', { role: 'switch', 'aria-checked': String(p.modelValue), onClick: () => emit('update:modelValue', !p.modelValue) }),
  }))
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  await nextTick()
  const at = (id: string) => root.querySelector<HTMLElement>(`[data-testid="${id}"]`)
  const chip = at('plugin-detail-state')!
  const press = async () => { chip.click(); await nextTick() }
  return { root, props, flips, at, chip, press }
}

describe('how a plugin stands, on the bar of its page', () => {
  it('opens a card with its name, its state and its switch, and takes the keyboard there and back', async () => {
    const { at, chip, press } = await mount()
    expect([chip.textContent, chip.getAttribute('aria-expanded'), chip.getAttribute('aria-haspopup')]).toEqual(['running', 'false', 'dialog'])
    expect(at('plugin-detail-switch')).toBeNull()
    await press()
    const card = at('plugin-use-card')!
    expect(chip.getAttribute('aria-expanded')).toBe('true')
    expect(card.querySelector(`#${CSS.escape(card.getAttribute('aria-labelledby')!)}`)!.textContent).toBe('Word book')
    expect(at('plugin-use-state')!.textContent).toBe('running')
    expect(document.activeElement).toBe(card)
    at('plugin-detail-switch')!.focus()
    at('plugin-detail-switch')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await nextTick()
    expect(at('plugin-use-card')).toBeNull()
    expect(document.activeElement).toBe(chip)
  })

  it('puts the card away by Esc on the state itself, a second press on it, and a press anywhere else', async () => {
    const { at, chip, press } = await mount()
    for (const away of [
      () => chip.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })),
      () => chip.click(),
      () => document.body.dispatchEvent(new Event('pointerdown', { bubbles: true })),
    ]) {
      await press()
      // Within it nothing is put away.
      at('plugin-use-state')!.dispatchEvent(new Event('pointerdown', { bubbles: true }))
      await nextTick()
      expect(at('plugin-use-card')).not.toBeNull()
      away()
      await nextTick()
      expect(at('plugin-use-card')).toBeNull()
    }
  })

  it('switches the plugin from there; not again while that is under way, or while it starts', async () => {
    const { props, flips, at, chip, press } = await mount()
    await press()
    at('plugin-detail-switch')!.click()
    expect(flips).toEqual([false])
    for (const now of [{ busy: true }, { starting: true }]) {
      Object.assign(props, { busy: false, starting: false }, now)
      await nextTick()
      expect(at('plugin-detail-switch')!.getAttribute('aria-busy')).toBe('true')
      // It can be reached all the same: the keyboard does not lose its place on it.
      expect(at('plugin-detail-switch')!.hasAttribute('disabled')).toBe(false)
      at('plugin-detail-switch')!.click()
    }
    expect(flips).toEqual([false])
    // How it stands while it is switched is said in both places.
    Object.assign(props, { busy: true, starting: false })
    await nextTick()
    expect([chip.textContent, at('plugin-use-state')!.textContent, at('detail-state')!.dataset.state]).toEqual(['use.busy', 'use.busy', 'wait'])
  })

  it('says what pressing the switch does', async () => {
    const { root, props, press } = await mount()
    await press()
    const then = () => root.querySelector('.use-card__then')!.textContent
    for (const [over, words] of [
      [{}, 'use.thenOff'],
      // In use, and not running: there is nothing to stop.
      [{ state: { kind: 'off', text: 'stopped' } }, 'use.thenOffIdle'],
      [{ state: { kind: 'error', text: 'stopped' } }, 'use.thenOffIdle'],
      [{ used: false, state: { kind: 'off', text: 'off' } }, 'use.thenOn'],
      [{ once: true }, 'use.thenOffOnce'],
      [{ once: true, used: false, state: { kind: 'off', text: 'off' } }, 'use.thenOnOnce'],
    ] as const) {
      Object.assign(props, { used: true, once: false, state: { kind: 'on', text: 'running' } }, over)
      await nextTick()
      expect(then(), JSON.stringify(over)).toBe(words)
    }
  })

  it('shows one stopped by an error as that before it is opened, and leads to its diagnosis', async () => {
    const { at, press } = await mount({ state: { kind: 'error', text: 'stopped' }, diagnoseTo: '/dev/plugin/word_book' })
    expect(at('detail-state')!.dataset.state).toBe('error')
    expect(at('detail-diagnose')).toBeNull()
    await press()
    expect(at('plugin-use-state')!.dataset.state).toBe('error')
    expect(at('detail-diagnose')!.getAttribute('href')).toBe('/dev/plugin/word_book')
  })

  it('has nothing but the way back while the plugin is being read', async () => {
    const root = document.createElement('div')
    document.body.append(root)
    const app = createApp({ render: () => h(PluginDetailBar, { name: '', state: { kind: 'off', text: '' }, sides: [], side: null, idPrefix: 'p', used: false, busy: false, starting: false }) })
    app.component('router-link', defineComponent({ setup: (_, { slots }) => () => h('a', slots.default?.()) }))
    app.mount(root)
    cleanup = () => { app.unmount(); root.remove() }
    expect(root.querySelectorAll('a, button')).toHaveLength(1)
  })
})
