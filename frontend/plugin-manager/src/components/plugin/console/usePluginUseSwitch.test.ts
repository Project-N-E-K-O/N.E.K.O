// @vitest-environment happy-dom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent } from 'vue'
import { usePluginUseSwitch } from './usePluginUseSwitch'

/**
 * The card's switch means "use this plugin": two settings on the server (running now, starting
 * with N.E.K.O), changed together; the second failing undoes the first.
 */

const store = vi.hoisted(() => ({
  start: vi.fn(async () => undefined),
  stop: vi.fn(async () => undefined),
  setAutoStart: vi.fn(async () => undefined),
}))
const gate = vi.hoisted(() => ({ startWithReview: vi.fn(async () => true) }))
const message = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))

vi.mock('@/stores/plugin', () => ({ usePluginStore: () => store }))
vi.mock('@/composables/usePluginStartGate', () => ({ usePluginStartGate: () => gate }))
vi.mock('element-plus', () => ({ ElMessage: message }))
vi.mock('./words', () => ({ usePluginConsoleWords: () => ({ w: (key: string) => key }) }))

function useSwitch() {
  let api!: ReturnType<typeof usePluginUseSwitch>
  const app = createApp(defineComponent({ setup() { api = usePluginUseSwitch(); return () => null } }))
  app.mount(document.createElement('div'))
  return api
}

const plugin = (over: Record<string, unknown> = {}) => ({ id: 'mail', name: 'Mail', autoStart: false, ...over })

beforeEach(() => {
  vi.clearAllMocks()
  gate.startWithReview.mockResolvedValue(true)
  store.setAutoStart.mockResolvedValue(undefined)
  store.stop.mockResolvedValue(undefined)
  store.start.mockResolvedValue(undefined)
  vi.spyOn(console, 'warn').mockImplementation(() => {})
})

describe('the "use this plugin" switch', () => {
  it('on: starts it through the start review, then lets it start with N.E.K.O', async () => {
    const { flip } = useSwitch()
    await expect(flip(plugin(), true)).resolves.toBe(true)
    expect(gate.startWithReview).toHaveBeenCalledWith('mail')
    expect(store.setAutoStart).toHaveBeenCalledWith('mail', true)
    expect(gate.startWithReview.mock.invocationCallOrder[0]).toBeLessThan(store.setAutoStart.mock.invocationCallOrder[0]!)
    expect(message.success).toHaveBeenCalledWith('installed.switchedOn')
  })

  it('on: changes nothing when the start review is turned down', async () => {
    gate.startWithReview.mockResolvedValue(false)
    const { flip } = useSwitch()
    await expect(flip(plugin(), true)).resolves.toBe(false)
    expect(store.setAutoStart).not.toHaveBeenCalled()
    expect(message.success).not.toHaveBeenCalled()
    expect(message.error).not.toHaveBeenCalled()
  })

  it('on: stops it again when starting with N.E.K.O could not be set', async () => {
    store.setAutoStart.mockRejectedValue(new Error('refused'))
    const { flip } = useSwitch()
    await expect(flip(plugin(), true)).resolves.toBe(false)
    expect(store.stop).toHaveBeenCalledWith('mail')
    expect(message.error).toHaveBeenCalledWith('installed.switchOnFailed')
  })

  it('on: says where it is left when even the undo fails', async () => {
    store.setAutoStart.mockRejectedValue(new Error('refused'))
    store.stop.mockRejectedValue(new Error('gone'))
    const { flip } = useSwitch()
    await flip(plugin(), true)
    expect(message.error).toHaveBeenCalledWith('installed.switchUndoFailed')
  })

  it('on: a start that fails changes nothing else', async () => {
    gate.startWithReview.mockRejectedValue(new Error('down'))
    const { flip } = useSwitch()
    await expect(flip(plugin(), true)).resolves.toBe(false)
    expect(store.setAutoStart).not.toHaveBeenCalled()
    expect(message.error).toHaveBeenCalledWith('installed.switchOnFailed')
  })

  it('off: stops it, then no longer starts it by itself', async () => {
    const { flip } = useSwitch()
    await expect(flip(plugin({ autoStart: true }), false)).resolves.toBe(true)
    expect(store.stop).toHaveBeenCalledWith('mail')
    expect(store.setAutoStart).toHaveBeenCalledWith('mail', false)
    expect(message.success).toHaveBeenCalledWith('installed.switchedOff')
  })

  it('off: starts it again when its starting by itself could not be turned off', async () => {
    store.setAutoStart.mockRejectedValue(new Error('refused'))
    const { flip } = useSwitch()
    await expect(flip(plugin({ autoStart: true }), false)).resolves.toBe(false)
    expect(store.start).toHaveBeenCalledWith('mail')
    expect(message.error).toHaveBeenCalledWith('installed.switchOffFailed')
  })

  it('off: a stop that fails changes nothing else', async () => {
    store.stop.mockRejectedValue(new Error('busy'))
    const { flip } = useSwitch()
    await expect(flip(plugin({ autoStart: true }), false)).resolves.toBe(false)
    expect(store.setAutoStart).not.toHaveBeenCalled()
    expect(message.error).toHaveBeenCalledWith('installed.switchOffFailed')
  })

  it('a workbench project only starts and stops: it never starts by itself', async () => {
    const { flip } = useSwitch()
    await flip(plugin({ source: 'project' }), true)
    await flip(plugin({ source: 'project', autoStart: true }), false)
    expect(store.setAutoStart).not.toHaveBeenCalled()
    expect(store.stop).toHaveBeenCalledTimes(1)
  })

  it('a second flip while the first runs does nothing', async () => {
    let release!: (value: boolean) => void
    gate.startWithReview.mockReturnValue(new Promise((resolve) => { release = resolve }))
    const a = useSwitch()
    const b = useSwitch()
    const first = a.flip(plugin(), true)
    expect(a.isBusy('mail')).toBe(true)
    await expect(b.flip(plugin(), false)).resolves.toBe(false)
    expect(store.stop).not.toHaveBeenCalled()
    release(true)
    await first
    expect(a.isBusy('mail')).toBe(false)
  })
})
