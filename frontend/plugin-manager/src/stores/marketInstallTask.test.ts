// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { usePausedMarketTasks } from './pausedMarketTasks'

import { fetchBridge } from '@/api/marketBridge'
import * as i18nModule from '@/i18n'
import { storedMarketTask, storedTaskStillKnown, useMarketInstallTaskStore, type MarketInstallContext } from './marketInstallTask'

vi.mock('@/api/marketBridge', () => ({
  fetchBridge: vi.fn(),
}))

const POLL_MS = 800

function context(overrides: Partial<MarketInstallContext> = {}): MarketInstallContext {
  return {
    pluginId: 'neko_live',
    name: 'NEKO Live',
    mode: 'upgrade',
    channel: 'stable',
    fromVersion: '0.1.6',
    toVersion: '0.1.9',
    ...overrides,
  }
}

function task(body: Record<string, unknown>) {
  return { ok: true, status: 200, json: async () => body }
}

/** One poll: advance the fake clock past the poll interval and let the loop run. */
async function tick(): Promise<void> {
  await vi.advanceTimersByTimeAsync(POLL_MS)
}

beforeEach(() => {
  sessionStorage.clear()
  setActivePinia(createPinia())
  // reset, not clear: an unconsumed ``mockResolvedValueOnce`` would otherwise
  // bleed into the next test's first poll.
  vi.resetAllMocks()
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
})

async function drainPollLoop(): Promise<void> {
  useMarketInstallTaskStore().dismiss()
  // Let the parked ``sleep`` wake up once so it can observe the generation bump.
  await vi.advanceTimersByTimeAsync(POLL_MS * 2)
}

afterEach(async () => {
  await drainPollLoop()
  vi.useRealTimers()
})

describe('market install task store — tracking', () => {
  it('confirms only on request and does not reopen the preview on a late poll', async () => {
    const preview = {
      current_version: '0.1.6', target_version: '0.1.9', permission_changes: [],
      lock_changed: false, python_version: '3.11.18', excluding_python_requirement: null,
    }
    const awaiting = {
      task_id: 't', status: 'awaiting_confirmation', stage: 'verify', upgrade_preview: preview,
    }
    const request = vi.mocked(fetchBridge)
    request.mockResolvedValueOnce(task(awaiting) as never)
    const store = useMarketInstallTaskStore()
    const pending = store.track('t', context(), 'float')
    await tick()

    expect(store.running).toBe(true)
    expect(store.upgradePreview).toEqual(preview)
    expect(request.mock.calls.map(([path]) => path)).toEqual(['/market/tasks/t'])
    request.mockResolvedValueOnce(task({ status: 'verifying' }) as never)
    await expect(store.confirmUpgrade()).resolves.toBe('ok')
    expect(request).toHaveBeenLastCalledWith(
      '/market/tasks/t/confirm-upgrade', { method: 'POST' }, { throwOnTransportError: true },
    )

    request.mockResolvedValueOnce(task(awaiting) as never)
    await tick()
    expect(store.upgradePreview).toBeNull()
    await expect(store.confirmUpgrade()).resolves.toBe('unavailable')
    request.mockResolvedValueOnce(task({ task_id: 't', status: 'completed', stage: 'completed' }) as never)
    await tick()
    await expect(pending).resolves.toEqual({ ok: true })
  })

  it('preserves structured size failure metadata and known total without reporting a completed download', async () => {
    const details = { actual_bytes: 629145600, maximum_bytes: 524288000, size_source: 'content_length' }
    vi.mocked(fetchBridge).mockResolvedValueOnce(task({
      task_id: 't', status: 'failed', stage: 'download', progress: 0.1,
      downloaded_bytes: 0, total_bytes: 629145600,
      error_code: 'package_size_exceeded', error_details: details, retryable: false,
    }) as never)
    const store = useMarketInstallTaskStore()
    const pending = store.track('t', context(), 'panel')
    await tick()
    await expect(pending).resolves.toEqual({
      ok: false, errorKey: 'market.packageSizeExceeded', errorCode: 'package_size_exceeded',
    })
    expect(store.task?.error_details).toEqual(details)
    expect(store.task?.retryable).toBe(false)
    expect(store.transferText).toBe('0 B / 600.0 MiB')
    expect(store.steps.find(step => step.id === 'download')?.state).toBe('failed')
  })

  it('polls to completion and exposes the final state', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.2, downloaded_bytes: 100, total_bytes: 1000 }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'completed', stage: 'completed', progress: 1 }) as never)

    const store = useMarketInstallTaskStore()
    const pending = store.track('t', context(), 'panel')

    expect(store.running).toBe(true)
    await tick()
    expect(store.task?.stage).toBe('download')
    await tick()
    await expect(pending).resolves.toEqual({ ok: true })

    expect(store.running).toBe(false)
    expect(store.done).toBe(true)
    expect(store.percent).toBe(100)
    expect(store.barStatus).toBe('success')
  })

  it('marks a completed task with install warnings as a warning', async () => {
    vi.mocked(fetchBridge).mockResolvedValueOnce(
      task({
        task_id: 't',
        status: 'completed',
        stage: 'completed',
        progress: 1,
        install_source_warning: 'lock unavailable; ledger not written',
      }) as never,
    )

    const store = useMarketInstallTaskStore()
    const pending = store.track('t', context(), 'panel')
    await tick()
    await expect(pending).resolves.toEqual({ ok: true })

    expect(store.warnings).toEqual(['lock unavailable', 'ledger not written'])
    expect(store.barStatus).toBe('warning')
  })

  it('uses the polled task error after a preview confirmation conflict', async () => {
    const request = vi.mocked(fetchBridge)
    request.mockResolvedValueOnce(task({
      task_id: 't', status: 'awaiting_confirmation', stage: 'verify',
      upgrade_preview: { current_version: '1.0.0', target_version: '2.0.0' },
    }) as never)
    const store = useMarketInstallTaskStore()
    const pending = store.track('t', context(), 'float')
    await tick()

    request.mockResolvedValueOnce({ ok: false, status: 409 } as never)
    await expect(store.confirmUpgrade()).resolves.toBe('conflict')
    request.mockResolvedValueOnce(task({
      task_id: 't', status: 'failed', stage: 'verify', error_code: 'plugin_upgrade_preview_expired',
    }) as never)
    await tick()
    await expect(pending).resolves.toMatchObject({
      ok: false, errorKey: 'pluginUpdates.previewExpired', errorCode: 'plugin_upgrade_preview_expired',
    })
  })

  it('maps a failed task to its preserved stage and error key', async () => {
    vi.mocked(fetchBridge).mockResolvedValue(
      task({
        task_id: 't',
        status: 'failed',
        stage: 'replace',
        progress: 0.8,
        error_code: 'upgrade_rollback_completed',
      }) as never,
    )

    const store = useMarketInstallTaskStore()
    const outcome = await (async () => {
      const p = store.track('t', context(), 'panel')
      await tick()
      return p
    })()

    expect(outcome.ok).toBe(false)
    expect(outcome.errorKey).toBe('market.upgradeRollback')
    expect(store.barStatus).toBe('exception')
    expect(store.steps.map((step) => step.state)).toEqual(['done', 'done', 'failed', 'pending'])
  })

  it('refuses to track a second task while one is running', async () => {
    vi.mocked(fetchBridge).mockResolvedValue(
      task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.2 }) as never,
    )

    const store = useMarketInstallTaskStore()
    const first = store.track('t', context(), 'panel')
    await tick()

    await expect(store.track('other', context(), 'panel')).resolves.toEqual({
      ok: false,
      errorKey: 'market.installAlreadyRunning',
      refused: true,
    })
    expect(store.taskId).toBe('t')

    store.dismiss()
    await tick()
    await expect(first).resolves.toEqual({ ok: false, aborted: true })
  })

  it('reports a dropped track as aborted, not as a failure', async () => {
    vi.mocked(fetchBridge).mockResolvedValue(
      task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.2 }) as never,
    )

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick()

    store.dismiss()
    await tick()

    await expect(p).resolves.toEqual({ ok: false, aborted: true })
  })

  it('reports a failure as aborted when the dialog closed while its words loaded', async () => {
    vi.mocked(fetchBridge).mockResolvedValueOnce(task({
      task_id: 't', status: 'failed', stage: 'install', progress: 0.5,
      error_code: 'plugin_permissions_write_failed',
    }) as never)
    let release!: () => void
    const ready = vi.spyOn(i18nModule, 'messageKeyReady').mockImplementation(
      (key) => new Promise((resolve) => { release = () => resolve(key) }),
    )

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick()
    expect(ready).toHaveBeenCalledWith('pluginConsent.errors.writeFailed')

    store.dismiss()
    release()
    await expect(p).resolves.toEqual({ ok: false, aborted: true })
    ready.mockRestore()
  })

  it('leaves the task terminal after the 404 lockout so later installs still work', async () => {
    vi.mocked(fetchBridge).mockResolvedValue({ status: 404 } as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    for (let i = 0; i < 15; i += 1) await tick()
    await expect(p).resolves.toEqual({ ok: false, errorKey: 'market.installTaskLost', trackingLost: true })

    // Regression guard: a non-terminal placeholder used to leave `running` true
    // forever, which disabled every later install and could never be dismissed.
    expect(store.running).toBe(false)
    expect(store.done).toBe(true)
    expect(store.errorKey).toBe('market.installTaskLost')

    vi.mocked(fetchBridge).mockResolvedValue(
      task({ task_id: 'next', status: 'completed', stage: 'completed', progress: 1 }) as never,
    )
    const next = store.track('next', context(), 'panel')
    await tick()
    await expect(next).resolves.toEqual({ ok: true })
  })

  it('leaves the task terminal after a rejected token', async () => {
    vi.mocked(fetchBridge).mockResolvedValue({ status: 403 } as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    for (let i = 0; i < 15; i += 1) await tick()
    await expect(p).resolves.toEqual({ ok: false, errorKey: 'market.pairRequired', trackingLost: true })

    expect(store.running).toBe(false)
    expect(store.done).toBe(true)
    expect(store.errorKey).toBe('market.pairRequired')
    expect(store.barStatus).toBe('exception')
  })

  it('gives up after a run of 404s', async () => {
    vi.mocked(fetchBridge).mockResolvedValue({ status: 404 } as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    for (let i = 0; i < 15; i += 1) await tick()

    await expect(p).resolves.toEqual({ ok: false, errorKey: 'market.installTaskLost', trackingLost: true })
  })

  it('gives up after a run of rejected tokens, not on the first one', async () => {
    vi.mocked(fetchBridge).mockResolvedValue({ status: 403 } as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    for (let i = 0; i < 14; i += 1) await tick()
    // A brief 403 burst must not abandon a task the backend is still running.
    expect(store.running).toBe(true)

    await tick()
    await expect(p).resolves.toEqual({ ok: false, errorKey: 'market.pairRequired', trackingLost: true })
  })

  it('stops holding the slot when no bridge token can be obtained', async () => {
    vi.mocked(fetchBridge).mockResolvedValue(null as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    for (let i = 0; i < 15; i += 1) await tick()

    // Regression guard: a missing token used to be polled forever, keeping the
    // task running and refusing every later install until a reload.
    await expect(p).resolves.toEqual({ ok: false, errorKey: 'market.pairRequired', trackingLost: true })
    expect(store.running).toBe(false)
  })

  it('recovers when the token comes back within the tolerance', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(null as never)
      .mockResolvedValueOnce({ status: 403 } as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'completed', stage: 'completed', progress: 1 }) as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    for (let i = 0; i < 3; i += 1) await tick()

    await expect(p).resolves.toEqual({ ok: true })
  })

  it.each(['network', 'server', 'invalid', 'unknown', 'mismatched', 'mixed'])('pauses tracking after repeated %s failures without claiming the host failed', async kind => {
    let reads = 0
    vi.mocked(fetchBridge).mockImplementation(async () => {
      const failure = kind === 'mixed' ? ['network', 'server', 'invalid', 'missing', 'auth'][reads++ % 5] : kind
      if (failure === 'network') throw new TypeError('offline')
      if (failure === 'invalid') return Response.json({})
      if (failure === 'unknown') return Response.json({ task_id: 't', status: 'unknown' })
      if (failure === 'mismatched') return Response.json({ task_id: 'other', status: 'completed' })
      return new Response(null, { status: failure === 'auth' ? 403 : failure === 'missing' ? 404 : 503 })
    })
    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    for (let i = 0; i < 14; i++) await tick()
    expect(store.running).toBe(true)
    await tick()
    expect(store.running).toBe(false)
    await expect(p).resolves.toMatchObject({ ok: false, trackingLost: true, paused: true, errorKey: 'market.trackingPaused' })
    expect(store.task).toBeNull()
    expect(storedMarketTask()).toBeNull()
    expect(store.reserve('handoff')).toBe(true)
    store.release('handoff')
  })

  it('preserves independent interrupted tasks across reloads and clears only the recovered task', async () => {
    vi.mocked(fetchBridge).mockRejectedValue(new TypeError('offline'))
    const store = useMarketInstallTaskStore()
    for (const id of ['a', 'b', 'a']) {
      const attempt = store.track(id, context({ pluginId: 'market-' + id }), 'handoff')
      for (let i = 0; i < 15; i++) await tick()
      await expect(attempt).resolves.toMatchObject({ paused: true })
    }
    setActivePinia(createPinia())
    const saved = usePausedMarketTasks()
    expect(saved.tasks.map(item => item.taskId)).toEqual(['a', 'b'])
    expect(saved.findTarget('a', '0.1.9')?.taskId).toBe('a')
    expect(saved.findTarget('a', '1.0.0')).toBeUndefined()
    expect(saved.findTarget('a', '')).toBeUndefined()
    expect(saved.findTarget('a', '0.1.9', 'beta')).toBeUndefined()
    vi.mocked(fetchBridge).mockResolvedValueOnce(Response.json({ task_id: 'a', status: 'completed' }))
    vi.mocked(fetchBridge).mockResolvedValueOnce(Response.json({ installed: [{
      plugin_id: 'alpha', effective_source: 'market', effective_version: '0.1.9',
      latest_install_source: { plugin_market_id: 'a', channel: 'stable' },
    }] }))
    const resumed = useMarketInstallTaskStore().track('a', context({ pluginId: 'market-a' }), 'handoff')
    await tick()
    await expect(resumed).resolves.toEqual({ ok: true })
    expect(saved.tasks.map(item => item.taskId)).toEqual(['b'])
  })

  it.each(['absent', 'manual', 'different release', 'different channel', 'different plugin', 'unavailable'])(
    'does not present a recovered completion as current when the installation is %s', async state => {
      const paused = usePausedMarketTasks()
      const ctx = context({ pluginId: 'market-42' })
      paused.remember({ taskId: 'prior', owner: 'panel', context: ctx })
      const entry = {
        plugin_id: 'alpha', effective_source: state === 'manual' ? 'manual' : 'market',
        effective_version: state === 'different release' ? '0.1.5' : '0.1.9',
        latest_install_source: {
          plugin_market_id: state === 'different plugin' ? '25' : '42',
          channel: state === 'different channel' ? 'beta' : 'stable',
        },
      }
      vi.mocked(fetchBridge)
        .mockResolvedValueOnce(Response.json({ task_id: 'prior', status: 'completed' }))
        .mockResolvedValueOnce(state === 'unavailable' ? new Response(null, { status: 503 })
          : Response.json({ installed: state === 'absent' ? [] : [entry] }))
      const store = useMarketInstallTaskStore()
      const result = store.track('prior', ctx, 'panel')
      await tick()
      await expect(result).resolves.toMatchObject(state === 'unavailable'
        ? { ok: false, paused: true } : { ok: false, superseded: true })
      expect(store.task).toBeNull()
      expect(paused.tasks).toHaveLength(state === 'unavailable' ? 1 : 0)
    },
  )

  it('retains the original panel record when the paused list cannot be saved', async () => {
    const store = useMarketInstallTaskStore()
    vi.mocked(fetchBridge).mockRejectedValue(new TypeError('offline'))
    const poll = store.track('saved', context(), 'panel')
    expect(storedMarketTask()?.taskId).toBe('saved')
    const storage = sessionStorage
    vi.stubGlobal('sessionStorage', {
      getItem: storage.getItem.bind(storage),
      removeItem: storage.removeItem.bind(storage),
      setItem: () => { throw new DOMException('full', 'QuotaExceededError') },
    })
    try {
      for (let i = 0; i < 15; i++) await tick()
      await expect(poll).resolves.toMatchObject({ paused: true, preserveRecovery: true })
      expect(storedMarketTask()?.taskId).toBe('saved')
      expect(store.running).toBe(false)
    } finally {
      vi.unstubAllGlobals()
    }
    const paused = usePausedMarketTasks()
    expect(paused.remember(paused.tasks[0]!)).toBe(true)
    paused.forget('saved')
    expect(storedMarketTask()).toBeNull()
  })

  it('only restores known task fields, never a submission or invalid task path', () => {
    const saved = { owner: 'handoff', taskId: 'ok', context: context() }
    sessionStorage.setItem('neko_market_paused_tasks', JSON.stringify([
      null, { ...saved, taskId: '../bad' }, { ...saved, context: { ...context(), channel: 1 } },
      { ...saved, requestId: 'unrelated', context: { ...context(), other: 'not needed' } },
    ]))
    expect(usePausedMarketTasks().tasks).toEqual([saved])
  })

  it('resets the outage budget on a valid status even if the progress has not changed', async () => {
    vi.mocked(fetchBridge).mockRejectedValue(new TypeError('Failed to fetch'))

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    for (let i = 0; i < 14; i++) await tick()
    vi.mocked(fetchBridge).mockResolvedValueOnce(task({ task_id: 't', status: 'running', stage: 'download' }) as never)
    await tick()
    for (let i = 0; i < 14; i++) await tick()
    expect(store.running).toBe(true)

    vi.mocked(fetchBridge).mockResolvedValue(
      task({ task_id: 't', status: 'completed', stage: 'completed', progress: 1 }) as never,
    )
    await tick()
    await expect(p).resolves.toEqual({ ok: true })
  })

  it('keeps polling when the bridge is temporarily unreachable', async () => {
    vi.mocked(fetchBridge)
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce(task({ task_id: 't', status: 'completed', stage: 'completed', progress: 1 }) as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick()
    await tick()

    await expect(p).resolves.toEqual({ ok: true })
  })

  it('flags overtime without faking a failure', async () => {
    vi.mocked(fetchBridge).mockResolvedValue(
      task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.2 }) as never,
    )

    const store = useMarketInstallTaskStore()
    void store.track('t', context(), 'panel')
    await tick()
    expect(store.overtime).toBe(false)

    await vi.advanceTimersByTimeAsync(3 * 60 * 1000)
    expect(store.overtime).toBe(true)
    expect(store.running).toBe(true)
    store.dismiss()
  })
})

describe('market install task store — download speed', () => {
  it('derives speed and ETA from successive byte counters', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.2, downloaded_bytes: 0, total_bytes: 8_000_000 }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.4, downloaded_bytes: 800_000, total_bytes: 8_000_000 }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.6, downloaded_bytes: 1_600_000, total_bytes: 8_000_000 }) as never)

    const store = useMarketInstallTaskStore()
    void store.track('t', context(), 'panel')

    await tick()
    expect(store.speed).toBeNull() // one sample is not a rate

    await tick()
    expect(store.speed).toBeCloseTo(1_000_000, -3) // 800KB per 800ms
    await tick()
    expect(store.speed).toBeCloseTo(1_000_000, -3)
    expect(store.eta).toBe(6) // (8MB - 1.6MB) / 1MB/s

    expect(store.transferText).toContain('1.5 MiB / 7.6 MiB')
    expect(store.transferText).toContain('976.6 KiB/s')
    expect(store.transferText).toContain('6s')
    store.dismiss()
  })

  it('drops the rate instead of going negative when the backend resets the counter', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'verify', progress: 0.7, downloaded_bytes: 5_000_000, total_bytes: 5_000_000 }) as never)
      // Mirror fallback: progress is dragged back to the download range and the
      // byte counter restarts from zero while the stage stays "verify".
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'verify', progress: 0.1, downloaded_bytes: 0, total_bytes: null }) as never)

    const store = useMarketInstallTaskStore()
    void store.track('t', context(), 'panel')

    await tick()
    await tick()

    expect(store.speed).toBeNull()
    expect(store.eta).toBeNull()
    expect(store.transferText).toBe('') // not in the download stage any more
    store.dismiss()
  })

  it('never lets the bar move backwards', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'verifying', stage: 'verify', progress: 0.7 }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.1 }) as never)

    const store = useMarketInstallTaskStore()
    void store.track('t', context(), 'panel')

    await tick()
    expect(store.percent).toBe(70)
    await tick()
    expect(store.percent).toBe(70)
    store.dismiss()
  })

  it('reports speed without an ETA when the server sent no content length', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.2, downloaded_bytes: 0, total_bytes: null }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.3, downloaded_bytes: 400_000, total_bytes: null }) as never)

    const store = useMarketInstallTaskStore()
    void store.track('t', context(), 'panel')
    await tick()
    await tick()

    expect(store.speed).toBeCloseTo(500_000, -3)
    expect(store.eta).toBeNull()
    expect(store.transferText).toBe('390.6 KiB · 488.3 KiB/s')
    store.dismiss()
  })
})

describe('market install task store — step checklist', () => {
  it('lists replace for upgrades and install for fresh installs', async () => {
    vi.mocked(fetchBridge).mockResolvedValue(
      task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.2 }) as never,
    )

    const store = useMarketInstallTaskStore()
    void store.track('t', context({ mode: 'upgrade' }), 'panel')
    await tick()
    expect(store.steps.map((step) => step.id)).toEqual(['download', 'verify', 'replace', 'completed'])
    store.dismiss()

    void store.track('t2', context({ mode: 'install', fromVersion: null }), 'panel')
    await tick()
    expect(store.steps.map((step) => step.id)).toEqual(['download', 'verify', 'install', 'completed'])
    store.dismiss()
  })

  it('advances the checklist and marks the active step', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.3 }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'verifying', stage: 'verify', progress: 0.7 }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'installing', stage: 'replace', progress: 0.8 }) as never)

    const store = useMarketInstallTaskStore()
    void store.track('t', context(), 'panel')

    await tick()
    expect(store.steps.map((step) => step.state)).toEqual(['active', 'pending', 'pending', 'pending'])
    await tick()
    expect(store.steps.map((step) => step.state)).toEqual(['done', 'active', 'pending', 'pending'])
    await tick()
    expect(store.steps.map((step) => step.state)).toEqual(['done', 'done', 'active', 'pending'])
    store.dismiss()
  })

  it('inserts a rollback step once the replacement transaction starts one', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'installing', stage: 'replace', progress: 0.8, rollback: { prepared: true, restored: false } }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'installing', stage: 'rollback', progress: 0.9, rollback: { prepared: true, restored: false, running: true } }) as never)

    const store = useMarketInstallTaskStore()
    void store.track('t', context(), 'panel')

    await tick()
    expect(store.steps.map((step) => step.id)).toEqual(['download', 'verify', 'replace', 'rollback', 'completed'])
    await tick()
    expect(store.steps.map((step) => step.state)).toEqual(['done', 'done', 'done', 'active', 'pending'])
    expect(store.rollback?.running).toBe(true)
    store.dismiss()
  })

  it('drops the unused rollback row once an upgrade succeeds', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'installing', stage: 'replace', progress: 0.8, rollback: { prepared: true, restored: false } }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'completed', stage: 'completed', progress: 1, rollback: { prepared: true, restored: false, backup_dir: '/tmp/b' } }) as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick()
    await tick()
    await p

    // Regression guard: the backend keeps ``prepared`` after every successful
    // upgrade, which used to show a ticked "rollback" row.
    expect(store.steps.map((step) => step.id)).toEqual(['download', 'verify', 'replace', 'completed'])
    expect(store.steps.every((step) => step.state === 'done')).toBe(true)
    store.dismiss()
  })

  it('marks a restored rollback done and blames the step it undid', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'installing', stage: 'rollback', progress: 0.9, rollback: { prepared: true, restored: false, running: true } }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'failed', stage: 'rollback', progress: 0.9, error_code: 'upgrade_rollback_completed', rollback: { prepared: true, restored: true, running: false } }) as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick()
    await tick()
    await p

    expect(store.steps.map((step) => step.id)).toEqual(['download', 'verify', 'replace', 'rollback', 'completed'])
    // Regression guard: the rollback row used to read "failed" right under the
    // "rolled back to the previous version" alert.
    expect(store.steps.map((step) => step.state)).toEqual(['done', 'done', 'failed', 'done', 'pending'])
    store.dismiss()
  })

  it('still marks a rollback that did not restore as failed', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'installing', stage: 'rollback', progress: 0.9, rollback: { prepared: true, restored: false, running: true } }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'failed', stage: 'rollback', progress: 0.9, rollback: { prepared: true, restored: false, running: false } }) as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick()
    await tick()
    await p

    // The replacement failed first (that is why rollback ran), and the
    // rollback then failed too: both carry the failure.
    expect(store.steps.map((step) => step.state)).toEqual(['done', 'done', 'failed', 'failed', 'pending'])
    store.dismiss()
  })

  it('lists an override rollback that reports only through rollback_code', async () => {
    async function finish(rollback: Record<string, unknown>) {
      vi.mocked(fetchBridge)
        .mockResolvedValueOnce(task({ task_id: 't', status: 'installing', stage: 'install', progress: 0.8 }) as never)
        // Source switch failed: stage stays `install`, no `prepared` flag.
        .mockResolvedValueOnce(task({ task_id: 't', status: 'failed', stage: 'install', progress: 0.8, rollback }) as never)
      const store = useMarketInstallTaskStore()
      const p = store.track('t', context({ mode: 'override_builtin' }), 'panel')
      await tick()
      await tick()
      await p
      const result = store.steps.map((step) => `${step.id}:${step.state}`)
      store.dismiss()
      return result
    }

    // Regression guard: the rollback row used to be missing, leaving only a
    // failed install step next to the "rolled back" alert.
    await expect(finish({ rollback_code: 'override_rollback_completed', restored: true, running: false }))
      .resolves.toEqual(['download:done', 'verify:done', 'install:failed', 'rollback:done', 'completed:pending'])
    await expect(finish({ rollback_code: 'override_rollback_incomplete', restored: false, running: false }))
      .resolves.toEqual(['download:done', 'verify:done', 'install:failed', 'rollback:failed', 'completed:pending'])
  })

  it('does not walk the checklist backwards when a retry re-enters download', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'verifying', stage: 'verify', progress: 0.7 }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.1 }) as never)

    const store = useMarketInstallTaskStore()
    void store.track('t', context(), 'panel')

    await tick()
    await tick()
    expect(store.steps.map((step) => step.state)).toEqual(['done', 'active', 'pending', 'pending'])
    store.dismiss()
  })

  it('records the stage a cancel response reports before the task stops', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.5 }) as never)
      // The task reached verification between the last poll and the cancel.
      .mockResolvedValueOnce(task({ task_id: 't', status: 'verifying', stage: 'verify', progress: 0.7, cancel_requested: true }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'canceled', stage: 'canceled', progress: 0.7, error_code: 'install_cancelled' }) as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick()
    await expect(store.cancel('panel')).resolves.toBe('ok')
    await tick()
    await expect(p).resolves.toEqual({ ok: false, errorKey: 'market.installCancelled', canceled: true })

    // Regression guard: the cancel snapshot skipped stage bookkeeping, so the
    // cancellation was pinned on download and verification stayed pending.
    expect(store.steps.map((step) => step.state)).toEqual(['done', 'stopped', 'pending', 'pending'])
    expect(store.stageLabelKey).toBe('market.installStage.verify')
    store.dismiss()
  })

  it('does not let an older cancel snapshot walk the stage back', async () => {
    let releaseCancel: (value: unknown) => void = () => {}
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.5 }) as never)
      .mockImplementationOnce(() => new Promise((resolve) => { releaseCancel = resolve as (value: unknown) => void }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'verifying', stage: 'verify', progress: 0.7 }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'canceled', stage: 'canceled', progress: 0.7 }) as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick()
    const cancelling = store.cancel('panel')
    await tick() // a poll sees `verify` first
    // The cancel response was produced earlier, while still downloading.
    releaseCancel(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.5, cancel_requested: true }))
    await expect(cancelling).resolves.toBe('ok')
    expect(store.task?.stage).toBe('verify')
    expect(store.task?.cancel_requested).toBe(true)

    await tick()
    await p
    // Regression guard: the older snapshot used to reset the last running step
    // to download, so the cancellation was pinned on the wrong step.
    expect(store.stageLabelKey).toBe('market.installStage.verify')
    store.dismiss()
  })

  it('pins a cancellation on the step it was running, even after a retry', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'verifying', stage: 'verify', progress: 0.7 }) as never)
      // Mirror fallback: back to download, then canceled there.
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.1 }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'canceled', stage: 'canceled', progress: 0.1 }) as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    for (let i = 0; i < 3; i += 1) await tick()
    await p

    // Regression guard: `verify` (the furthest step) was marked stopped and
    // `download`, where it actually stopped, read as done.
    expect(store.steps.map((step) => `${step.id}:${step.state}`))
      .toEqual(['download:stopped', 'verify:pending', 'replace:pending', 'completed:pending'])
    store.dismiss()
  })

  it('remembers the running step when the backend wipes it on cancel', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'verifying', stage: 'verify', progress: 0.7 }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'canceled', stage: 'canceled', progress: 0.7, error_code: 'install_cancelled' }) as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')

    await tick()
    await tick()
    await expect(p).resolves.toEqual({
      ok: false,
      errorKey: 'market.installCancelled',
      canceled: true,
    })

    // Regression guard: the step it stopped in used to stay `active`, i.e. a
    // spinner under "installation canceled".
    expect(store.steps.map((step) => step.state)).toEqual(['done', 'stopped', 'pending', 'pending'])
    store.dismiss()
  })
})

describe('market install task store — install slot reservation', () => {
  it('only lets one surface claim the slot at a time', () => {
    const store = useMarketInstallTaskStore()

    expect(store.reserve('panel')).toBe(true)
    expect(store.reserve('float')).toBe(false)
    expect(store.reservation).toBe('panel')

    // Releasing the wrong surface must not free someone else's claim.
    store.release('float')
    expect(store.reservation).toBe('panel')

    store.release('panel')
    expect(store.reservation).toBeNull()
    expect(store.reserve('float')).toBe(true)
  })

  it('refuses a claim while a task is already being tracked', async () => {
    vi.mocked(fetchBridge).mockResolvedValue(
      task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.2 }) as never,
    )
    const store = useMarketInstallTaskStore()
    void store.track('t', context(), 'panel')
    await tick()

    expect(store.reserve('float')).toBe(false)
    store.dismiss()
    await tick()
    expect(store.reserve('float')).toBe(true)
  })

  it('does not clear a reservation held by the other surface', async () => {
    vi.mocked(fetchBridge).mockResolvedValue(
      task({ task_id: 't', status: 'completed', stage: 'completed', progress: 1 }) as never,
    )
    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'float')
    await tick()
    await p

    // The Market panel claims the slot for its own preflight while the finished
    // float task is still displayed.
    expect(store.reserve('panel')).toBe(true)
    store.dismiss('float')

    // Regression guard: this used to wipe the panel's claim, letting a third
    // request start a concurrent backend install.
    expect(store.reservation).toBe('panel')
    expect(store.reserve('float')).toBe(false)
  })

  it('clears the claim when the task is dismissed', async () => {
    vi.mocked(fetchBridge).mockResolvedValue(
      task({ task_id: 't', status: 'completed', stage: 'completed', progress: 1 }) as never,
    )
    const store = useMarketInstallTaskStore()
    expect(store.reserve('panel')).toBe(true)
    const p = store.track('t', context(), 'panel')
    await tick()
    await p

    store.dismiss('panel')
    expect(store.reservation).toBeNull()
  })

  it('does not write state when the task is dismissed mid-request', async () => {
    let releaseFetch: (value: unknown) => void = () => {}
    vi.mocked(fetchBridge).mockImplementation(
      () => new Promise((resolve) => { releaseFetch = resolve as (value: unknown) => void }) as never,
    )

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick() // the loop is now parked inside `await fetchBridge(...)`

    store.dismiss()
    releaseFetch(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.5 }))
    await tick()

    await expect(p).resolves.toEqual({ ok: false, aborted: true })
    // Regression guard: the stale poll used to repopulate the store, which made
    // every later install refuse to start.
    expect(store.task).toBeNull()
    expect(store.running).toBe(false)
  })
})

describe('market install task store — ownership', () => {
  it('refuses to let the other surface dismiss a live task', async () => {
    vi.mocked(fetchBridge).mockResolvedValue(
      task({ task_id: 't', status: 'completed', stage: 'completed', progress: 1 }) as never,
    )

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick()
    await p

    store.dismiss('float')
    expect(store.task).not.toBeNull()

    store.dismiss('panel')
    expect(store.task).toBeNull()
  })

  it('dismisses without an owner for a forced clear', async () => {
    vi.mocked(fetchBridge).mockResolvedValue(
      task({ task_id: 't', status: 'completed', stage: 'completed', progress: 1 }) as never,
    )
    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'float')
    await tick()
    await p

    store.dismiss()
    expect(store.task).toBeNull()
    expect(store.owner).toBeNull()
  })
})

describe('market install task store — cancel', () => {
  it('posts the cancel request and adopts the returned task', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.2 }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.2, cancel_requested: true }) as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick()

    await expect(store.cancel()).resolves.toBe('ok')
    expect(store.task?.cancel_requested).toBe(true)

    store.dismiss()
    await tick()
    await p
  })

  it('keeps a terminal state a poll saw before the cancel response arrived', async () => {
    let releaseCancel: (value: unknown) => void = () => {}
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.9 }) as never)
      .mockImplementationOnce(() => new Promise((resolve) => { releaseCancel = resolve as (value: unknown) => void }) as never)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'completed', stage: 'completed', progress: 1 }) as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick()
    const cancelling = store.cancel('panel')
    await tick()
    await expect(p).resolves.toEqual({ ok: true })

    releaseCancel(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.9, cancel_requested: true }))
    await expect(cancelling).resolves.toBe('ok')
    // Regression guard: the pre-cancel snapshot used to overwrite the finished
    // task after polling had stopped, leaving it "running" and the slot held.
    expect(store.task?.status).toBe('completed')
    expect(store.running).toBe(false)
    expect(store.done).toBe(true)
    store.dismiss()
  })

  it('does not restore a dismissed task from a stale cancel response', async () => {
    let releaseCancel: (value: unknown) => void = () => {}
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.2 }) as never)
      .mockImplementationOnce(() => new Promise((resolve) => { releaseCancel = resolve as (value: unknown) => void }) as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick()

    const cancelling = store.cancel('panel')
    store.dismiss('panel')
    releaseCancel(task({ task_id: 't', status: 'canceled', stage: 'canceled', progress: 0.2 }))
    await tick()

    await expect(cancelling).resolves.toBe('unavailable')
    // Regression guard: the stale body used to be written back, resurrecting
    // the task and hiding whatever replaced it.
    expect(store.task).toBeNull()
    await p
  })

  it('keeps the cancel flag of a newer task in flight when a stale cancel settles', async () => {
    let releaseStale: (value: unknown) => void = () => {}
    let releaseFresh: (value: unknown) => void = () => {}
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't1', status: 'downloading', stage: 'download', progress: 0.2 }) as never)
      .mockImplementationOnce(() => new Promise((resolve) => { releaseStale = resolve as (value: unknown) => void }) as never)

    const store = useMarketInstallTaskStore()
    const first = store.track('t1', context(), 'panel')
    await tick()
    const staleCancel = store.cancel('panel')
    store.dismiss('panel')
    await tick()
    await first

    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't2', status: 'downloading', stage: 'download', progress: 0.2 }) as never)
      .mockImplementationOnce(() => new Promise((resolve) => { releaseFresh = resolve as (value: unknown) => void }) as never)
    const second = store.track('t2', context(), 'panel')
    await tick()
    const freshCancel = store.cancel('panel')
    expect(store.cancelling).toBe(true)

    releaseStale(task({ task_id: 't1', status: 'canceled', stage: 'canceled', progress: 0.2 }))
    await expect(staleCancel).resolves.toBe('unavailable')
    // Regression guard: the stale request's ``finally`` used to clear the flag
    // the newer cancel still owns, re-enabling the button mid-request.
    expect(store.cancelling).toBe(true)
    await expect(store.cancel('panel')).resolves.toBe('unavailable')

    releaseFresh(task({ task_id: 't2', status: 'downloading', stage: 'download', progress: 0.2, cancel_requested: true }))
    await expect(freshCancel).resolves.toBe('ok')
    expect(store.cancelling).toBe(false)

    store.dismiss()
    await tick()
    await second
  })

  it('refuses to cancel a task owned by the other surface', async () => {
    vi.mocked(fetchBridge).mockResolvedValue(
      task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.2 }) as never,
    )
    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'float')
    await tick()

    await expect(store.cancel('panel')).resolves.toBe('unavailable')
    await expect(store.cancel('float')).resolves.toBe('ok')

    store.dismiss()
    await tick()
    await p
  })

  it('reports a cancel without a bridge token as unpaired', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', progress: 0.2 }) as never)
      .mockResolvedValueOnce(null as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick()

    // Mapped to "pairing required" by the callers, as before the refactor.
    await expect(store.cancel()).resolves.toBe('unpaired')

    store.dismiss()
    await tick()
    await p
  })

  it('keeps an offline cancellation retryable while the same task is polling', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download' }) as never)
      .mockRejectedValueOnce(new TypeError('offline'))
      .mockResolvedValueOnce(task({ task_id: 't', status: 'downloading', stage: 'download', cancel_requested: true }) as never)
    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'handoff')
    await tick()
    await expect(store.cancel('handoff')).resolves.toBe('failed')
    expect(store.cancelling).toBe(false)
    expect(store.running).toBe(true)
    await expect(store.cancel('handoff')).resolves.toBe('ok')
    store.dismiss()
    await tick()
    await p
  })

  it('reports an unavailable cancel as such', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(task({ task_id: 't', status: 'installing', stage: 'replace', progress: 0.8 }) as never)
      .mockResolvedValueOnce({ status: 409, json: async () => ({ detail: '安装已进入写入阶段，无法安全取消' }) } as never)

    const store = useMarketInstallTaskStore()
    const p = store.track('t', context(), 'panel')
    await tick()

    await expect(store.cancel()).resolves.toBe('unavailable')

    store.dismiss()
    await tick()
    await p
  })
})

describe('market install task store — kept across a reload of the window', () => {
  it('keeps the Market page’s running task until it ends, so the page can pick it up again', async () => {
    vi.mocked(fetchBridge).mockResolvedValueOnce(task({ task_id: 't', status: 'running', stage: 'download', progress: 0.4 }) as never)
    const store = useMarketInstallTaskStore()
    const pending = store.track('t', context({ mode: 'install' }), 'panel')
    await tick()
    expect(storedMarketTask()).toEqual({ taskId: 't', context: context({ mode: 'install' }) })

    vi.mocked(fetchBridge).mockResolvedValueOnce(task({ task_id: 't', status: 'completed', stage: 'completed' }) as never)
    await tick()
    await expect(pending).resolves.toEqual({ ok: true })
    expect(storedMarketTask()).toBeNull()
  })

  it('forgets a task that failed, was given up on or was dismissed', async () => {
    vi.mocked(fetchBridge).mockResolvedValueOnce(task({ task_id: 't', status: 'failed', stage: 'download', error_code: 'x' }) as never)
    const store = useMarketInstallTaskStore()
    const failed = store.track('t', context(), 'panel')
    await tick()
    await failed
    expect(storedMarketTask()).toBeNull()

    store.dismiss()
    vi.mocked(fetchBridge).mockResolvedValue({ ok: false, status: 404, json: async () => ({}) } as never)
    const lost = store.track('u', context(), 'panel')
    await tick()
    expect(storedMarketTask()?.taskId).toBe('u')
    for (let i = 0; i < 16; i++) await tick()
    await expect(lost).resolves.toMatchObject({ errorKey: 'market.installTaskLost' })
    expect(storedMarketTask()).toBeNull()

    vi.mocked(fetchBridge).mockResolvedValue(task({ task_id: 'v', status: 'running', stage: 'download' }) as never)
    void store.track('v', context(), 'panel')
    await tick()
    expect(storedMarketTask()?.taskId).toBe('v')
    store.dismiss()
    expect(storedMarketTask()).toBeNull()
  })

  it('keeps nothing for the update list’s tasks, which wait for a confirmation a resumed poll cannot give', async () => {
    vi.mocked(fetchBridge).mockResolvedValue(task({ task_id: 't', status: 'running', stage: 'download' }) as never)
    const store = useMarketInstallTaskStore()
    void store.track('t', context(), 'float')
    await tick()
    expect(storedMarketTask()).toBeNull()
  })

  it('reads back nothing from a broken or foreign record', () => {
    sessionStorage.setItem('neko_market_install_task', '{not json')
    expect(storedMarketTask()).toBeNull()
    sessionStorage.setItem('neko_market_install_task', JSON.stringify({ taskId: 't', context: { pluginId: 'p', name: 'P', mode: 'wipe' } }))
    expect(storedMarketTask()).toBeNull()
    sessionStorage.setItem('neko_market_install_task', JSON.stringify({ taskId: '', context: context() }))
    expect(storedMarketTask()).toBeNull()
  })

  it('asks the server about a task kept over an hour ago, and lets it go quietly only when it is gone', async () => {
    const minute = 60 * 1000
    const kept = (savedAt: unknown) => JSON.stringify({ taskId: 't', context: context(), savedAt })
    sessionStorage.setItem('neko_market_install_task', kept(Date.now() - 59 * minute))
    expect(storedMarketTask()).toEqual({ taskId: 't', context: context() })
    // Kept longer ago (or at an unknown time): it may have ended only lately and still be there.
    for (const savedAt of [Date.now() - 61 * minute, undefined, 'soon']) {
      sessionStorage.setItem('neko_market_install_task', kept(savedAt))
      expect(storedMarketTask()).toEqual({ taskId: 't', context: context(), old: true })
    }

    vi.mocked(fetchBridge).mockResolvedValueOnce(task({ task_id: 't', status: 'completed', stage: 'completed' }) as never)
    await expect(storedTaskStillKnown('t')).resolves.toBe(true)
    expect(fetchBridge).toHaveBeenLastCalledWith(
      '/market/tasks/t', { signal: expect.any(AbortSignal) }, { throwOnTransportError: true },
    )
    expect(storedMarketTask()?.taskId).toBe('t')
    vi.mocked(fetchBridge).mockRejectedValueOnce(new TypeError('offline'))
    await expect(storedTaskStillKnown('t')).resolves.toBe(true)
    expect(storedMarketTask()?.taskId).toBe('t')
    vi.mocked(fetchBridge).mockResolvedValueOnce({ ok: false, status: 404, json: async () => ({}) } as never)
    await expect(storedTaskStillKnown('t')).resolves.toBe(false)
    expect(sessionStorage.getItem('neko_market_install_task')).toBeNull()
  })
})
