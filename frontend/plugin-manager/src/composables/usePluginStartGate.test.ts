// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { panel, row } from '@/utils/permissionTab.fixtures'
import { usePermissionStartDialog } from '@/stores/permissionStartDialog'
import { usePluginDependencyInstall } from '@/stores/pluginDependencyInstall'
import { START_REVIEW_TIMEOUT_MS, readStartReview, usePluginStartGate } from './usePluginStartGate'

const api = vi.hoisted(() => ({
  getPendingPermissions: vi.fn(),
  getPermissionPanel: vi.fn(),
}))
vi.mock('@/api/pluginPermissions', () => api)
const dialogModule = vi.hoisted(() => ({ preload: vi.fn() }))
vi.mock('@/components/plugin/permissionStartDialog', () => ({ PermissionStartDialog: dialogModule }))
const pluginStore = vi.hoisted(() => ({
  start: vi.fn(),
  getPluginById: vi.fn((id: string) => ({ id, name: `Plugin ${id}` })),
}))
vi.mock('@/stores/plugin', () => ({ usePluginStore: () => pluginStore }))
const i18n = vi.hoisted(() => ({ getLocale: vi.fn(() => 'zh-CN') }))
vi.mock('@/i18n', () => i18n)
const pluginsApi = vi.hoisted(() => ({ getPythonDependencies: vi.fn() }))
vi.mock('@/api/plugins', () => pluginsApi)

const NET = 'system.network:connect'
const ENV = 'system.env:read'
const pending = (over = {}) => ({ first_use: [], incomplete: [], to_confirm: [], upgraded: [], ...over })
const flush = async () => {
  for (let n = 0; n < 10; n++) await Promise.resolve()
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  pluginStore.start.mockResolvedValue(undefined)
  pluginsApi.getPythonDependencies.mockResolvedValue({ plugin_id: 'demo', state: null, pending: false })
  dialogModule.preload.mockResolvedValue({ default: {} })
  api.getPermissionPanel.mockResolvedValue(panel({ rows: [row({ state: 'undecided', condition: null })] }))
})
afterEach(() => {
  vi.useRealTimers()
})

describe('readStartReview', () => {
  it('asks ① for a plugin never decided and ③ for one an update asks more of', async () => {
    api.getPendingPermissions.mockResolvedValue(pending({ to_confirm: [{ plugin_id: 'demo', items: [NET] }] }))
    expect((await readStartReview('demo'))?.request).toEqual({ kind: 'first', items: [NET] })
    api.getPendingPermissions.mockResolvedValue(pending({ upgraded: [{ plugin_id: 'demo', items: [NET] }] }))
    expect((await readStartReview('demo'))?.request).toEqual({ kind: 'upgrade', items: [NET] })
    expect(dialogModule.preload).toHaveBeenCalled()
  })

  it('records the UI language the panel is read in, as of the request', async () => {
    api.getPendingPermissions.mockResolvedValue(pending({ to_confirm: [{ plugin_id: 'demo', items: [NET] }] }))
    i18n.getLocale.mockReturnValue('ja')
    api.getPermissionPanel.mockImplementationOnce(async () => {
      // The language commits while the panel is on its way: the panel is still in ja.
      i18n.getLocale.mockReturnValue('ru')
      return panel({ rows: [row({ state: 'undecided', condition: null })] })
    })
    expect((await readStartReview('demo'))?.panelLocale).toBe('ja')
  })

  it('asks about the high-risk inferred items of a plugin that declares nothing', async () => {
    api.getPendingPermissions.mockResolvedValue(pending({ inferred_high: [{ plugin_id: 'demo', items: [NET] }] }))
    expect((await readStartReview('demo'))?.request).toEqual({ kind: 'inferred', items: [NET] })
    // Once decided (or with only medium and low items) the server lists none: nothing is asked.
    api.getPermissionPanel.mockClear()
    api.getPendingPermissions.mockResolvedValue(pending({ inferred_high: [] }))
    expect(await readStartReview('demo')).toBeNull()
    expect(api.getPermissionPanel).not.toHaveBeenCalled()
  })

  it.each([
    ['inferred_high', 'the scan is being redone', () => panel({ rows: [] })],
    ['upgraded', 'the scan is being redone', () => panel({ rows: [] })],
    ['inferred_high', 'it was decided between the two reads', () => panel({ rows: [row({ state: 'granted' })] })],
    ['upgraded', 'it was decided between the two reads', () => panel({ rows: [row({ state: 'denied', condition: null })] })],
  ])('asks nothing when the panel has nothing left to decide (%s, %s)', async (list, _why, read) => {
    api.getPendingPermissions.mockResolvedValue(pending({ [list]: [{ plugin_id: 'demo', items: [NET] }] }))
    api.getPermissionPanel.mockResolvedValue(read())
    expect(await readStartReview('demo')).toBeNull()
  })

  it('still asks when one listed item is left to decide', async () => {
    api.getPendingPermissions.mockResolvedValue(pending({ inferred_high: [{ plugin_id: 'demo', items: [NET, ENV] }] }))
    api.getPermissionPanel.mockResolvedValue(panel({
      rows: [row({ state: 'granted' }), row({ permission: ENV, state: 'undecided', condition: null })],
    }))
    expect((await readStartReview('demo'))?.request).toEqual({ kind: 'inferred', items: [NET, ENV] })
  })

  it('asks nothing for a plugin not listed, or only used while undecided', async () => {
    api.getPendingPermissions.mockResolvedValue(pending({
      to_confirm: [{ plugin_id: 'other', items: [NET] }],
      first_use: [{ plugin_id: 'demo', permission: NET, at: '2026-11-27T10:00:00Z', count: 1, count_is_lower_bound: false }],
    }))
    expect(await readStartReview('demo')).toBeNull()
    expect(api.getPermissionPanel).not.toHaveBeenCalled()
  })

  it.each([
    ['the pending list fails', () => api.getPendingPermissions.mockRejectedValue(new Error('offline'))],
    ['the pending list has another shape', () => api.getPendingPermissions.mockResolvedValue({})],
    ['the panel fails', () => {
      api.getPendingPermissions.mockResolvedValue(pending({ to_confirm: [{ plugin_id: 'demo', items: [NET] }] }))
      api.getPermissionPanel.mockRejectedValue(new Error('offline'))
    }],
    ['the panel has another shape', () => {
      api.getPendingPermissions.mockResolvedValue(pending({ to_confirm: [{ plugin_id: 'demo', items: [NET] }] }))
      api.getPermissionPanel.mockResolvedValue({ rows: [] })
    }],
    ['the entry\'s items are not a list', () => {
      api.getPendingPermissions.mockResolvedValue(pending({ to_confirm: [{ plugin_id: 'demo', items: 'network' }] }))
    }],
    ['the lists are not lists', () => {
      api.getPendingPermissions.mockResolvedValue(pending({ to_confirm: 'demo', upgraded: { demo: [NET] } }))
    }],
    ['the dialog cannot be loaded', () => {
      api.getPendingPermissions.mockResolvedValue(pending({ to_confirm: [{ plugin_id: 'demo', items: [NET] }] }))
      dialogModule.preload.mockRejectedValue(new Error('chunk'))
    }],
  ])('asks nothing when %s', async (_case, arrange) => {
    arrange()
    expect(await readStartReview('demo')).toBeNull()
  })

  it('gives up after a fixed short time', async () => {
    expect(START_REVIEW_TIMEOUT_MS).toBe(3000)
    vi.useFakeTimers()
    api.getPendingPermissions.mockReturnValue(new Promise(() => {}))
    const result = readStartReview('demo')
    await vi.advanceTimersByTimeAsync(START_REVIEW_TIMEOUT_MS - 1)
    let settled = false
    void result.then(() => { settled = true })
    await flush()
    expect(settled).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    expect(await result).toBeNull()
  })
})

describe('usePluginStartGate', () => {
  it('starts at once when nothing waits', async () => {
    api.getPendingPermissions.mockResolvedValue(pending())
    expect(await usePluginStartGate().startWithReview('demo')).toBe(true)
    expect(pluginStore.start).toHaveBeenCalledWith('demo')
    expect(usePermissionStartDialog().active).toBeNull()
  })

  it('starts when the reads fail', async () => {
    api.getPendingPermissions.mockRejectedValue(new Error('offline'))
    expect(await usePluginStartGate().startWithReview('demo')).toBe(true)
    expect(pluginStore.start).toHaveBeenCalledWith('demo')
  })

  it('starts when the reads time out', async () => {
    vi.useFakeTimers()
    api.getPendingPermissions.mockReturnValue(new Promise(() => {}))
    const started = usePluginStartGate().startWithReview('demo')
    await vi.advanceTimersByTimeAsync(START_REVIEW_TIMEOUT_MS)
    expect(await started).toBe(true)
    expect(pluginStore.start).toHaveBeenCalledWith('demo')
  })

  it('shows the dialog first and starts when the user chooses to', async () => {
    api.getPendingPermissions.mockResolvedValue(pending({ to_confirm: [{ plugin_id: 'demo', items: [NET] }] }))
    const started = usePluginStartGate().startWithReview('demo')
    await flush()
    const dialog = usePermissionStartDialog()
    expect(dialog.active?.request).toEqual({ kind: 'first', items: [NET] })
    expect(dialog.active?.pluginName).toBe('Plugin demo')
    expect(pluginStore.start).not.toHaveBeenCalled()
    dialog.answer(true)
    expect(await started).toBe(true)
    expect(pluginStore.start).toHaveBeenCalledTimes(1)
  })

  it('shows the dialog for the high-risk items of a plugin that declares nothing, and never blocks the start', async () => {
    api.getPendingPermissions.mockResolvedValue(pending({ inferred_high: [{ plugin_id: 'demo', items: [NET] }] }))
    const started = usePluginStartGate().startWithReview('demo')
    await flush()
    const dialog = usePermissionStartDialog()
    expect(dialog.active?.request).toEqual({ kind: 'inferred', items: [NET] })
    expect(pluginStore.start).not.toHaveBeenCalled()
    dialog.answer(true)
    expect(await started).toBe(true)
    expect(pluginStore.start).toHaveBeenCalledTimes(1)
  })

  it('sends no start when the user chooses not to start', async () => {
    api.getPendingPermissions.mockResolvedValue(pending({ upgraded: [{ plugin_id: 'demo', items: [NET] }] }))
    const started = usePluginStartGate().startWithReview('demo')
    await flush()
    usePermissionStartDialog().answer(false)
    expect(await started).toBe(false)
    expect(pluginStore.start).not.toHaveBeenCalled()
  })

  it('sends one start for clicks repeated while the dialog is open', async () => {
    api.getPendingPermissions.mockResolvedValue(pending({ to_confirm: [{ plugin_id: 'demo', items: [NET] }] }))
    const gate = usePluginStartGate()
    const first = gate.startWithReview('demo')
    await flush()
    expect(await gate.startWithReview('demo')).toBe(false)
    expect(await usePluginStartGate().startWithReview('demo')).toBe(false)
    usePermissionStartDialog().answer(true)
    expect(await first).toBe(true)
    expect(pluginStore.start).toHaveBeenCalledTimes(1)
    expect(api.getPendingPermissions).toHaveBeenCalledTimes(1)
    // Once done, the plugin can be started again.
    api.getPendingPermissions.mockResolvedValue(pending())
    expect(await gate.startWithReview('demo')).toBe(true)
    expect(pluginStore.start).toHaveBeenCalledTimes(2)
  })

  it('lets the start fail as before, and a later click try again', async () => {
    api.getPendingPermissions.mockResolvedValue(pending())
    pluginStore.start.mockRejectedValueOnce(new Error('boom'))
    const gate = usePluginStartGate()
    await expect(gate.startWithReview('demo')).rejects.toThrow('boom')
    expect(await gate.startWithReview('demo')).toBe(true)
  })
})

describe('usePermissionStartDialog', () => {
  it('a new request answers the open one with "don\'t start"; a stale answer is dropped', async () => {
    const dialog = usePermissionStartDialog()
    const base = { panel: panel(), pending: pending(), pluginName: 'x' }
    const first = dialog.ask({ ...base, request: { kind: 'first', items: [NET] } })
    const firstKey = dialog.active!.key
    const second = dialog.ask({ ...base, request: { kind: 'upgrade', items: [NET] } })
    expect(await first).toBe(false)
    dialog.answer(true, firstKey)
    expect(dialog.active?.request.kind).toBe('upgrade')
    dialog.answer(true, dialog.active!.key)
    expect(await second).toBe(true)
    expect(dialog.active).toBeNull()
  })

  it('names the plugin an answer saved something for, also from a replaced dialog', () => {
    const dialog = usePermissionStartDialog()
    dialog.answer(false)
    expect(dialog.saved).toBeNull()
    dialog.answer(false, 99, 'demo')
    expect(dialog.saved).toEqual({ pluginId: 'demo', revision: 1 })
    dialog.answer(false, 99, 'demo')
    expect(dialog.saved).toEqual({ pluginId: 'demo', revision: 2 })
  })
})

describe('dependencies locked in uv.lock', () => {
  beforeEach(() => {
    api.getPendingPermissions.mockResolvedValue(pending())  // no permission dialog
    pluginsApi.getPythonDependencies.mockResolvedValue({ plugin_id: 'demo', state: null, pending: true })
  })

  it('asks for the install first and starts once the dependencies are installed', async () => {
    const dependencyInstall = usePluginDependencyInstall()
    const started = usePluginStartGate().startWithReview('demo')
    await vi.waitFor(() => expect(dependencyInstall.active).toEqual({ pluginId: 'demo', name: 'Plugin demo' }))
    expect(pluginStore.start).not.toHaveBeenCalled()

    dependencyInstall.finish(true)

    await expect(started).resolves.toBe(true)
    expect(pluginStore.start).toHaveBeenCalledWith('demo')
  })

  it('does not start when the dialog is closed before the install', async () => {
    const dependencyInstall = usePluginDependencyInstall()
    const started = usePluginStartGate().startWithReview('demo')
    await vi.waitFor(() => expect(dependencyInstall.active).not.toBeNull())

    dependencyInstall.finish(false)

    await expect(started).resolves.toBe(false)
    expect(pluginStore.start).not.toHaveBeenCalled()
  })

  it('a plugin with nothing pending starts without the dialog', async () => {
    pluginsApi.getPythonDependencies.mockResolvedValue({ plugin_id: 'demo', state: null, pending: false })

    await expect(usePluginStartGate().startWithReview('demo')).resolves.toBe(true)
    expect(usePluginDependencyInstall().active).toBeNull()
  })

  it('a failed status read never blocks the start', async () => {
    pluginsApi.getPythonDependencies.mockRejectedValue(new Error('offline'))

    await expect(usePluginStartGate().startWithReview('demo')).resolves.toBe(true)
    expect(pluginStore.start).toHaveBeenCalledWith('demo')
  })

  it('a slow status read is given up after the same short time as the permission reads', async () => {
    vi.useFakeTimers()
    pluginsApi.getPythonDependencies.mockReturnValue(new Promise(() => {}))
    const started = usePluginStartGate().startWithReview('demo')
    await vi.advanceTimersByTimeAsync(START_REVIEW_TIMEOUT_MS)

    expect(await started).toBe(true)
    expect(pluginStore.start).toHaveBeenCalledWith('demo')
    expect(usePluginDependencyInstall().active).toBeNull()
  })

  it('the probe is silent: it runs before every manual start', async () => {
    pluginsApi.getPythonDependencies.mockResolvedValue({ plugin_id: 'demo', state: null, pending: false })
    await usePluginStartGate().startWithReview('demo')
    expect(pluginsApi.getPythonDependencies).toHaveBeenCalledWith('demo', { suppressErrorMessage: true })
  })
})

