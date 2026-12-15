/**
 * One in-flight Market install/upgrade task, shared by every UI surface.
 *
 * The Market panel dialog and the update float window drive the same backend
 * endpoints (``POST /market/install`` + ``GET /market/tasks/{id}``). Keeping the
 * polling here means the two entry points mutually exclude each other instead
 * of racing, and the progress UI is fed by one derivation rather than two.
 *
 * Everything the UI needs beyond the raw task is derived here, because the REST
 * API deliberately does not carry it:
 *
 *   * the plugin name / action / version transition — only the caller knows
 *     them, so they arrive as ``MarketInstallContext``;
 *   * download speed and ETA — sampled from ``downloaded_bytes`` every poll;
 *   * the step checklist — the backend keeps ``stage`` at the step where it
 *     failed, but overwrites it with ``"canceled"`` on cancel, so the last
 *     running step is remembered locally.
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { fetchBridge } from '@/api/marketBridge'
import { resolvePluginInstallErrorKey } from '@/utils/pluginInstallError'
import { messageKeyReady } from '@/i18n'
import { collectPluginInstallWarnings } from '@/utils/pluginInstallResult'
import { forgetStoredTask, isStoredTaskOld, STORED_TASK_KEY } from '@/utils/marketInstallRecovery'
import { fetchInstalledProjection, normalizeEffectiveSource } from '@/utils/marketPluginInstallState'
import { usePausedMarketTasks } from './pausedMarketTasks'

const LOG_PREFIX = '[market-install]'
const POLL_INTERVAL_MS = 800
/** Count consecutive unusable replies, even when failure modes alternate. */
const TASK_POLL_TOLERANCE = 15
/** Past this only the copy changes — the task is still running server-side. */
const OVERTIME_MS = 3 * 60 * 1000
/** Sliding window for the speed estimate. */
const SPEED_WINDOW_MS = 4000

const log = {
  info: (...args: unknown[]) => console.info(LOG_PREFIX, ...args),
  warn: (...args: unknown[]) => console.warn(LOG_PREFIX, ...args),
}

export type MarketInstallMode = 'install' | 'upgrade' | 'reinstall' | 'override_builtin'

/** Which surface started the task. Only that surface may dismiss it. */
export type MarketInstallOwner = 'panel' | 'float' | 'handoff'

export interface MarketInstallContext {
  pluginId: string
  /** Upgrade previews use the local plugin id, so retain the catalog identity as well. */
  marketId?: string
  name: string
  mode: MarketInstallMode
  channel?: 'stable' | 'beta' | null
  /** Version currently on disk — absent for a fresh install. */
  fromVersion?: string | null
  /** Version being installed. */
  toVersion?: string | null
}

export interface MarketUpgradePreview {
  current_version: string
  target_version: string
  permission_changes: Array<{ id: string; change: 'added' | 'removed' | 'changed' }> | null
  undeclared_permission_change?: 'while_in_use_only' | 'anytime_available' | null
  lock_changed: boolean
  python_version: string
  excluding_python_requirement: string | null
  lock_python_check_incomplete?: boolean
}

export interface MarketInstallTask {
  task_id: string
  status: string
  stage: string
  progress?: number
  message?: string
  downloaded_bytes?: number
  total_bytes?: number | null
  /** The download route currently streaming the package, e.g. ``github-direct``. */
  active_sources?: string[]
  error?: string | null
  error_code?: string | null
  error_details?: Record<string, unknown> | null
  retryable?: boolean | null
  cancel_requested?: boolean
  upgrade_preview?: MarketUpgradePreview | null
  install_source_warning?: string | null
  result?: {
    rollback_status?: string | null
    plugin_id?: string | null
    install?: { plugin_id?: string | null } | null
    unpack?: { plugin_id?: string | null } | null
  } | null
  rollback?: {
    prepared?: boolean
    restored?: boolean
    running?: boolean
    cause_code?: string
    rollback_code?: string
  } | null
}

export type InstallStepId = 'download' | 'verify' | 'install' | 'replace' | 'rollback' | 'completed'
/** ``stopped``: where a canceled task halted — terminal, so it must not spin. */
export type InstallStepState = 'done' | 'active' | 'failed' | 'stopped' | 'pending'

export interface InstallStep {
  id: InstallStepId
  labelKey: string
  state: InstallStepState
}

export interface TrackOutcome {
  ok: boolean
  errorKey?: string
  errorCode?: string | null
  canceled?: boolean
  /** Tracking was dropped (``dismiss`` / a newer task). Not a failure. */
  aborted?: boolean
  /** Polling stopped locally. The host has not reported a terminal result. */
  trackingLost?: boolean
  /** Kept for manual status checks without blocking later submissions. */
  paused?: boolean
  preserveRecovery?: boolean
  /** The historical task finished, but its result is no longer installed. */
  superseded?: boolean
  /** Another surface already owns a task; the poll never started. */
  refused?: boolean
}

const TERMINAL_STATUSES = new Set(['completed', 'failed', 'canceled'])
const TASK_STATUSES = new Set([
  ...TERMINAL_STATUSES, 'pending', 'running', 'downloading', 'verifying', 'installing', 'awaiting_confirmation',
])

/** Canonical pipeline order — lets install and replace modes be compared. */
const CANONICAL_ORDER: InstallStepId[] = [
  'download',
  'verify',
  'install',
  'replace',
  'rollback',
  'completed',
]

const STEPS_BY_MODE: Record<MarketInstallMode, InstallStepId[]> = {
  install: ['download', 'verify', 'install'],
  override_builtin: ['download', 'verify', 'install'],
  upgrade: ['download', 'verify', 'replace'],
  reinstall: ['download', 'verify', 'replace'],
}

const STEP_LABEL_KEYS: Record<InstallStepId, string> = {
  download: 'market.installStep.download',
  verify: 'market.installStep.verify',
  install: 'market.installStep.install',
  replace: 'market.installStep.replace',
  rollback: 'market.installStep.rollback',
  completed: 'market.installStep.completed',
}

/** The backend ``stage`` only ever takes these values. */
function stageToStep(stage: string | null | undefined): InstallStepId | null {
  switch (stage) {
    case 'download': return 'download'
    case 'verify': return 'verify'
    case 'install': return 'install'
    case 'replace': return 'replace'
    case 'rollback': return 'rollback'
    case 'completed': return 'completed'
    default: return null
  }
}

function orderOf(step: InstallStepId): number {
  return CANONICAL_ORDER.indexOf(step)
}

function formatByteCount(value: number): string {
  if (value >= 1024 * 1024 * 1024) return `${(value / (1024 * 1024 * 1024)).toFixed(1)} GiB`
  if (value >= 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} MiB`
  if (value >= 1024) return `${(value / 1024).toFixed(1)} KiB`
  return `${value} B`
}

interface ByteSample {
  at: number
  bytes: number
}

/**
 * The Market page's task outlives a reload of the window: its id and what it is for are kept in
 * sessionStorage while it runs, so the page can pick the progress up again (the task itself keeps
 * running on the server). Upgrade previews are recovered explicitly from the updates drawer.
 */
export interface StoredMarketTask {
  taskId: string
  context: MarketInstallContext
  /** Kept over an hour ago (or at an unknown time): the server may have let it go by now. */
  old?: true
}

function rememberTask(taskId: string, context: MarketInstallContext): void {
  try {
    sessionStorage.setItem(STORED_TASK_KEY, JSON.stringify({ taskId, context, savedAt: Date.now() }))
  } catch {
    // Without sessionStorage the task is simply not resumed after a reload.
  }
}

/** The Market page's task that was running when the window was last reloaded, if any. */
export function storedMarketTask(): StoredMarketTask | null {
  try {
    const raw = sessionStorage.getItem(STORED_TASK_KEY)
    if (!raw) return null
    const value = JSON.parse(raw) as (Partial<StoredMarketTask> & { savedAt?: unknown }) | null
    const context = value?.context
    if (!value || typeof value.taskId !== 'string' || !value.taskId || !context
      || typeof context.pluginId !== 'string' || typeof context.name !== 'string'
      || !['install', 'upgrade', 'reinstall', 'override_builtin'].includes(String(context.mode))) return null
    if (isStoredTaskOld(value.savedAt)) {
      return { taskId: value.taskId, context, old: true }
    }
    return { taskId: value.taskId, context }
  } catch {
    return null
  }
}

function fetchTaskStatus(taskId: string) {
  return fetchBridge(`/market/tasks/${taskId}`, { signal: AbortSignal.timeout(8000) }, { throwOnTransportError: true })
}

// A host receipt describes the past. Read the current projection after receiving
// it, without reusing a request that could predate an uninstall or downgrade.
async function stillInstalled(ctx: MarketInstallContext, owner: MarketInstallOwner): Promise<boolean | null> {
  const rows = await fetchInstalledProjection(() => fetchBridge('/market/installed', {
    signal: AbortSignal.timeout(8000),
  }))
  if (!rows) return null
  const marketId = owner === 'float' ? ctx.marketId : ctx.pluginId.replace(/^market-/, '')
  return rows.some(row => {
    const source = row.latest_install_source
    return normalizeEffectiveSource(row) === 'market'
      && (owner !== 'float' || row.plugin_id === ctx.pluginId)
      && (!marketId || String(source?.plugin_market_id) === marketId)
      && !!ctx.toVersion && (row.effective_version || source?.version) === ctx.toVersion
      && (!ctx.channel || (source?.channel || 'stable') === ctx.channel)
  })
}

/**
 * Whether the server still has a kept task (asked before an old one is picked up). Gone, the record
 * goes without a word; anything else (still there, the bridge not answering) is left to the poll.
 */
export async function storedTaskStillKnown(taskId: string): Promise<boolean> {
  try {
    const res = await fetchTaskStatus(taskId)
    if (res?.status === 404) {
      forgetStoredTask(taskId)
      return false
    }
  } catch {
    // Not answering now: the poll keeps asking.
  }
  return true
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

export const useMarketInstallTaskStore = defineStore('marketInstallTask', () => {
  const paused = usePausedMarketTasks()
  const task = ref<MarketInstallTask | null>(null)
  const context = ref<MarketInstallContext | null>(null)
  const taskId = ref<string | null>(null)
  const owner = ref<MarketInstallOwner | null>(null)
  /**
   * Slot claimed by a surface *before* it does its async pre-flight work and
   * POSTs ``/market/install``. A plain ``running`` read is not enough: every
   * entry point awaits (version lookup / resolveInstallPayload) before the
   * POST, so two surfaces can both pass the read and create two backend
   * workers — the second of which nobody polls or can cancel.
   */
  const reservation = ref<MarketInstallOwner | null>(null)
  const cancelling = ref(false)
  const upgradeConfirmation = ref<'idle' | 'sending' | 'accepted'>('idle')
  const overtime = ref(false)
  const detailsExpanded = ref(false)
  /** Bytes/s over the last few samples; null while unknown or not downloading. */
  const speed = ref<number | null>(null)
  /** Seconds remaining; only when the server sent a content length. */
  const eta = ref<number | null>(null)
  /**
   * Front-end-minted failure reason, used when the backend never reported one
   * (bridge rejected the token, or the task vanished). ``resolvePluginInstall
   * ErrorKey`` expects a backend *code*, so these cannot go through it.
   */
  const syntheticErrorKey = ref<string | null>(null)

  // Sticky per-task state. Plain locals on purpose: they must not re-render.
  let samples: ByteSample[] = []
  let peakProgress = 0
  /**
   * Highest step reached. Sticky so a mirror-fallback retry, which re-downloads
   * from the beginning, cannot walk the checklist backwards.
   */
  let furthestStep: InstallStepId | null = null
  /** Last step seen while running — cancel overwrites ``stage``. */
  let lastRunningStep: InstallStepId | null = null
  let failedStep: InstallStepId | null = null
  let overtimeTimer: ReturnType<typeof setTimeout> | null = null
  /** Bumped per tracking run so an abandoned poll loop cannot touch fresh state. */
  let generation = 0

  const running = computed(() => {
    const status = task.value?.status
    return !!status && !TERMINAL_STATUSES.has(status)
  })

  const done = computed(() => !!task.value && TERMINAL_STATUSES.has(task.value.status))

  const upgradePreview = computed(() => (
    owner.value === 'float'
    && task.value?.status === 'awaiting_confirmation'
    && upgradeConfirmation.value !== 'accepted'
      ? task.value.upgrade_preview ?? null
      : null
  ))

  /** Monotonic: a retry must not drag the bar backwards. */
  const percent = computed(() => (
    Math.round(Math.max(peakProgress, task.value?.progress ?? 0) * 100)
  ))

  /** A completed task can still carry best-effort bookkeeping failures. */
  const warnings = computed(() => (
    task.value?.status === 'completed' ? collectPluginInstallWarnings(task.value) : []
  ))

  const barStatus = computed<'success' | 'warning' | 'exception' | undefined>(() => {
    const status = task.value?.status
    if (status === 'failed') return 'exception'
    if (status === 'completed') return warnings.value.length > 0 ? 'warning' : 'success'
    return undefined
  })

  const stageLabelKey = computed(() => {
    // Progressive copy ("Downloading") for the running state; the checklist
    // below uses the noun form ("Download") because a finished row must not
    // read as still-in-progress.
    const step = stageToStep(task.value?.stage) ?? lastRunningStep
    return step ? `market.installStage.${step}` : 'market.installStage.pending'
  })

  const errorKey = computed(() => {
    if (syntheticErrorKey.value) return syntheticErrorKey.value
    return task.value?.status === 'failed'
      ? resolvePluginInstallErrorKey(task.value.error_code)
      : null
  })

  const rollback = computed(() => task.value?.rollback ?? null)

  /** ``8.5 MB / 25.0 MB · 3.2 MB/s · 5s`` — the trailing parts appear as soon
   *  as they become knowable. */
  const transferText = computed(() => {
    const current = task.value
    if (!current || current.stage !== 'download') return ''
    const downloaded = current.downloaded_bytes ?? 0
    const parts = [
      current.total_bytes
        ? `${formatByteCount(downloaded)} / ${formatByteCount(current.total_bytes)}`
        : formatByteCount(downloaded),
    ]
    if (speed.value) parts.push(`${formatByteCount(speed.value)}/s`)
    if (eta.value !== null && eta.value > 0) parts.push(`${eta.value}s`)
    return parts.join(' · ')
  })

  const steps = computed<InstallStep[]>(() => {
    const current = task.value
    const ctx = context.value
    if (!current || !ctx) return []

    // Union of the mode's canonical pipeline and whatever the backend actually
    // reported, sorted back into pipeline order. Takes care of the optional
    // rollback step without a special case, and keeps the checklist honest if a
    // stage outside the mode's usual order ever shows up.
    const ids = new Set<InstallStepId>(STEPS_BY_MODE[ctx.mode] ?? STEPS_BY_MODE.install)
    const observed = stageToStep(current.stage)
    if (observed && observed !== 'completed') ids.add(observed)
    if (furthestStep && furthestStep !== 'completed') ids.add(furthestStep)
    // The backend marks the replacement transaction as rollback-capable before
    // it flips ``stage``, so a prepared rollback belongs in the list already.
    // A successful upgrade keeps ``prepared`` (the backup exists) although the
    // rollback never ran; listing it then would read as "rolled back".
    // An override source switch reports its rollback through ``restored`` /
    // ``rollback_code`` only — no ``prepared``, and ``stage`` stays ``install``.
    const rollbackInfo = current.rollback
    const rollbackRan = !!rollbackInfo && (
      rollbackInfo.restored === true
      || rollbackInfo.running === true
      || !!rollbackInfo.rollback_code
      || failedStep === 'rollback'
    )
    if ((rollbackInfo?.prepared && current.status !== 'completed') || rollbackRan) ids.add('rollback')

    const ordered = [...ids].sort((a, b) => orderOf(a) - orderOf(b))
    ordered.push('completed')

    // The active step is the furthest one the pipeline actually contains —
    // comparing by order rather than index keeps this correct when the list
    // grows a step mid-flight.
    const furthest = furthestStep ? orderOf(furthestStep) : -1
    let failed = failedStep ? orderOf(failedStep) : -1
    // A task whose rollback ran still ends as ``failed``; the rollback row gets
    // its own outcome, so it neither contradicts the "rolled back" alert nor
    // reads as still pending under the "rollback incomplete" one.
    const rolledBack = current.status === 'failed' && rollbackInfo?.restored === true
    const rollbackFailed = current.status === 'failed' && rollbackRan && !rolledBack
      && rollbackInfo?.running !== true
    // An upgrade that dies while rolling back reports ``stage: rollback``; the
    // rollback only ran because the step before it failed, so that step carries
    // the failure — whether or not the rollback then restored everything.
    if (failedStep === 'rollback') {
      const undone = ordered[ordered.indexOf('rollback') - 1]
      if (undone) failed = orderOf(undone)
    }
    let active = -1
    for (const id of ordered) {
      const order = orderOf(id)
      if (order <= furthest && order > active) active = order
    }

    return ordered.map((id) => {
      const order = orderOf(id)
      let state: InstallStepState
      if (rolledBack && id === 'rollback') {
        state = 'done'
      } else if (rollbackFailed && id === 'rollback') {
        state = 'failed'
      } else if (current.status === 'failed' && failed >= 0) {
        state = order === failed ? 'failed' : order < failed ? 'done' : 'pending'
      } else if (current.status === 'completed') {
        state = 'done'
      } else if (current.status === 'canceled') {
        // Where it actually stopped: after a mirror retry re-enters download,
        // the furthest step is no longer the one it was running.
        const stoppedAt = lastRunningStep ? orderOf(lastRunningStep) : active
        state = order < stoppedAt ? 'done' : order === stoppedAt ? 'stopped' : 'pending'
      } else if (order < active) {
        state = 'done'
      } else if (order === active) {
        state = 'active'
      } else {
        state = 'pending'
      }
      return { id, labelKey: STEP_LABEL_KEYS[id], state }
    })
  })

  // ─── internals ───────────────────────────────────────────────────────────

  function clearOvertimeTimer(): void {
    if (overtimeTimer !== null) {
      clearTimeout(overtimeTimer)
      overtimeTimer = null
    }
  }

  function startOvertimeTimer(myGeneration: number): void {
    clearOvertimeTimer()
    overtimeTimer = setTimeout(() => {
      overtimeTimer = null
      if (myGeneration === generation) overtime.value = true
    }, OVERTIME_MS)
  }

  function beginTracking(
    id: string,
    ctx: MarketInstallContext,
    requester: MarketInstallOwner,
  ): number {
    generation += 1
    taskId.value = id
    owner.value = requester
    task.value = { task_id: id, status: 'pending', stage: 'pending', progress: 0 }
    samples = []
    peakProgress = 0
    furthestStep = null
    lastRunningStep = null
    failedStep = null
    speed.value = null
    eta.value = null
    overtime.value = false
    cancelling.value = false
    upgradeConfirmation.value = 'idle'
    syntheticErrorKey.value = null
    const myGeneration = generation
    startOvertimeTimer(myGeneration)
    context.value = ctx
    if (requester === 'panel') rememberTask(id, ctx)
    log.info('tracking', { taskId: id, pluginId: ctx.pluginId, mode: ctx.mode })
    return myGeneration
  }

  /**
   * Show a terminal diagnostic for a missing task or missing authorization.
   * A transient outage clears the active slot without synthesizing a failure.
   */
  function failTracking(errorKey: string): void {
    const current = task.value
    failedStep = stageToStep(current?.stage) ?? lastRunningStep
    syntheticErrorKey.value = errorKey
    task.value = {
      ...(current ?? { task_id: taskId.value ?? '' }),
      status: 'failed',
      // Keep the stage it died on: the checklist still shows how far it got.
      stage: current?.stage ?? 'failed',
    }
    clearOvertimeTimer()
    forgetStoredTask(taskId.value)
    log.warn('tracking abandoned', {
      taskId: taskId.value,
      errorKey,
      stage: task.value.stage,
    })
  }

  function observe(now: number, current: MarketInstallTask): void {
    if ((current.progress ?? 0) > peakProgress) peakProgress = current.progress ?? 0

    const step = stageToStep(current.stage)
    if (step && orderOf(step) > (furthestStep ? orderOf(furthestStep) : -1)) {
      furthestStep = step
    }

    if (current.stage !== 'download') {
      // The byte counter stops being meaningful outside the download phase.
      samples = []
      speed.value = null
      eta.value = null
      return
    }

    const bytes = current.downloaded_bytes ?? 0
    const previous = samples[samples.length - 1]
    if (previous && bytes < previous.bytes) {
      // The backend zeroes the counter when it retries through GitHub direct.
      samples = []
      speed.value = null
      eta.value = null
    }

    samples.push({ at: now, bytes })
    while (samples.length > 1) {
      const oldest = samples[0]
      if (!oldest || now - oldest.at <= SPEED_WINDOW_MS) break
      samples.shift()
    }

    const first = samples[0]
    if (samples.length < 2 || !first) return
    const elapsedSeconds = (now - first.at) / 1000
    if (elapsedSeconds <= 0) return

    const bytesPerSecond = (bytes - first.bytes) / elapsedSeconds
    speed.value = bytesPerSecond > 0 ? bytesPerSecond : null
    eta.value = speed.value && current.total_bytes
      ? Math.max(0, Math.round((current.total_bytes - bytes) / speed.value))
      : null
  }

  // ─── public API ──────────────────────────────────────────────────────────

  /** Atomically claim the install slot. Returns false when another surface
   *  already holds it or a task is being tracked. */
  function reserve(requester: MarketInstallOwner): boolean {
    if (reservation.value || running.value) {
      log.info('reserve refused', { heldBy: reservation.value, running: running.value, requester })
      return false
    }
    reservation.value = requester
    return true
  }

  function release(requester: MarketInstallOwner): void {
    if (reservation.value === requester) reservation.value = null
  }

  /** Poll ``id`` to a terminal state. Resolves with the outcome; the reactive
   *  state stays populated afterwards so the caller can report success/failure
   *  until it calls :func:`dismiss`. */
  async function track(
    id: string,
    ctx: MarketInstallContext,
    requester: MarketInstallOwner,
    recovering = false,
  ): Promise<TrackOutcome> {
    if (running.value) {
      log.warn('refused: a task is already being tracked', {
        tracked: taskId.value,
        incoming: id,
      })
      return { ok: false, errorKey: 'market.installAlreadyRunning', refused: true }
    }

    const myGeneration = beginTracking(id, ctx, requester)
    const verifyResult = recovering || paused.tasks.some(item => item.taskId === id)
    function pauseTracking(): TrackOutcome {
      const persisted = paused.remember({ taskId: id, context: ctx, owner: requester })
      clearTracking(!persisted)
      return {
        ok: false, errorKey: 'market.trackingPaused', trackingLost: true, paused: true,
        preserveRecovery: !persisted,
      }
    }
    let failures = 0
    let failureKey = ''

    for (;;) {
      await sleep(POLL_INTERVAL_MS)
      if (myGeneration !== generation) {
        return { ok: false, aborted: true }
      }

      let current: MarketInstallTask | null = null
      let reason = 'market.trackingPaused'
      try {
        const res = await fetchTaskStatus(id)
        if (!res || res.status === 401 || res.status === 403) reason = 'market.pairRequired'
        else if (res.status === 404) reason = 'market.installTaskLost'
        else if (res.ok) current = await res.json()
      } catch {
        // Timeouts, transport errors and incomplete JSON all leave the outcome unknown.
      }
      // An old response must never replace or pause a newer task.
      if (myGeneration !== generation) return { ok: false, aborted: true }
      if (!current || !TASK_STATUSES.has(current.status) || (current.task_id != null && current.task_id !== id)) {
        if (!failures) failureKey = reason
        else if (failureKey !== reason) failureKey = 'market.trackingPaused'
        if (++failures < TASK_POLL_TOLERANCE) continue
        if (failureKey === 'market.trackingPaused') return pauseTracking()
        if (failureKey === 'market.installTaskLost') paused.forget(id)
        failTracking(failureKey)
        return { ok: false, errorKey: failureKey, trackingLost: true }
      }
      failures = 0

      if (verifyResult && current.status === 'completed') {
        const matches = await stillInstalled(ctx, requester)
        if (myGeneration !== generation) return { ok: false, aborted: true }
        if (matches === null) return pauseTracking()
        if (!matches) {
          paused.forget(id)
          clearTracking()
          return { ok: false, superseded: true, errorKey: 'market.previousInstallChanged' }
        }
      }

      const wasAwaitingConfirmation = task.value?.status === 'awaiting_confirmation'
      task.value = current
      if (current.status === 'awaiting_confirmation') {
        clearOvertimeTimer()
        overtime.value = false
      } else if (wasAwaitingConfirmation && !TERMINAL_STATUSES.has(current.status)) {
        startOvertimeTimer(myGeneration)
      }
      observe(performance.now(), current)

      if (TERMINAL_STATUSES.has(current.status)) {
        forgetStoredTask(id)
        paused.forget(id)
      }
      if (current.status === 'completed') {
        log.info('task completed', { taskId: id, pluginId: ctx.pluginId })
        return { ok: true }
      }
      if (current.status === 'failed') {
        failedStep = stageToStep(current.stage) ?? lastRunningStep
        log.warn('task failed', {
          taskId: id,
          pluginId: ctx.pluginId,
          stage: current.stage,
          errorCode: current.error_code,
          detail: current.error,
        })
        // Shown once by its callers (ElMessage): its words must be there.
        const errorKey = await messageKeyReady(resolvePluginInstallErrorKey(current.error_code))
        // The dialog may have been closed or a new task started meanwhile.
        if (myGeneration !== generation) return { ok: false, aborted: true }
        return { ok: false, errorKey, errorCode: current.error_code }
      }
      if (current.status === 'canceled') {
        log.info('task canceled', { taskId: id, pluginId: ctx.pluginId })
        return { ok: false, errorKey: 'market.installCancelled', canceled: true }
      }

      const step = stageToStep(current.stage)
      if (step) lastRunningStep = step
    }
  }

  async function confirmUpgrade(): Promise<'ok' | 'unpaired' | 'unavailable' | 'conflict'> {
    const id = taskId.value
    if (!id || !upgradePreview.value || upgradeConfirmation.value !== 'idle'
      || cancelling.value || task.value?.cancel_requested) return 'unavailable'
    const myGeneration = generation
    upgradeConfirmation.value = 'sending'
    try {
      const res = await fetchBridge(
        `/market/tasks/${id}/confirm-upgrade`,
        { method: 'POST' },
        { throwOnTransportError: true },
      )
      if (myGeneration !== generation) return 'unavailable'
      if (!res || res.status === 401 || res.status === 403) return 'unpaired'
      if (res.status === 409) return 'conflict'
      if (!res.ok) return 'unavailable'
      // An earlier poll may still return the preview after confirmation.
      upgradeConfirmation.value = 'accepted'
      return 'ok'
    } catch (err) {
      log.warn('upgrade confirmation failed', { taskId: id, err })
      return 'unavailable'
    } finally {
      if (myGeneration === generation && upgradeConfirmation.value === 'sending') {
        upgradeConfirmation.value = 'idle'
      }
    }
  }

  async function cancel(
    requester?: MarketInstallOwner,
  ): Promise<'ok' | 'unavailable' | 'unpaired' | 'failed'> {
    const id = taskId.value
    if (!id || done.value || cancelling.value) return 'unavailable'
    // Same ownership rule as `dismiss`: a surface may only touch its own task.
    if (requester && owner.value && requester !== owner.value) {
      log.info('cancel ignored: task belongs to another surface', {
        owner: owner.value,
        requester,
      })
      return 'unavailable'
    }

    // The response belongs to `id`. Dismissing (or replacing) the tracked task
    // while this request is in flight must not let the stale body be written
    // back — that would resurrect a task the UI already dropped, and hide the
    // replacement task's own state behind it.
    const myGeneration = generation
    cancelling.value = true
    try {
      // A transport failure throws (→ 'failed'); `null` then only means there
      // is no bridge token, which the caller reports as "pairing required".
      const res = await fetchBridge(
        `/market/tasks/${id}/cancel`,
        { method: 'POST' },
        { throwOnTransportError: true },
      )
      if (myGeneration !== generation) return 'unavailable'
      if (!res || res.status === 401 || res.status === 403) return 'unpaired'
      if (res.ok) {
        const body = (await res.json().catch(() => null)) as MarketInstallTask | null
        if (myGeneration !== generation) return 'unavailable'
        // The body is the pre-cancel snapshot. A poll may already have seen the
        // task finish and ended the loop; adopting the body then would bring a
        // stopped task back as running and hold the install slot forever.
        if (body && !done.value) {
          // The task may have advanced since the last poll; record that stage
          // exactly as a poll would, so a following `canceled` is attributed
          // to the step it actually stopped in. The snapshot can also be *older*
          // than a poll that landed first — then it only contributes the
          // cancel flag and must not walk the stage back.
          const step = TERMINAL_STATUSES.has(body.status) ? null : stageToStep(body.stage)
          const behind = !!step && !!lastRunningStep && orderOf(step) < orderOf(lastRunningStep)
          if (behind) {
            if (task.value) task.value = { ...task.value, cancel_requested: body.cancel_requested }
          } else {
            task.value = body
            observe(performance.now(), body)
            if (step) lastRunningStep = step
          }
        }
        return 'ok'
      }
      // 409 = already inside a stage that cannot be torn down safely.
      if (res.status === 409) return 'unavailable'
      log.warn('cancel rejected', { taskId: id, status: res.status })
      return 'failed'
    } catch (err) {
      log.warn('cancel failed', { taskId: id, err })
      return 'failed'
    } finally {
      // A stale request must not clear the flag a newer task's cancel now owns;
      // `dismiss` / `beginTracking` already reset it for the replacement.
      if (myGeneration === generation) cancelling.value = false
    }
  }

  /**
   * ``requester`` makes dismissal owner-checked: the update popup and the
   * Market dialog share one task, and whichever closes first must not clear a
   * task the other is still displaying. Omit it to force-clear.
   */
  function dismiss(requester?: MarketInstallOwner): void {
    if (requester && owner.value && requester !== owner.value) {
      log.info('dismiss ignored: task belongs to another surface', {
        owner: owner.value,
        requester,
      })
      return
    }
    // Release only what the requester actually holds: the *other* surface may
    // have claimed the slot for its own in-flight preflight, and clearing that
    // would let a third request slip in and create a concurrent backend task.
    if (!requester || reservation.value === requester) reservation.value = null
    clearTracking()
  }

  function clearTracking(preserveRecovery = false): void {
    generation += 1
    clearOvertimeTimer()
    if (taskId.value && !preserveRecovery) forgetStoredTask(taskId.value)
    owner.value = null
    syntheticErrorKey.value = null
    taskId.value = null
    task.value = null
    context.value = null
    samples = []
    peakProgress = 0
    furthestStep = null
    lastRunningStep = null
    failedStep = null
    speed.value = null
    eta.value = null
    overtime.value = false
    cancelling.value = false
    upgradeConfirmation.value = 'idle'
  }

  function toggleDetails(): void {
    detailsExpanded.value = !detailsExpanded.value
  }

  return {
    task,
    context,
    taskId,
    owner,
    reservation,
    reserve,
    release,
    cancelling,
    upgradeConfirmation,
    upgradePreview,
    overtime,
    detailsExpanded,
    // `speed` / `eta` are the raw derivations; `transferText` only formats them.
    // Kept public so the sampling maths can be asserted without string parsing.
    speed,
    eta,
    running,
    done,
    percent,
    barStatus,
    warnings,
    stageLabelKey,
    errorKey,
    rollback,
    transferText,
    steps,
    track,
    confirmUpgrade,
    cancel,
    dismiss,
    toggleDetails,
  }
})
