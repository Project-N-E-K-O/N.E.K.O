// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus from 'element-plus'
import power from '@/i18n/power/en-US'
import words from '@/i18n/settings-console/en-US'
import { flipPower, powerEnabled, powerWarning } from '@/composables/usePowerState'
import PowerSwitchCard from './PowerSwitchCard.vue'

/** The settings' own switch for all of NekoPower: the same one as the star in the titlebar, which does the switching. */

vi.mock('@/api/console', () => ({ getBoard: async () => ({ projects: [], loose: [], channels: [] }) }))
vi.mock('@/components/power/colony/FamiliarAvatar.vue', () => ({ default: { render: () => null } }))

let cleanup = () => {}
const flip = vi.fn<(enabled: boolean) => Promise<string>>()
beforeEach(() => {
  flip.mockReset()
  // What the switch in the titlebar does: it switches, and says where the service stands then.
  flip.mockImplementation(async (enabled) => { powerEnabled.value = enabled; return '' })
  flipPower.value = flip
  powerEnabled.value = true
  powerWarning.value = ''
})
afterEach(() => { cleanup(); cleanup = () => {}; flipPower.value = null; powerEnabled.value = null; powerWarning.value = '' })

async function flush() { for (let i = 0; i < 8; i += 1) { await Promise.resolve(); await nextTick() } }
async function mount() {
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(PowerSwitchCard)
  app.use(ElementPlus)
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { power } } }))
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  await flush()
  return root
}
const byTest = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`)
const knob = () => byTest('settings-power')!.querySelector<HTMLInputElement>('[role="switch"]')!
const on = () => knob().getAttribute('aria-checked')
const press = () => byTest('settings-power')!.click()
const card = () => vi.waitFor(() => expect(byTest('power-card')).not.toBeNull())
const noCard = () => vi.waitFor(() => expect(byTest('power-card')).toBeNull())

describe('the switch for all of NekoPower, in the settings', () => {
  it('shows where the other one put it', async () => {
    const root = await mount()
    expect(root.textContent).toContain(words.power.name)
    expect(root.textContent).toContain(words.power.hint)
    expect(on()).toBe('true')
    powerEnabled.value = false
    await flush()
    expect(on()).toBe('false')
    // Where it stands is not known: nothing to switch.
    powerEnabled.value = null
    await flush()
    expect(knob().disabled).toBe(true)
  })

  it('switches on at a press', async () => {
    powerEnabled.value = false
    await mount()
    press()
    await flush()
    expect(flip).toHaveBeenCalledExactlyOnceWith(true)
    expect(on()).toBe('true')
    expect(byTest('power-card')).toBeNull()
  })

  it('asks before it switches off, and is off only then', async () => {
    await mount()
    press()
    await card()
    expect(on()).toBe('true')
    expect(flip).not.toHaveBeenCalled()
    byTest('power-card-sleep')!.click()
    await noCard()
    expect(flip).toHaveBeenCalledExactlyOnceWith(false)
    expect(on()).toBe('false')
    expect(document.activeElement).toBe(knob())
  })

  it('stays on when the card is gone away from', async () => {
    await mount()
    press()
    await card()
    document.body.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    await noCard()
    press()
    await card()
    // Switched off with the star meanwhile: there is nothing to ask any more.
    powerEnabled.value = false
    await noCard()
    expect(flip).not.toHaveBeenCalled()
  })

  it('says on the card why it did not take, until it is tried again', async () => {
    flip.mockResolvedValueOnce('It did not take.')
    await mount()
    press()
    await card()
    byTest('power-card-sleep')!.click()
    await flush()
    powerWarning.value = 'It did not take.'
    await flush()
    expect(byTest('power-card-warning')?.textContent).toBe('It did not take.')
    // Said once: on the card while that is there.
    expect(byTest('settings-power-warning')).toBeNull()
    expect(on()).toBe('true')
    byTest('power-card-sleep')!.click()
    await noCard()
    expect(on()).toBe('false')
  })

  it('says what is wrong with it, as the titlebar does', async () => {
    await mount()
    expect(byTest('settings-power-warning')).toBeNull()
    powerWarning.value = 'Not ready: no model'
    await flush()
    expect(byTest('settings-power-warning')?.textContent).toBe('Not ready: no model')
  })
})
