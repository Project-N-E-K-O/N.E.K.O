// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, markRaw, nextTick } from 'vue'
import ElementPlus from 'element-plus'
import { createI18n } from 'vue-i18n'
import power from '@/i18n/power/en-US'
import en from '@/i18n/locales/en-US'
import TitlebarPower from './TitlebarPower.vue'
import { flipPower, onPowerFlipped, powerEnabled, powerWarning } from '@/composables/usePowerState'
import { POWER_CARD_MESSAGES } from './powerCardWords'

/**
 * NekoPower's switch, in the window's titlebar: the star of the brand. It shows where the service
 * stands, reads it again by itself, tells the pages that asked once it was flipped, and asks before
 * it switches off.
 */

const api = vi.hoisted(() => ({
  getSwitches: vi.fn(), setPower: vi.fn(), getBoard: vi.fn(),
  consoleErrorCode: (error: unknown) => (error as { code?: string })?.code ?? null,
}))
vi.mock('@/api/console', () => api)
vi.mock('@/components/power/colony/FamiliarAvatar.vue', () => ({ default: { render: () => null } }))

let cleanup: (() => void) | undefined
const NativeMutationObserver = globalThis.MutationObserver
async function flush() { for (let i = 0; i < 8; i++) { await Promise.resolve(); await nextTick() } }
const flipped = vi.fn()

async function mount() {
  const container = document.createElement('div')
  document.body.append(container)
  // A page that reads its data anew after a flip, as the first page does.
  const page = defineComponent({ setup() { onPowerFlipped(flipped); return () => h(TitlebarPower, null, () => en.app.brand) } })
  const app = createApp(page)
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { ...en, power } } }))
  app.use(ElementPlus)
  app.mount(container)
  cleanup = () => { app.unmount(); container.remove() }
  await flush()
  return container
}
const byTest = (id: string) => document.querySelector(`[data-testid="${id}"]`) as HTMLElement | null
const switches = (enabled: boolean, gate: Record<string, unknown> = { ready: true }) => ({
  switches: { enabled, flags: {}, gate, capabilities: {}, model_images: { sees: true } },
})

beforeEach(() => {
  vi.stubGlobal('MutationObserver', class extends NativeMutationObserver {
    constructor(callback: MutationCallback) { super(callback); markRaw(this) }
  })
  vi.resetAllMocks()
  api.getBoard.mockResolvedValue({ projects: [], loose: [], channels: [] })
  powerEnabled.value = null
})
afterEach(() => { cleanup?.(); cleanup = undefined; document.body.innerHTML = ''; vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

const star = () => byTest('power-switch') as HTMLButtonElement
const words = POWER_CARD_MESSAGES['en-US']
/** The card is loaded when it is first asked for. */
const card = () => vi.waitFor(() => { expect(byTest('power-card')).not.toBeNull(); return byTest('power-card')! })
const noCard = () => vi.waitFor(() => expect(byTest('power-card')).toBeNull())

describe('the switch for all of it, in the titlebar', () => {
  it('is switched on at a press, shows where the service stands after it, and tells the pages', async () => {
    api.getSwitches.mockResolvedValueOnce(switches(false))
    api.setPower.mockResolvedValue({ success: true })
    api.getSwitches.mockResolvedValueOnce(switches(true))
    await mount()
    expect(star().getAttribute('aria-checked')).toBe('false')
    // The brand is in it, and it has the brand's name.
    expect(star().textContent).toBe(en.app.brand)
    expect(star().getAttribute('aria-label')).toBe(power.home.power)
    // What off comes to: beside it, and on hover where there is no room for that.
    expect(byTest('power-off')?.textContent).toBe(power.home.off)
    expect(star().getAttribute('title')).toBe(power.home.off)
    expect(star().getAttribute('aria-describedby')).toBe(byTest('power-off')?.id)
    expect(powerEnabled.value).toBe(false)
    star().click()
    await flush()
    expect(byTest('power-card')).toBeNull()
    expect(api.setPower).toHaveBeenCalledWith(true)
    expect(star().getAttribute('aria-checked')).toBe('true')
    expect(star().classList.contains('is-lit-now')).toBe(true)
    expect(star().getAttribute('title')).toBe(power.home.on)
    expect(powerEnabled.value).toBe(true)
    expect(flipped).toHaveBeenCalledWith(true)
    // On and well, it says nothing.
    await vi.waitFor(() => expect(document.querySelector('.titlebar-power__note')).toBeNull())
    expect(star().hasAttribute('aria-describedby')).toBe(false)
  })

  it('asks before it switches off, and switches off from the card', async () => {
    api.getSwitches.mockResolvedValueOnce(switches(true))
    await mount()
    star().click()
    const asked = await card()
    expect(asked.textContent).toContain(words.ask)
    expect(asked.textContent).toContain(words.then)
    expect(document.activeElement).toBe(asked)
    expect(api.setPower).not.toHaveBeenCalled()
    api.setPower.mockResolvedValue({ success: true })
    api.getSwitches.mockResolvedValueOnce(switches(false))
    byTest('power-card-sleep')!.click()
    await flush()
    expect(api.setPower).toHaveBeenCalledExactlyOnceWith(false)
    expect(star().getAttribute('aria-checked')).toBe('false')
    await noCard()
    expect(document.activeElement).toBe(star())
    expect(flipped).toHaveBeenCalledWith(false)
  })

  it('leaves it on when the card is gone away from: Escape, a press elsewhere, the star again', async () => {
    api.getSwitches.mockResolvedValue(switches(true))
    await mount()
    star().click()
    ;(await card()).dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await noCard()
    expect(document.activeElement).toBe(star())
    star().click()
    await card()
    // Inside it: it stays.
    byTest('power-card')!.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    await new Promise(resolve => setTimeout(resolve, 300))
    expect(byTest('power-card')).not.toBeNull()
    document.body.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    await noCard()
    star().click()
    await card()
    star().click()
    await noCard()
    expect(api.setPower).not.toHaveBeenCalled()
  })

  it('says on the card that it did not take, and can be tried again there', async () => {
    api.getSwitches.mockResolvedValue(switches(true))
    api.setPower.mockRejectedValueOnce(Object.assign(new Error('x'), { code: 'switch_failed', response: { status: 502 } }))
    await mount()
    star().click()
    await card()
    byTest('power-card-sleep')!.click()
    // Pressed again before the service answered: sent once.
    byTest('power-card-sleep')!.click()
    await flush()
    expect(api.setPower).toHaveBeenCalledTimes(1)
    expect(byTest('power-card-warning')?.textContent).toBe(power.errors.switch_failed)
    expect(byTest('power-error')?.textContent).toBe(power.errors.switch_failed)
    api.setPower.mockResolvedValue({ success: true })
    api.getSwitches.mockResolvedValue(switches(false))
    byTest('power-card-sleep')!.click()
    await noCard()
    expect(star().getAttribute('aria-checked')).toBe('false')
  })

  it('has nothing to ask once it was switched off elsewhere', async () => {
    api.getSwitches.mockResolvedValueOnce(switches(true))
    await mount()
    star().click()
    await card()
    api.getSwitches.mockResolvedValue(switches(false))
    // Another page's way to it.
    void flipPower.value!(false)
    await flush()
    await noCard()
  })

  it('leaves the keyboard where it was taken to while it was switching off', async () => {
    api.getSwitches.mockResolvedValueOnce(switches(true))
    const container = await mount()
    const field = container.appendChild(document.createElement('input'))
    star().click()
    await card()
    let done: (value: unknown) => void = () => {}
    api.setPower.mockReturnValueOnce(new Promise((resolve) => { done = resolve }))
    api.getSwitches.mockResolvedValueOnce(switches(false))
    byTest('power-card-sleep')!.click()
    field.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    field.focus()
    done({ success: true })
    await flush()
    await noCard()
    expect(star().getAttribute('aria-checked')).toBe('false')
    expect(document.activeElement).toBe(field)
  })

  it('says on the card who is at what', async () => {
    api.getSwitches.mockResolvedValue(switches(true))
    api.getBoard.mockResolvedValue({
      projects: [{ members: [{ state: 'working' }, { state: 'compacting' }, { state: 'waiting_user', name: '', preset: 'worker' }] }],
      loose: [{ state: 'asleep' }], channels: [{ card: { state: 'idle' } }, { card: null }],
    })
    await mount()
    star().click()
    await card()
    await vi.waitFor(() => expect(byTest('power-card-now')).not.toBeNull())
    const said = byTest('power-card-now')!.textContent!
    expect(said).toContain(power.home.presets.worker)
    for (const [part, count] of [['busy', '2'], ['idle', '1'], ['sleeping', '1']] as const) expect(said).toContain(power.colony.status[part].replace('{count}', count))
  })

  it('says nothing on the card of who is at what while that cannot be read', async () => {
    api.getSwitches.mockResolvedValue(switches(true))
    api.getBoard.mockRejectedValue(new Error('offline'))
    await mount()
    star().click()
    await card()
    await flush()
    expect(byTest('power-card-now')).toBeNull()
    expect((byTest('power-card-sleep') as HTMLButtonElement).disabled).toBe(false)
  })

  it('can be flipped by a page with another way to it, which is told why it did not take', async () => {
    api.getSwitches.mockResolvedValue(switches(false))
    await mount()
    api.setPower.mockRejectedValueOnce(Object.assign(new Error('x'), { code: 'switch_failed', response: { status: 502 } }))
    expect(await flipPower.value!(true)).toBe(power.errors.switch_failed)
    expect(powerWarning.value).toBe(power.errors.switch_failed)
    api.setPower.mockResolvedValue({ success: true })
    api.getSwitches.mockResolvedValue(switches(true))
    expect(await flipPower.value!(true)).toBe('')
    expect(powerWarning.value).toBe('')
    expect(powerEnabled.value).toBe(true)
    cleanup?.()
    cleanup = undefined
    expect(flipPower.value).toBeNull()
  })

  it('shows a switch that was changed elsewhere, without being asked', async () => {
    vi.useFakeTimers()
    api.getSwitches.mockResolvedValueOnce(switches(true))
    await mount()
    expect(byTest('power-switch')?.getAttribute('aria-checked')).toBe('true')
    // Put off on the main page (a character was switched).
    api.getSwitches.mockResolvedValue(switches(false))
    await vi.advanceTimersByTimeAsync(5000)
    await flush()
    expect(byTest('power-switch')?.getAttribute('aria-checked')).toBe('false')
    expect(powerEnabled.value).toBe(false)
    // Changed elsewhere is no flip of the user's: the pages are not told.
    expect(flipped).not.toHaveBeenCalled()
    // Pressed now, it switches on: what is sent is the opposite of what is shown.
    api.setPower.mockResolvedValue({ success: true })
    byTest('power-switch')!.click()
    await flush()
    expect(api.setPower).toHaveBeenCalledWith(true)
  })

  it('shows an answer that took longer than the time between two reads, and not an older one over a newer', async () => {
    vi.useFakeTimers()
    const answers: Array<(value: unknown) => void> = []
    api.getSwitches.mockImplementation(() => new Promise(resolve => { answers.push(resolve) }))
    await mount()
    await vi.advanceTimersByTimeAsync(5000)
    expect(answers.length).toBe(2)
    // The first read is answered only now, with the second one on its way: it is shown.
    answers[0](switches(true))
    await flush()
    expect(byTest('power-switch')?.getAttribute('aria-checked')).toBe('true')
    expect((byTest('power-switch') as HTMLButtonElement).disabled).toBe(false)
    // The third read is answered before the second: the second one's answer is older by then.
    await vi.advanceTimersByTimeAsync(5000)
    answers[2](switches(false))
    await flush()
    answers[1](switches(true))
    await flush()
    expect(byTest('power-switch')?.getAttribute('aria-checked')).toBe('false')
  })

  it('keeps saying that a switch did not take, with the switch where the service has it', async () => {
    vi.useFakeTimers()
    api.getSwitches.mockResolvedValue(switches(false))
    api.setPower.mockRejectedValue(Object.assign(new Error('x'), { code: 'switch_failed', response: { status: 502 } }))
    await mount()
    star().focus()
    star().click()
    // Pressed again before the service answered: sent once. (Not disabled for it: the browser would take the keyboard's place from it.)
    expect(star().disabled).toBe(false)
    star().click()
    await flush()
    expect(api.setPower).toHaveBeenCalledTimes(1)
    expect(byTest('power-error')?.textContent).toBe(power.errors.switch_failed)
    expect(star().getAttribute('aria-checked')).toBe('false')
    expect(star().classList.contains('is-lit-now')).toBe(false)
    expect(document.activeElement).toBe(star())
    // Said where there is no room for it as well: on hover and to a screen reader.
    expect(star().getAttribute('title')).toBe(power.errors.switch_failed)
    expect(star().getAttribute('aria-describedby')).toBe(byTest('power-error')?.id)
    // Still said after the switch was read again in the background.
    await vi.advanceTimersByTimeAsync(5000)
    await flush()
    expect(api.getSwitches.mock.calls.length).toBeGreaterThan(2)
    expect(byTest('power-error')?.textContent).toBe(power.errors.switch_failed)
  })

  it('says that a switch did not take only once it was read again, and takes a press at that very moment', async () => {
    api.getSwitches.mockResolvedValueOnce(switches(false))
    await mount()
    api.setPower.mockRejectedValueOnce(Object.assign(new Error('x'), { code: 'switch_failed', response: { status: 502 } }))
    let finishRead: (value: unknown) => void = () => {}
    api.getSwitches.mockReturnValueOnce(new Promise((resolve) => { finishRead = resolve }))
    star().click()
    await flush()
    // Still reading where the service stands: nothing is said yet, and a second press is not sent.
    expect(star().getAttribute('aria-busy')).toBe('true')
    expect(byTest('power-error')).toBeNull()
    expect(powerWarning.value).toBe('')
    star().click()
    expect(api.setPower).toHaveBeenCalledTimes(1)
    api.setPower.mockResolvedValueOnce({ success: true })
    api.getSwitches.mockResolvedValueOnce(switches(true))
    finishRead(switches(false))
    // The moment it is said, it is free: a press right then is sent.
    await vi.waitFor(() => expect(byTest('power-error')?.textContent).toBe(power.errors.switch_failed))
    expect(star().getAttribute('aria-busy')).toBe('false')
    expect(powerWarning.value).toBe(power.errors.switch_failed)
    star().click()
    expect(api.setPower).toHaveBeenCalledTimes(2)
    await flush()
    expect(star().getAttribute('aria-checked')).toBe('true')
    expect(powerEnabled.value).toBe(true)
    expect(byTest('power-error')).toBeNull()
  })

  it('says why it is on and not ready', async () => {
    api.getSwitches.mockResolvedValue(switches(true, { ready: false, reasons: ['AGENT_ENDPOINT_NOT_CONFIGURED'] }))
    await mount()
    expect(byTest('power-reason')?.textContent).toContain('AGENT_ENDPOINT_NOT_CONFIGURED')
    expect(document.querySelector('.titlebar-power')?.className).toBe('titlebar-power is-on is-warn')
    expect(powerWarning.value).toContain('AGENT_ENDPOINT_NOT_CONFIGURED')
  })

  it('says the service did not answer, and cannot be switched until it does', async () => {
    api.getSwitches.mockResolvedValue({})
    await mount()
    expect(byTest('power-error')?.textContent).toBe(power.errors.agent_unreachable)
    expect(star().disabled).toBe(true)
    expect(document.querySelector('.titlebar-power')?.className).toBe('titlebar-power is-unread is-warn')
    expect(powerEnabled.value).toBeNull()
  })

  it('shows where it stood when it cannot be read again, and lets it be pressed', async () => {
    vi.useFakeTimers()
    api.getSwitches.mockResolvedValueOnce(switches(false))
    api.getSwitches.mockRejectedValue(Object.assign(new Error('x'), { response: { status: 502 } }))
    await mount()
    await vi.advanceTimersByTimeAsync(5000)
    await flush()
    expect(byTest('power-error')?.textContent).toBe(power.errors.agent_unreachable)
    expect(document.querySelector('.titlebar-power')?.className).toBe('titlebar-power is-off is-warn')
    expect(star().getAttribute('aria-checked')).toBe('false')
    expect(star().disabled).toBe(false)
  })
})
