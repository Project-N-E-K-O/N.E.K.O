// @vitest-environment happy-dom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent } from 'vue'
import { inUse, usePluginUseSwitch } from './usePluginUseSwitch'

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
const confirm = vi.hoisted(() => vi.fn())
vi.mock('element-plus', () => ({ ElMessage: message, ElMessageBox: { confirm } }))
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
  confirm.mockImplementation(async (label) => {
    label.children[0].props.onChange({ target: { checked: true } })
  })
  gate.startWithReview.mockResolvedValue(true)
  store.setAutoStart.mockResolvedValue(undefined)
  store.stop.mockResolvedValue(undefined)
  store.start.mockResolvedValue(undefined)
  vi.spyOn(console, 'warn').mockImplementation(() => {})
})

describe('the "use this plugin" switch', () => {
  it('does not revive a legacy disabled auto-start on a one-time start', async () => {
    const { flip } = useSwitch()
    confirm.mockResolvedValueOnce(undefined)
    await expect(flip(plugin({ autoStart: true, runtime_enabled: false }), true)).resolves.toBe(true)
    expect(store.setAutoStart).toHaveBeenCalledWith('mail', false)
  })

  it('defaults to starting once and does nothing on cancel', async () => {
    const { flip } = useSwitch()
    confirm.mockRejectedValueOnce('cancel').mockResolvedValueOnce('confirm')
    await expect(flip(plugin(), true)).resolves.toBe(false)
    expect(gate.startWithReview).not.toHaveBeenCalled()
    await expect(flip(plugin(), true)).resolves.toBe(true)
    expect(gate.startWithReview).toHaveBeenCalledTimes(1)
    expect(store.setAutoStart).not.toHaveBeenCalled()
  })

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
    await expect(flip(plugin({ autoStart: true, status: 'running' }), false)).resolves.toBe(true)
    expect(store.stop).toHaveBeenCalledWith('mail')
    expect(store.setAutoStart).toHaveBeenCalledWith('mail', false)
    expect(message.success).toHaveBeenCalledWith('installed.switchedOff')
  })

  it('off: starts it again when its starting by itself could not be turned off', async () => {
    store.setAutoStart.mockRejectedValue(new Error('refused'))
    const { flip } = useSwitch()
    await expect(flip(plugin({ autoStart: true, status: 'running' }), false)).resolves.toBe(false)
    expect(gate.startWithReview).toHaveBeenCalledWith('mail')
    expect(message.error).toHaveBeenCalledWith('installed.switchOffFailed')
  })

  it('off: a stop that fails changes nothing else', async () => {
    store.stop.mockRejectedValue(new Error('busy'))
    const { flip } = useSwitch()
    await expect(flip(plugin({ autoStart: true, status: 'running' }), false)).resolves.toBe(false)
    expect(store.setAutoStart).not.toHaveBeenCalled()
    expect(message.error).toHaveBeenCalledWith('installed.switchOffFailed')
  })

  it('a workbench project only starts and stops: it never starts by itself', async () => {
    const { flip } = useSwitch()
    await flip(plugin({ source: 'project' }), true)
    await flip(plugin({ source: 'project', autoStart: true, status: 'running' }), false)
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

  it('on: sends the approval a new install still waits for, even when it is set to start already', async () => {
    const { flip } = useSwitch()
    await flip(plugin({ autoStart: true, autostart_pending: true }), true)
    expect(store.setAutoStart).toHaveBeenCalledWith('mail', true)
    store.setAutoStart.mockClear()
    // Turned off by an older stop, set to start and running now: auto-start lifts that too.
    await flip(plugin({ status: 'running', autoStart: true, runtime_enabled: false }), true)
    expect(store.setAutoStart).toHaveBeenCalledWith('mail', true)
    store.setAutoStart.mockClear()
    await flip(plugin({ autoStart: true, autostart_pending: false }), true)
    expect(store.setAutoStart).not.toHaveBeenCalled()
  })

  it('on: for a plugin running already, only sets it to start with N.E.K.O (nothing to stop if that fails)', async () => {
    store.setAutoStart.mockRejectedValueOnce(new Error('refused'))
    const { flip } = useSwitch()
    await expect(flip(plugin({ status: 'running' }), true)).resolves.toBe(false)
    expect(gate.startWithReview).not.toHaveBeenCalled()
    expect(store.stop).not.toHaveBeenCalled()
    expect(message.error).toHaveBeenCalledWith('installed.switchOnFailed')
  })

  it('off: for a plugin stopped already but set to start, only undoes that (nothing to start again if that fails)', async () => {
    const { flip } = useSwitch()
    await expect(flip(plugin({ status: 'crashed', autoStart: true }), false)).resolves.toBe(true)
    expect(store.stop).not.toHaveBeenCalled()
    expect(store.setAutoStart).toHaveBeenCalledWith('mail', false)
    store.setAutoStart.mockRejectedValueOnce(new Error('refused'))
    await expect(flip(plugin({ status: 'stopped', autoStart: true }), false)).resolves.toBe(false)
    expect(store.start).not.toHaveBeenCalled()
    expect(message.error).toHaveBeenCalledWith('installed.switchOffFailed')
  })
})

describe('whether a plugin is in use', () => {
  it('is running now, or set to start with N.E.K.O (a workbench project never starts by itself)', () => {
    expect(inUse(plugin({ status: 'running' }))).toBe(true)
    expect(inUse(plugin({ status: 'crashed', autoStart: true }))).toBe(true)
    expect(inUse(plugin({ status: 'stopped', autoStart: true }))).toBe(true)
    expect(inUse(plugin({ status: 'stopped' }))).toBe(false)
    expect(inUse(plugin({ status: 'stopped', autoStart: true, source: 'project' }))).toBe(false)
    // Set to start, but the approval of a new install is still awaited: it would not start next time.
    expect(inUse(plugin({ status: 'stopped', autoStart: true, autostart_pending: true }))).toBe(false)
    expect(inUse(plugin({ status: 'running', autoStart: true, autostart_pending: true }))).toBe(true)
    // Set to start, but turned off (an older stop left that): it would not start next time either.
    expect(inUse(plugin({ status: 'stopped', autoStart: true, runtime_enabled: false }))).toBe(false)
    expect(inUse(plugin({ status: 'running', autoStart: true, runtime_enabled: false }))).toBe(true)
  })
})

