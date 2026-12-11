// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, markRaw, nextTick } from 'vue'
import ElementPlus from 'element-plus'
import { createI18n } from 'vue-i18n'
import power from '@/i18n/power/en-US'
import en from '@/i18n/locales/en-US'
import TitlebarPower from './TitlebarPower.vue'
import { onPowerFlipped, powerEnabled } from '@/composables/usePowerState'

/**
 * NekoPower's switch, in the window's titlebar (it was in the first page's bar before): it shows
 * where the service stands, reads it again by itself, and tells the pages that asked once it was
 * flipped.
 */

const api = vi.hoisted(() => ({
  getSwitches: vi.fn(), setPower: vi.fn(),
  consoleErrorCode: (error: unknown) => (error as { code?: string })?.code ?? null,
}))
vi.mock('@/api/console', () => api)

let cleanup: (() => void) | undefined
const NativeMutationObserver = globalThis.MutationObserver
async function flush() { for (let i = 0; i < 8; i++) { await Promise.resolve(); await nextTick() } }
const flipped = vi.fn()

async function mount() {
  const container = document.createElement('div')
  document.body.append(container)
  // A page that reads its data anew after a flip, as the first page does.
  const page = defineComponent({ setup() { onPowerFlipped(flipped); return () => h(TitlebarPower) } })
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
  vi.clearAllMocks()
  powerEnabled.value = null
})
afterEach(() => { cleanup?.(); cleanup = undefined; document.body.innerHTML = ''; vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

describe('the switch for all of it, in the titlebar', () => {
  it('shows where the service stands after a switch, and tells the pages', async () => {
    api.getSwitches.mockResolvedValueOnce(switches(false))
    api.setPower.mockResolvedValue({ success: true })
    api.getSwitches.mockResolvedValueOnce(switches(true))
    await mount()
    expect(byTest('power-state')?.textContent).toBe(en.console.powerOff)
    expect(byTest('power-switch')?.getAttribute('aria-checked')).toBe('false')
    expect(byTest('power-switch')?.getAttribute('aria-label')).toBe(power.home.power)
    // What off comes to, on hover as well: a narrow titlebar has no room for it.
    expect(byTest('power-switch')?.getAttribute('title')).toBe(power.home.off)
    expect(powerEnabled.value).toBe(false)
    byTest('power-switch')!.click()
    await flush()
    expect(api.setPower).toHaveBeenCalledWith(true)
    expect(byTest('power-switch')?.getAttribute('aria-checked')).toBe('true')
    expect(byTest('power-state')?.textContent).toBe(en.console.powerOn)
    expect(byTest('power-switch')?.getAttribute('title')).toBe(power.home.on)
    expect(powerEnabled.value).toBe(true)
    expect(flipped).toHaveBeenCalledWith(true)
  })

  it('says what off comes to and offers to switch it on; on, it says nothing more', async () => {
    api.getSwitches.mockResolvedValueOnce(switches(false))
    let taken: (value: unknown) => void = () => {}
    api.setPower.mockImplementation(() => new Promise(resolve => { taken = resolve }))
    api.getSwitches.mockResolvedValueOnce(switches(true))
    const container = await mount()
    expect(byTest('power-off')?.textContent).toBe(power.home.off)
    expect(byTest('power-switch')?.getAttribute('aria-describedby')).toBe(byTest('power-off')?.id)
    // The brand beside the switch is its name: it is not said twice.
    expect(container.textContent).not.toContain(power.home.power)
    const turnOn = byTest('power-turn-on') as HTMLButtonElement
    expect(turnOn.textContent).toBe(en.console.powerTurnOn)
    turnOn.focus()
    turnOn.click()
    await flush()
    expect(api.setPower).toHaveBeenCalledWith(true)
    // Pressed again before the service answered: sent once. (Disabled, the browser would take the keyboard's place from it.)
    expect(turnOn.disabled).toBe(false)
    expect((byTest('power-switch') as HTMLButtonElement).disabled).toBe(false)
    turnOn.click()
    byTest('power-switch')!.click()
    await flush()
    expect(api.setPower).toHaveBeenCalledTimes(1)
    taken({ success: true })
    await flush()
    // The button is gone, with the keyboard's place on the switch.
    expect(document.activeElement).toBe(byTest('power-switch'))
    await vi.waitFor(() => expect(byTest('power-turn-on')).toBeNull())
    expect(byTest('power-off')).toBeNull()
    expect(byTest('power-switch')?.hasAttribute('aria-describedby')).toBe(false)
  })

  it('shows the line beside the switch only where all of it fits', async () => {
    let measure: () => void = () => {}
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { measure = callback }
      observe() {}
      unobserve() {}
      disconnect() {}
    })
    let room = 300
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(() => room)
    vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(() => 240)
    api.getSwitches.mockResolvedValue(switches(false))
    await mount()
    const shown = () => !byTest('power-off')!.parentElement!.classList.contains('titlebar-power__line--out')
    measure()
    await flush()
    expect(shown()).toBe(true)
    room = 200
    measure()
    await flush()
    expect(shown()).toBe(false)
    expect(byTest('power-switch')?.getAttribute('title')).toBe(power.home.off)
    room = 240
    measure()
    await flush()
    expect(shown()).toBe(true)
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
    byTest('power-turn-on')!.focus()
    byTest('power-turn-on')!.click()
    await flush()
    expect(byTest('power-error')?.textContent).toBe(power.errors.switch_failed)
    // The keyboard's place stays on what was pressed.
    expect(document.activeElement).toBe(byTest('power-turn-on'))
    expect(byTest('power-switch')?.getAttribute('aria-checked')).toBe('false')
    // Said where the words do not fit as well: on hover and to a screen reader.
    expect(byTest('power-switch')?.getAttribute('title')).toBe(power.errors.switch_failed)
    expect(byTest('power-switch')?.getAttribute('aria-describedby')).toBe(byTest('power-error')?.id)
    // It is off, as the pill says, and can be tried again.
    expect(byTest('power-state')?.textContent).toBe(en.console.powerOff)
    expect(byTest('power-turn-on')).not.toBeNull()
    // Still said after the switch was read again in the background.
    await vi.advanceTimersByTimeAsync(5000)
    await flush()
    expect(api.getSwitches.mock.calls.length).toBeGreaterThan(2)
    expect(byTest('power-error')?.textContent).toBe(power.errors.switch_failed)
  })

  it('says why it is on and not ready', async () => {
    api.getSwitches.mockResolvedValue(switches(true, { ready: false, reasons: ['AGENT_ENDPOINT_NOT_CONFIGURED'] }))
    await mount()
    expect(byTest('power-reason')?.textContent).toContain('AGENT_ENDPOINT_NOT_CONFIGURED')
    expect(document.querySelector('.titlebar-power--warn')).not.toBeNull()
    expect(byTest('power-state')?.textContent).toBe(en.console.powerOn)
    expect(byTest('power-turn-on')).toBeNull()
  })

  it('says the service did not answer, and cannot be switched until it does', async () => {
    api.getSwitches.mockResolvedValue({})
    await mount()
    expect(byTest('power-error')?.textContent).toBe(power.errors.agent_unreachable)
    expect((byTest('power-switch') as HTMLButtonElement).disabled).toBe(true)
    expect(byTest('power-state')?.textContent).toBe(en.console.powerUnread)
    expect(byTest('power-turn-on')).toBeNull()
    expect(powerEnabled.value).toBeNull()
  })

  it('shows where it stood when it cannot be read again, in all of it alike, and lets it be pressed', async () => {
    vi.useFakeTimers()
    api.getSwitches.mockResolvedValueOnce(switches(false))
    api.getSwitches.mockRejectedValue(Object.assign(new Error('x'), { response: { status: 502 } }))
    await mount()
    await vi.advanceTimersByTimeAsync(5000)
    await flush()
    expect(byTest('power-error')?.textContent).toBe(power.errors.agent_unreachable)
    expect(byTest('power-state')?.textContent).toBe(en.console.powerOff)
    expect(byTest('power-switch')?.getAttribute('aria-checked')).toBe('false')
    expect((byTest('power-switch') as HTMLButtonElement).disabled).toBe(false)
    expect(byTest('power-turn-on')).not.toBeNull()
  })
})
