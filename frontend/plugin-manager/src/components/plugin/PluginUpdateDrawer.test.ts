// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, reactive } from 'vue'
import { createPinia } from 'pinia'
import { usePausedMarketTasks } from '@/stores/pausedMarketTasks'

import PluginUpdateDrawer from './PluginUpdateDrawer.vue'
import type { MarketUpdateCandidate, usePluginUpdatesStore } from '@/stores/pluginUpdates'
import type { MarketUpgradePreview } from '@/stores/marketInstallTask'

type UpdatesStore = ReturnType<typeof usePluginUpdatesStore>

const mocks = vi.hoisted(() => ({
  store: null as unknown as Record<string, unknown>,
  messages: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
  t: vi.fn((key: string) => key),
}))

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: mocks.t }) }))
vi.mock('element-plus', () => ({ ElMessage: mocks.messages }))
vi.mock('@/stores/pluginUpdates', () => ({
  usePluginUpdatesStore: () => mocks.store as unknown as UpdatesStore,
}))

// The shared install-task store is exercised by its own spec; here it only has
// to look idle so the progress panel stays hidden.
// Reactive so the popup's close watcher sees slot / task changes like production.
const installTask = reactive({
  task: null as unknown,
  taskId: null as string | null,
  owner: null as string | null,
  reservation: null as string | null,
  context: null as { pluginId: string } | null,
  running: false,
  done: false,
  cancelling: false,
  dismiss: vi.fn(),
  percent: 0,
  warnings: [] as string[],
  upgradePreview: null as MarketUpgradePreview | null,
  upgradeConfirmation: 'idle',
  confirmUpgrade: vi.fn(async () => 'ok'),
  cancel: vi.fn(async () => 'ok'),
})
vi.mock('@/stores/marketInstallTask', () => ({
  useMarketInstallTaskStore: () => installTask,
}))
// The empty state's sleeping familiar loads its art on demand; its words are what matter here.
vi.mock('@/components/console/ConsoleEmpty.vue', () => ({
  default: defineComponent({ props: ['text'], setup: (props) => () => h('p', { class: 'stub-empty' }, props.text) }),
}))

function candidate(overrides: Partial<MarketUpdateCandidate> = {}): MarketUpdateCandidate {
  return {
    pluginId: 'alpha',
    marketId: '15',
    name: 'Alpha',
    channel: 'stable' as const,
    currentVersion: '1.0.0',
    latestVersion: '1.1.0',
    status: 'idle' as const,
    errorKey: null,
    needsManualUpgrade: false,
    ...overrides,
  }
}

type FakeUpdatesStore = {
  popupOpen: boolean
  candidates: MarketUpdateCandidate[]
  checking: boolean
  checkFailed: boolean
  unresolved: number
  batchRunning: boolean
  batchDone: number
  batchTotal: number
  busy: boolean
  check: ReturnType<typeof vi.fn>
  updateOne: ReturnType<typeof vi.fn>
  updateAll: ReturnType<typeof vi.fn>
  closePopup: ReturnType<typeof vi.fn>
}

function makeStore(overrides: Partial<FakeUpdatesStore> = {}): FakeUpdatesStore {
  const store = reactive({
    popupOpen: true,
    candidates: [] as MarketUpdateCandidate[],
    checking: false,
    checkFailed: false,
    unresolved: 0,
    batchRunning: false,
    batchDone: 0,
    batchTotal: 0,
    check: vi.fn(),
    updateOne: vi.fn(),
    updateAll: vi.fn(),
    closePopup: vi.fn(),
    ...overrides,
  })
  // Mirrors the real store's computed, so a test can flip the inputs and watch
  // the lock follow exactly like production.
  Object.defineProperty(store, 'busy', {
    enumerable: true,
    get: () => Boolean(
      store.checking
      || store.batchRunning
      || store.candidates.some((entry) => entry.status === 'updating'),
    ),
  })
  mocks.store = store as unknown as Record<string, unknown>
  return store as FakeUpdatesStore
}

let cleanup = () => {}

function mount() {
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(PluginUpdateDrawer)
  app.use(createPinia())
  app.component('ElIcon', defineComponent({ setup: (_, { slots }) => () => h('span', slots.default?.()) }))
  // The drawer's layer: its content is there while it is open, gone while closed.
  app.component('ElDrawer', defineComponent({
    props: { modelValue: Boolean, closeOnClickModal: Boolean, beforeClose: Function },
    emits: ['update:modelValue'],
    setup: (props, { slots, emit }) => () => (props.modelValue
      ? h('div', { class: 'stub-drawer', 'data-close-on-click-modal': String(props.closeOnClickModal) }, [
        // Esc, as Element Plus handles it: through `before-close`.
        h('button', { 'data-testid': 'stub-esc', onClick: () => (props.beforeClose ? props.beforeClose(() => emit('update:modelValue', false)) : emit('update:modelValue', false)) }),
        slots.default?.(),
      ])
      : null),
  }))
  app.component('ElTag', defineComponent({
    setup: (_, { slots }) => () => h('span', { class: 'stub-tag' }, slots.default?.()),
  }))
  app.component('ElButton', defineComponent({
    props: { disabled: Boolean, loading: Boolean, type: String, size: String },
    emits: ['click'],
    setup: (props, { emit, slots }) => () => h(
      'button',
      { disabled: props.disabled || props.loading, onClick: () => emit('click') },
      slots.default?.(),
    ),
  }))
  app.mount(root)
  cleanup = () => {
    app.unmount()
    root.remove()
  }
  return root
}

function text(root: Element): string {
  return root.textContent || ''
}

beforeEach(() => {
  vi.clearAllMocks()
  makeStore()
})

afterEach(() => {
  cleanup()
  cleanup = () => {}
})

describe('the list of updates (a drawer)', () => {
  it('only shows progress for a task this popup owns', () => {
    installTask.task = { task_id: 't', status: 'downloading', stage: 'download' }
    installTask.owner = 'panel'
    let root = mount()
    expect(root.querySelector('[data-yui-guide-id="market-install-progress"]')).toBeNull()

    cleanup()
    installTask.owner = 'float'
    root = mount()
    // The progress component is stubbed out by the mocked store module, so
    // assert on the panel wrapper this component owns.
    expect(root.querySelector('.update-list__progress')).not.toBeNull()

    installTask.task = null
    installTask.owner = null
  })

  it('renders nothing while the popup is closed', () => {
    makeStore({ popupOpen: false })
    const root = mount()
    expect(root.querySelector('[data-yui-guide-id="plugin-update-float"]')).toBeNull()
  })

  it('lists every outdated plugin with both versions and its channel', () => {
    makeStore({ candidates: [candidate(), candidate({ pluginId: 'beta', name: 'Beta', latestVersion: '2.0.0', channel: 'beta' })] })
    const root = mount()

    expect(root.querySelectorAll('.update-item')).toHaveLength(2)
    expect(text(root)).toContain('plugins.installSource.channelLabels.stable')
    expect(text(root)).toContain('plugins.installSource.channelLabels.beta')
    expect(text(root)).toContain('1.0.0')
    expect(text(root)).toContain('2.0.0')
    // The line under the title carries the count.
    expect(root.querySelector('[data-testid="plugin-update-sub"]')?.textContent).toBe('updates.sub')
  })

  it('says everything is up to date only when nothing was left unchecked', () => {
    makeStore({ candidates: [], unresolved: 0 })
    expect(text(mount())).toContain('pluginUpdates.allUpToDate')

    cleanup()
    makeStore({ candidates: [], unresolved: 2 })
    expect(text(mount())).toContain('pluginUpdates.checkIncomplete')

    // A wholesale failure reports nothing and leaves the list empty, so the
    // "up to date" copy must not be reachable through that path either.
    cleanup()
    makeStore({ candidates: [], checkFailed: true })
    expect(text(mount())).toContain('pluginUpdates.checkIncomplete')
  })

  it('shows the progress hint while the first check runs', () => {
    makeStore({ checking: true, candidates: [] })
    expect(text(mount())).toContain('pluginUpdates.checking')
  })

  it('keeps an independent check for a preview that no longer matches a candidate', async () => {
    const entry = candidate()
    makeStore({ candidates: [entry] })
    const root = mount()
    const paused = usePausedMarketTasks()
    const context = { pluginId: entry.pluginId, name: entry.name, mode: 'upgrade' as const, toVersion: entry.latestVersion }
    paused.remember({ taskId: 'other', owner: 'float', context: { ...context, channel: 'beta' } })
    await nextTick()
    expect(text(root.querySelector('.update-item__button')!)).toContain('pluginUpdates.update')
    expect(text(root.querySelector('[data-testid="market-paused-install"]')!)).toContain('market.checkSubmission')
    paused.remember({ taskId: 'mine', owner: 'float', context: { ...context, channel: entry.channel } })
    await nextTick()
    expect(text(root)).toContain('market.trackingPaused')
    expect(text(root.querySelector('.update-item__button')!)).toContain('market.checkSubmission')
    expect(root.querySelectorAll('[data-testid="market-paused-install"]')).toHaveLength(1)
    paused.forget('mine')
    paused.forget('other')
  })

  it('requests a preview for a single upgrade and reports completion', async () => {
    const store = makeStore({ candidates: [candidate()] })
    store.updateOne.mockImplementation(async () => {
      store.candidates = []
      return true
    })
    const root = mount()

    ;(root.querySelector('.update-item__button') as HTMLButtonElement).click()
    await nextTick()

    expect(store.updateOne).toHaveBeenCalledWith('alpha', { preview: true })
    expect(mocks.messages.success).toHaveBeenCalledWith('pluginUpdates.updateSucceeded')
  })

  it.each(['ok', 'conflict'])('shows upgrade changes and lets the task report confirmation (%s)', async (result) => {
    makeStore({ candidates: [candidate({ status: 'updating' })] })
    installTask.owner = 'float'
    installTask.task = { status: 'awaiting_confirmation' }
    installTask.upgradePreview = {
      current_version: '1.0.0',
      target_version: '1.1.0',
      permission_changes: [{ id: 'system.network:connect', change: 'added' }],
      lock_changed: true,
      python_version: '3.11.18',
      excluding_python_requirement: '>=3.12',
    }
    try {
      const root = mount()
      const preview = root.querySelector('.upgrade-preview')!
      expect(text(preview)).toContain('pluginUpdates.previewLockChanged')
      expect(mocks.t).toHaveBeenCalledWith('pluginUpdates.previewPermission.added', {
        permission: 'system.network:connect',
      })
      expect(mocks.t).toHaveBeenCalledWith('pluginUpdates.previewPythonMismatch', {
        current: '3.11.18', required: '>=3.12',
      })
      expect(installTask.confirmUpgrade).not.toHaveBeenCalled()
      const confirm = [...preview.querySelectorAll('button')]
        .find(button => button.textContent === 'pluginUpdates.previewConfirm')
      expect(confirm).toBeDefined()
      installTask.confirmUpgrade.mockResolvedValueOnce(result)
      confirm!.click()
      await nextTick()
      expect(installTask.confirmUpgrade).toHaveBeenCalledOnce()
      expect(mocks.messages.warning).not.toHaveBeenCalled()
    } finally {
      installTask.task = null
      installTask.owner = null
      installTask.upgradePreview = null
    }
  })

  it.each(['while_in_use_only', 'anytime_available'] as const)(
    'shows the change to undeclared permission grants (%s)',
    (change) => {
      makeStore({ candidates: [candidate({ status: 'updating' })] })
      installTask.owner = 'float'
      installTask.task = { status: 'awaiting_confirmation' }
      installTask.upgradePreview = {
        current_version: '1.0.0', target_version: '1.1.0', permission_changes: [],
        undeclared_permission_change: change,
        lock_changed: false, python_version: '3.11.18', excluding_python_requirement: null,
      }
      try {
        const preview = text(mount().querySelector('.upgrade-preview')!)
        expect(preview).toContain(`pluginUpdates.previewUndeclaredPermission.${change}`)
        expect(preview).not.toContain('pluginUpdates.previewPermissionsUnchanged')
      } finally {
        installTask.task = null
        installTask.owner = null
        installTask.upgradePreview = null
      }
    },
  )

  it('retries a transient close cancellation without a toast', async () => {
    const store = makeStore({ candidates: [candidate()] })
    installTask.taskId = 'preview'
    installTask.owner = 'float'
    installTask.upgradePreview = {
      current_version: '1.0.0', target_version: '1.1.0', permission_changes: [],
      lock_changed: false, python_version: '3.11.11', excluding_python_requirement: null,
    }
    installTask.cancel.mockResolvedValueOnce('failed').mockResolvedValueOnce('ok')
    try {
      mount()
      store.popupOpen = false
      await vi.waitFor(() => expect(installTask.cancel).toHaveBeenCalledTimes(2))
      expect(installTask.cancel).toHaveBeenLastCalledWith('float')
      expect(mocks.messages.warning).not.toHaveBeenCalled()
    } finally {
      installTask.taskId = null
      installTask.owner = null
      installTask.upgradePreview = null
    }
  })

  it.each([
    { result: 'failed', reopen: false, attempts: 2 },
    { result: 'ok', reopen: false, attempts: 1 },
    { result: 'failed', reopen: true, attempts: 1 },
  ])('finishes cancellation after closing (result: $result, reopen: $reopen)', async ({ result, reopen, attempts }) => {
    const store = makeStore({ candidates: [candidate()] })
    installTask.task = { status: 'awaiting_confirmation', cancel_requested: false }
    installTask.taskId = 'preview'
    installTask.owner = 'float'
    installTask.upgradePreview = {
      current_version: '1.0.0', target_version: '1.1.0', permission_changes: [],
      lock_changed: false, python_version: '3.11.11', excluding_python_requirement: null,
    }
    let settle!: (status: string) => void
    const request = new Promise<string>((resolve) => { settle = resolve })
    installTask.cancel.mockImplementation(async () => 'failed').mockImplementationOnce(async () => {
      installTask.cancelling = true
      try {
        return await request
      } finally {
        installTask.cancelling = false
      }
    })
    try {
      const root = mount()
      const cancelButton = [...root.querySelectorAll('.upgrade-preview button')]
        .find((button) => button.textContent === 'common.cancel') as HTMLButtonElement
      cancelButton.click()
      expect(installTask.cancel).toHaveBeenCalledTimes(1)
      store.popupOpen = false
      await nextTick()
      expect(installTask.cancel).toHaveBeenCalledTimes(1)

      if (reopen) {
        store.popupOpen = true
        await nextTick()
      }
      settle(result)
      await new Promise<void>((resolve) => setTimeout(resolve, 0))

      if (result === 'ok') {
        installTask.task = { status: 'awaiting_confirmation', cancel_requested: true }
        await nextTick()
        // A poll taken before the cancel was accepted can arrive afterward.
        installTask.task = { status: 'awaiting_confirmation', cancel_requested: false }
        await nextTick()
      }

      expect(installTask.cancel).toHaveBeenCalledTimes(attempts)
      expect(mocks.messages.warning).toHaveBeenCalledTimes(reopen ? 1 : 0)
    } finally {
      settle('ok')
      installTask.cancel.mockImplementation(async () => 'ok')
      installTask.cancelling = false
      installTask.task = null
      installTask.taskId = null
      installTask.owner = null
      installTask.upgradePreview = null
    }
  })

  it('reports a warned upgrade as a warning, not a clean success', async () => {
    const store = makeStore({ candidates: [candidate()] })
    store.updateOne.mockImplementation(async () => {
      installTask.owner = 'float'
      installTask.context = { pluginId: 'alpha' }
      installTask.warnings = ['source record not saved']
      store.candidates = []
      return true
    })
    try {
      const root = mount()

      ;(root.querySelector('.update-item__button') as HTMLButtonElement).click()
      await nextTick()

      expect(mocks.messages.success).not.toHaveBeenCalled()
      expect(mocks.messages.warning).toHaveBeenCalledWith('package.install.completedWithWarnings')
      expect(mocks.t).toHaveBeenCalledWith('package.install.completedWithWarnings', {
        plugin: 'Alpha',
        reasons: 'source record not saved',
      })
    } finally {
      installTask.owner = null
      installTask.context = null
      installTask.warnings = []
    }
  })

  it('stays quiet when the row is dropped without an upgrade', async () => {
    const store = makeStore({ candidates: [candidate()] })
    store.updateOne.mockImplementation(async () => {
      store.candidates = []
      return false
    })
    const root = mount()

    ;(root.querySelector('.update-item__button') as HTMLButtonElement).click()
    await nextTick()
    await nextTick()

    // Regression guard: a vanished row used to be read as a success.
    expect(mocks.messages.success).not.toHaveBeenCalled()
    expect(mocks.messages.error).not.toHaveBeenCalled()
  })

  it('keeps a failed plugin listed and surfaces its error', async () => {
    const store = makeStore({ candidates: [candidate()] })
    store.updateOne.mockImplementation(async () => {
      store.candidates[0]!.status = 'failed'
      store.candidates[0]!.errorKey = 'market.upgradeRollback'
      return false
    })
    const root = mount()

    ;(root.querySelector('.update-item__button') as HTMLButtonElement).click()
    await nextTick()

    expect(text(root)).toContain('market.upgradeRollback')
    expect(mocks.messages.error).toHaveBeenCalledWith('market.upgradeRollback')
  })

  it('disables the action for plugins that need the Market page', async () => {
    const store = makeStore({ candidates: [candidate({ needsManualUpgrade: true })] })
    const root = mount()

    expect(text(root)).toContain('pluginUpdates.manualRequired')
    const button = root.querySelector('.update-item__button') as HTMLButtonElement
    expect(button.disabled).toBe(true)

    button.click()
    await nextTick()
    expect(store.updateOne).not.toHaveBeenCalled()
  })

  it('updates everything through the batch action and locks the per-item buttons', async () => {
    const store = makeStore({ candidates: [candidate()] })
    const root = mount()

    const buttons = [...root.querySelectorAll('button')]
    const updateAll = buttons.find((button) => button.textContent === 'pluginUpdates.updateAll')
    expect(updateAll).toBeDefined()
    updateAll!.click()
    await nextTick()
    expect(store.updateAll).toHaveBeenCalled()

    cleanup()
    makeStore({
      candidates: [candidate()],
      batchRunning: true,
      batchTotal: 3,
      batchDone: 1,
    })
    const busyRoot = mount()
    expect(text(busyRoot)).toContain('pluginUpdates.updateAllProgress')
    expect((busyRoot.querySelector('.update-item__button') as HTMLButtonElement).disabled).toBe(true)
  })

  it('keeps the slot a queued upgrade reserved when the popup closes', async () => {
    installTask.done = true
    installTask.reservation = 'float'
    try {
      const store = makeStore({ candidates: [candidate()] })
      mount()
      store.popupOpen = false
      await nextTick()
      // Regression guard: dismissing here released the next upgrade's slot
      // mid-preflight, letting the Market page start a concurrent worker.
      expect(installTask.dismiss).not.toHaveBeenCalled()

      // The queued upgrade then fails before creating its task and releases
      // the slot: the finished panel must still be cleared, or it reappears
      // next to the failed row when the popup is reopened.
      installTask.reservation = null
      await nextTick()
      expect(installTask.dismiss).toHaveBeenCalledWith('float')
    } finally {
      installTask.done = false
      installTask.reservation = null
    }
  })

  it.each(['pending', 'downloading', 'accepted'] as const)(
    'cleans up a preview on close according to its state (%s)',
    async (state) => {
      const preview: MarketUpgradePreview = {
        current_version: '1.0.0', target_version: '1.1.0', permission_changes: [],
        lock_changed: false, python_version: '3.11.11', excluding_python_requirement: null,
      }
      const store = makeStore({ candidates: [candidate()] })
      installTask.taskId = 'preview'
      installTask.owner = 'float'
      installTask.upgradePreview = state === 'downloading' ? null : preview
      installTask.upgradeConfirmation = state === 'accepted' ? 'accepted' : 'idle'
      try {
        mount()
        store.popupOpen = false
        await nextTick()
        expect(installTask.cancel).toHaveBeenCalledTimes(state === 'pending' ? 1 : 0)

        // A download may deliver its first preview poll after the popup closed.
        installTask.upgradePreview = { ...preview }
        await nextTick()
        expect(installTask.cancel).toHaveBeenCalledTimes(state === 'accepted' ? 0 : 1)
        if (state !== 'accepted') expect(installTask.cancel).toHaveBeenCalledWith('float')
      } finally {
        installTask.taskId = null
        installTask.owner = null
        installTask.upgradePreview = null
        installTask.upgradeConfirmation = 'idle'
      }
    },
  )

  it('locks the per-item buttons while a refresh keeps the previous list', () => {
    // ``check()`` retains the old candidates while it runs, but ``updateOne``
    // refuses during a check — an enabled button would silently do nothing.
    makeStore({ candidates: [candidate()], checking: true })
    const root = mount()
    expect((root.querySelector('.update-item__button') as HTMLButtonElement).disabled).toBe(true)
  })

  it('locks the header refresh while a check or upgrade is running', async () => {
    const store = makeStore({ candidates: [candidate()] })
    const root = mount()
    const refresh = () => root.querySelector('[data-testid="plugin-update-recheck"]') as HTMLButtonElement

    expect(refresh().disabled).toBe(false)

    store.checking = true
    await nextTick()
    expect(refresh().disabled).toBe(true)

    store.checking = false
    store.candidates = [candidate({ status: 'updating' })]
    await nextTick()
    expect(refresh().disabled).toBe(true)
  })

  it('closes through the header control', async () => {
    const store = makeStore({ candidates: [candidate()] })
    const root = mount()

    const close = root.querySelector('[data-drawer-close]')
    expect(close).not.toBeNull()
    ;(close as HTMLButtonElement).click()
    await nextTick()

    expect(store.closePopup).toHaveBeenCalled()
  })

  it('re-checks on demand from the header control', async () => {
    const store = makeStore({ candidates: [candidate()] })
    const root = mount()

    const refresh = root.querySelector('[data-testid="plugin-update-recheck"]')
    expect(refresh).not.toBeNull()
    ;(refresh as HTMLButtonElement).click()
    await nextTick()

    expect(store.check).toHaveBeenCalledWith({ force: true })
  })

  it('is not closed by a click beside it, and Esc waits while updates or a preview are under way', async () => {
    const store = makeStore({ candidates: [candidate()] })
    const root = mount()
    expect(root.querySelector('.stub-drawer')?.getAttribute('data-close-on-click-modal')).toBe('false')

    store.batchRunning = true
    await nextTick()
    ;(root.querySelector('[data-testid="stub-esc"]') as HTMLButtonElement).click()
    await nextTick()
    expect(store.closePopup).not.toHaveBeenCalled()

    store.batchRunning = false
    installTask.upgradePreview = { current_version: '1.0.0', target_version: '1.1.0' } as MarketUpgradePreview
    await nextTick()
    ;(root.querySelector('[data-testid="stub-esc"]') as HTMLButtonElement).click()
    await nextTick()
    expect(store.closePopup).not.toHaveBeenCalled()

    installTask.upgradePreview = null
    await nextTick()
    ;(root.querySelector('[data-testid="stub-esc"]') as HTMLButtonElement).click()
    await nextTick()
    expect(store.closePopup).toHaveBeenCalledTimes(1)
  })
})

