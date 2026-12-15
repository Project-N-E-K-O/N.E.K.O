/**
 * "Which installed Market plugins have a newer release?" — check, show, upgrade.
 *
 * Data path (no new backend surface is involved):
 *
 *   pluginStore.pluginSummaries[]  →  install_source.source_detail
 *       { plugin_market_id, version, channel }
 *   marketVersions.ensureFresh()  →  GET /market/catalog/api/v1/plugins/latest-versions
 *   hasNewerVersion(current, latest)
 *
 * Everything here is best-effort: a failed lookup must never block the panel,
 * never raise a visible error, and never make an unchecked plugin look up to
 * date. Failures are logged (frontend console with the `[plugin-updates]`
 * prefix, plus structured `[market-catalog]` / `[market-update-check]` lines in
 * the plugin server log, visible under "Server Logs" in this panel).
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { fetchMarketPluginVersions, type MarketPluginVersion } from '@/api/market'
import { fetchBridge, readErrorCode } from '@/api/marketBridge'
import { useGithubMirrorSource } from '@/composables/useGithubMirrorSource'
import { useMarketInstallTaskStore, type TrackOutcome } from '@/stores/marketInstallTask'
import { matchesUpgrade, usePausedMarketTasks, type PausedMarketTask } from '@/stores/pausedMarketTasks'
import { useMarketVersionsStore } from '@/stores/marketVersions'
import { usePluginStore } from '@/stores/plugin'
import { narrowMarketChannel } from '@/utils/narrowChannel'
import { normalizePluginInstallErrorCode, resolvePluginInstallErrorKey } from '@/utils/pluginInstallError'
import { messageKeyReady } from '@/i18n'
import { hasNewerVersion } from '@/utils/version'
import type { PluginInstallSourceDetailMarket, PluginMeta } from '@/types/api'

const LOG_PREFIX = '[plugin-updates]'

export interface MarketUpdateCandidate {
  /** Local plugin.toml id — what the backend lock matches on. */
  pluginId: string
  /** Numeric Market plugin id — what `/plugins/latest-versions` and install use. */
  marketId: string
  name: string
  channel: 'stable' | 'beta'
  currentVersion: string
  latestVersion: string
  status: 'idle' | 'updating' | 'failed'
  /** i18n key, already resolved through `resolvePluginInstallErrorKey`. */
  errorKey: string | null
  /** This release needs manual confirmation or is unavailable for in-place upgrades. */
  needsManualUpgrade: boolean
}

interface MarketUpdateTarget {
  pluginId: string
  marketId: string
  name: string
  channel: 'stable' | 'beta'
  currentVersion: string
}

const BUNDLE_UPGRADE_UNSUPPORTED = 'market_bundle_upgrade_unsupported'

const MANUAL_UPGRADE_CODES = new Set([
  'override_confirmation_required',
  'override_confirmation_changed',
  'override_target_exists',
  'manual_takeover_confirmation_required',
  'manual_takeover_confirmation_not_applicable',
  'manual_takeover_plan_changed',
  'manual_takeover_source_changed',
  'plugin_replacement_source_unsupported',
  'plugin_not_installed_for_upgrade',
  'plugin_install_blocked',
  'plugin_builtin_override_market_required',
  'plugin_builtin_override_blocked',
  BUNDLE_UPGRADE_UNSUPPORTED,
])

const updateLog = {
  info: (...args: unknown[]) => console.info(LOG_PREFIX, ...args),
  warn: (...args: unknown[]) => console.warn(LOG_PREFIX, ...args),
  error: (...args: unknown[]) => console.error(LOG_PREFIX, ...args),
}

/**
 * Only Market-installed plugins are candidates.
 *
 * `manual` / `imported` plugins are rejected by the backend replacement
 * transaction, and a bare `builtin` has no Market identity at all, so neither
 * belongs in a list whose only action is "upgrade from Market".
 */
export function collectMarketUpdateTargets(
  plugins: readonly Pick<PluginMeta, 'id' | 'name' | 'version' | 'install_source'>[],
): MarketUpdateTarget[] {
  const byPluginId = new Map<string, MarketUpdateTarget>()
  for (const plugin of plugins) {
    const source = plugin.install_source
    if (source?.source !== 'market') continue
    const detail = source.source_detail as PluginInstallSourceDetailMarket | null | undefined
    const marketId = String(detail?.plugin_market_id || '').trim()
    // The compact latest-version endpoint only accepts numeric Market ids.
    if (!/^\d+$/.test(marketId)) continue
    const pluginId = String(plugin.id || '').trim()
    if (!pluginId || byPluginId.has(pluginId)) continue
    const channel = narrowMarketChannel(detail?.channel)
    byPluginId.set(pluginId, {
      pluginId,
      marketId,
      name: String(plugin.name || pluginId),
      channel: channel === 'beta' ? 'beta' : 'stable',
      currentVersion: String(detail?.version || plugin.version || ''),
    })
  }
  return [...byPluginId.values()]
}

/** Highest non-withdrawn release that can actually be installed. */
function newestUsableRelease(versions: readonly MarketPluginVersion[]): MarketPluginVersion | null {
  let best: MarketPluginVersion | null = null
  for (const entry of versions) {
    if (entry.yanked_at || !entry.package_url || !entry.package_sha256) continue
    if (!best || hasNewerVersion(best.version, entry.version)) best = entry
  }
  return best
}

export const usePluginUpdatesStore = defineStore('pluginUpdates', () => {
  const paused = usePausedMarketTasks()
  const mirror = useGithubMirrorSource()
  const candidates = ref<MarketUpdateCandidate[]>([])
  const checking = ref(false)
  const checkFailed = ref(false)
  const unresolved = ref(0)
  const popupOpen = ref(false)
  const batchRunning = ref(false)
  const recovering = ref(false)
  const batchDone = ref(0)
  const batchTotal = ref(0)
  /** Bumped per successful popup upgrade, so the Market page can drop its own
   *  installed-version snapshot instead of offering the same upgrade again. */
  const completedUpgrades = ref(0)
  let forceCheckQueued = false
  /** Bumped whenever the user closes the list: a batch update in flight stops there. */
  let popupClosures = 0
  /** pluginId → the version an upgrade from this popup replaced and the one it
   *  installed. The registry sync that follows can fail before the plugin list
   *  is refetched, leaving the replaced version in it. Only while the list still
   *  shows exactly that version is it treated as stale; any other value (caught
   *  up, reinstalled lower from the Market page, ...) is the truth again. The
   *  Market id and channel must match too: the same version string from another
   *  source is a different install. */
  interface SessionInstall { marketId: string; channel: string; from: string; to: string }
  const installedThisSession = new Map<string, SessionInstall>()

  function sameSource(record: SessionInstall, source: { marketId: string; channel: string }): boolean {
    return record.marketId === source.marketId && record.channel === source.channel
  }

  function effectiveVersion(target: MarketUpdateTarget): string {
    const record = installedThisSession.get(target.pluginId)
    if (!record) return target.currentVersion
    if (sameSource(record, target) && target.currentVersion === record.from) return record.to
    installedThisSession.delete(target.pluginId)
    return target.currentVersion
  }

  const updating = computed(
    () => candidates.value.some((candidate) => candidate.status === 'updating'),
  )
  /** True while anything is in flight: a check, a single upgrade, or a batch. */
  const busy = computed(() => checking.value || batchRunning.value || updating.value || recovering.value)

  // ─── check ───────────────────────────────────────────────────────────────

  async function check(options: { force?: boolean } = {}): Promise<void> {
    if (checking.value) {
      // The running check may have read its targets before an upgrade landed;
      // a forced request must not be dropped, or the stale list wins.
      if (options.force) forceCheckQueued = true
      return
    }
    // Re-deriving the list mid-upgrade would replace the very object
    // `updateOne` is mutating, so its failure state would be written to an
    // orphan and never reach the UI.
    if (updating.value) {
      updateLog.info('check skipped: an upgrade is in flight')
      return
    }
    checking.value = true
    const pluginStore = usePluginStore()
    const marketVersions = useMarketVersionsStore()

    try {
      // Summaries carry install_source, so the boot check never pulls the
      // full plugin list the list page deliberately avoids.
      if (pluginStore.pluginSummaries.length === 0) {
        try {
          await pluginStore.fetchPluginSummaries()
        } catch (err) {
          // Fetch failed: keep the previous snapshot rather than pretending
          // nothing is installed.
          checkFailed.value = true
          updateLog.warn('check skipped: plugin list unavailable', err)
          return
        }
      }
      if (pluginStore.pluginSummaries.length === 0) {
        // A successful fetch with no plugins at all: that is a real no-target
        // result, so the stale candidate list has to go — otherwise rows for
        // uninstalled plugins stay clickable and the bridge rejects them.
        candidates.value = []
        unresolved.value = 0
        checkFailed.value = false
        updateLog.info('check done: no plugins installed')
        return
      }

      const targets = collectMarketUpdateTargets(pluginStore.pluginSummaries)
      updateLog.info('check start', {
        force: options.force === true,
        targets: targets.map((t) => `${t.pluginId}@${t.currentVersion}/${t.channel}`),
      })

      if (targets.length === 0) {
        candidates.value = []
        unresolved.value = 0
        checkFailed.value = false
        return
      }

      await marketVersions.ensureFresh(
        targets.map((target) => ({ pluginId: target.marketId, channel: target.channel })),
        { force: options.force },
      )

      if (marketVersions.loadError) {
        // Keep the previous snapshot — a failed lookup must not be reported as
        // "everything is up to date".
        checkFailed.value = true
        updateLog.warn('check incomplete; keeping previous snapshot', marketVersions.loadError)
        return
      }

      const next: MarketUpdateCandidate[] = []
      let unresolvedCount = 0
      // Carry a previous failure / manual verdict forward. Re-checking after a
      // failed upgrade must not silently clear the reason it failed, and a
      // builtin override must not look auto-upgradable again on the next boot.
      const previous = new Map(candidates.value.map((entry) => [entry.pluginId, entry]))
      for (const listed of targets) {
        const target = { ...listed, currentVersion: effectiveVersion(listed) }
        const latest = marketVersions.latest(target.marketId, target.channel)
        if (!latest) {
          unresolvedCount += 1
          // A partial response is not evidence the update went away: keep a
          // previously found candidate for the same install until this target
          // is resolved again or confirmed current.
          const known = previous.get(target.pluginId)
          if (
            known
            && known.marketId === target.marketId
            && known.channel === target.channel
            && hasNewerVersion(target.currentVersion, known.latestVersion)
          ) {
            next.push({ ...known, currentVersion: target.currentVersion })
          }
          updateLog.warn('no latest version reported', {
            pluginId: target.pluginId,
            marketId: target.marketId,
            channel: target.channel,
          })
          continue
        }
        if (!hasNewerVersion(target.currentVersion, latest)) continue
        updateLog.info('update available', {
          pluginId: target.pluginId,
          marketId: target.marketId,
          channel: target.channel,
          current: target.currentVersion,
          latest,
        })
        // Verdicts belong to one install: a plugin that was replaced or moved
        // channel since is a different upgrade and starts clean.
        const priorEntry = previous.get(target.pluginId)
        const prior = priorEntry
          && priorEntry.marketId === target.marketId
          && priorEntry.channel === target.channel
          && priorEntry.latestVersion === latest
          ? priorEntry
          : undefined
        const needsManualUpgrade = prior?.needsManualUpgrade === true
        next.push({
          ...target,
          latestVersion: latest,
          status: prior?.status === 'failed' ? 'failed' : 'idle',
          errorKey: prior?.status === 'failed' || needsManualUpgrade ? prior?.errorKey ?? null : null,
          needsManualUpgrade,
        })
      }

      candidates.value = next
      unresolved.value = unresolvedCount
      checkFailed.value = false
      updateLog.info('check done', { updates: next.length, unresolved: unresolvedCount })
    } catch (err) {
      checkFailed.value = true
      updateLog.error('check failed', err)
    } finally {
      checking.value = false
      if (forceCheckQueued) {
        forceCheckQueued = false
        // Awaited, so callers that act on the result (the boot popup decision,
        // the batch's final reconcile) see the re-checked list, not the stale one.
        await check({ force: true })
      }
    }
  }

  // ─── upgrade ─────────────────────────────────────────────────────────────

  function failCandidate(
    candidate: MarketUpdateCandidate,
    errorKey: string,
    detail: unknown,
  ): false {
    candidate.status = 'failed'
    candidate.errorKey = errorKey
    updateLog.error('upgrade failed', {
      pluginId: candidate.pluginId,
      marketId: candidate.marketId,
      errorKey,
      detail,
    })
    return false
  }

  function requireManualUpgrade(candidate: MarketUpdateCandidate, code: string): false {
    updateLog.warn('upgrade needs manual handling', { pluginId: candidate.pluginId, code })
    candidate.status = 'idle'
    candidate.errorKey = code === BUNDLE_UPGRADE_UNSUPPORTED ? resolvePluginInstallErrorKey(code) : null
    candidate.needsManualUpgrade = true
    return false
  }

  /** The version installed *now* for the candidate's install, or null when the
   *  plugin is gone or no longer comes from the same Market id and channel —
   *  the upgrade fetches and submits the release from `candidate.channel`, so a
   *  plugin that switched channel would be pulled back onto the old one. */
  function installedVersionNow(candidate: MarketUpdateCandidate): string | null {
    const target = collectMarketUpdateTargets(usePluginStore().pluginSummaries)
      .find((entry) => entry.pluginId === candidate.pluginId)
    if (!target || target.marketId !== candidate.marketId || target.channel !== candidate.channel) {
      return null
    }
    return effectiveVersion(target)
  }

  function isStillOutdated(candidate: MarketUpdateCandidate): boolean {
    const installed = installedVersionNow(candidate)
    return installed !== null && hasNewerVersion(installed, candidate.latestVersion)
  }

  async function finishCandidate(candidate: MarketUpdateCandidate): Promise<void> {
    updateLog.info('upgrade succeeded', {
      pluginId: candidate.pluginId,
      marketId: candidate.marketId,
      version: candidate.latestVersion,
    })
    // Sync before dropping the row: while it is still `updating` the popup stays
    // busy, so a refresh cannot snapshot the pre-upgrade plugin list and offer
    // the version that was just installed again.
    // Chained upgrades on a still-stale list keep the version the list shows.
    const previous = installedThisSession.get(candidate.pluginId)
    const chained = !!previous && sameSource(previous, candidate) && previous.to === candidate.currentVersion
    installedThisSession.set(candidate.pluginId, {
      marketId: candidate.marketId,
      channel: candidate.channel,
      from: chained ? previous.from : candidate.currentVersion,
      to: candidate.latestVersion,
    })
    await usePluginStore().syncRegistryAndFetchSummaries().catch((err: unknown) => {
      // The backend upgrade itself succeeded, so this stays a success; the
      // floor recorded above keeps later checks from re-offering the release.
      updateLog.warn('registry sync failed after upgrade', err)
    })
    candidates.value = candidates.value.filter((entry) => entry.pluginId !== candidate.pluginId)
    completedUpgrades.value += 1
  }

  function handleUnsuccessfulUpgrade(
    candidate: MarketUpdateCandidate,
    outcome: TrackOutcome,
    installTask: ReturnType<typeof useMarketInstallTaskStore>,
  ): false {
    if (outcome.errorCode === BUNDLE_UPGRADE_UNSUPPORTED) {
      installTask.dismiss('float')
      return requireManualUpgrade(candidate, outcome.errorCode)
    }
    if (outcome.refused || outcome.paused || outcome.aborted || outcome.canceled) {
      candidate.status = 'idle'
      candidate.errorKey = null
      return false
    }
    return failCandidate(candidate, outcome.errorKey || 'market.installFailed', 'task not ok')
  }

  // A preview may outlive its row, e.g. when a newer release supersedes it.
  // Rejoin only the original task and never infer a version floor from history.
  async function resumeUpgrade(saved: PausedMarketTask): Promise<TrackOutcome> {
    const installTask = useMarketInstallTaskStore()
    if (checking.value || recovering.value || saved.owner !== 'float'
      || !paused.tasks.some(item => item.taskId === saved.taskId)
      || !installTask.reserve('float')) {
      return { ok: false, refused: true, errorKey: 'market.installAlreadyRunning' }
    }
    recovering.value = true
    try {
      // Older paused records predate marketId. If there is still a matching
      // candidate, verify its catalog identity as well as its local plugin id.
      const row = candidates.value.find(entry => paused.findUpgrade(entry)?.taskId === saved.taskId)
      const context = { ...saved.context, marketId: saved.context.marketId ?? row?.marketId }
      const outcome = await installTask.track(saved.taskId, context, 'float', true)
      if (outcome.ok || outcome.superseded) {
        installedThisSession.delete(saved.context.pluginId)
        await usePluginStore().syncRegistryAndFetchSummaries({ invalidateInstalled: true }).catch(() => undefined)
        if (outcome.ok) completedUpgrades.value += 1
        await check({ force: true })
      } else {
        // A check may have rebuilt the list while we waited. The task has
        // already left the paused list, so match its original target directly.
        const current = candidates.value.find(entry => matchesUpgrade(context, entry))
        if (current && !current.needsManualUpgrade) handleUnsuccessfulUpgrade(current, outcome, installTask)
      }
      return outcome
    } finally {
      recovering.value = false
      installTask.release('float')
    }
  }

  async function updateOne(pluginId: string, { preview = false } = {}): Promise<boolean> {
    const candidate = candidates.value.find((entry) => entry.pluginId === pluginId)
    if (!candidate || candidate.needsManualUpgrade) return false
    if (candidate.status === 'updating') return false
    const saved = paused.findUpgrade(candidate)
    if (saved) return (await resumeUpgrade(saved)).ok

    // Symmetric with `check`'s own `updating` guard: a check in flight will
    // rebuild `candidates` after its await, which would orphan the very object
    // this method is about to mutate. The popup already disables its buttons
    // while checking, so this only closes the hole structurally.
    if (checking.value) {
      updateLog.warn('upgrade refused: an update check is in flight', { pluginId })
      return false
    }

    // The list is a snapshot from the last check; plugins can be removed or
    // upgraded elsewhere since (e.g. deleted from the plugin list, which does
    // not re-run the check). Re-read the installed state before posting, or an
    // upgrade goes out for a plugin that is no longer there.
    if (!isStillOutdated(candidate)) {
      updateLog.info('candidate dropped: no longer installed or no longer outdated', { pluginId })
      candidates.value = candidates.value.filter((entry) => entry.pluginId !== pluginId)
      return false
    }

    // Claim the shared slot atomically, before the async version lookup and the
    // POST: a plain `running` read is racy because this method awaits in
    // between, so the Market panel could create a second, untracked worker.
    const installTask = useMarketInstallTaskStore()
    // Drop this popup's previous result first, while no slot is held yet (so the
    // dismiss cannot release a reservation): otherwise its "completed" panel
    // stays up through the next preflight, and beside it if that fails early.
    if (installTask.done && installTask.owner === 'float') installTask.dismiss('float')
    if (!installTask.reserve('float')) {
      updateLog.warn('upgrade refused: an install slot is already claimed', { pluginId })
      return false
    }

    candidate.status = 'updating'
    candidate.errorKey = null
    updateLog.info('upgrade start', {
      pluginId: candidate.pluginId,
      marketId: candidate.marketId,
      from: candidate.currentVersion,
      to: candidate.latestVersion,
    })

    const followUpdate = async (id: string) => {
      const outcome = await installTask.track(id, {
        pluginId: candidate.pluginId,
        marketId: candidate.marketId,
        name: candidate.name,
        mode: 'upgrade',
        channel: candidate.channel,
        fromVersion: candidate.currentVersion,
        toVersion: candidate.latestVersion,
      }, 'float')
      if (!outcome.ok) return handleUnsuccessfulUpgrade(candidate, outcome, installTask)

      await finishCandidate(candidate)
      return true
    }

    try {
      // Fetch the version table for the candidate's *own* channel. The
      // plugin-detail endpoint returns whatever the default channel calls
      // "latest", so using it here would silently pull a beta install back onto
      // stable.
      const versions = await fetchMarketPluginVersions(candidate.marketId, {
        channel: candidate.channel,
      })
      if (!versions) {
        return failCandidate(
          candidate,
          'market.marketListFetchFailed',
          `version table unavailable on channel ${candidate.channel}`,
        )
      }
      // Install what the channel offers *now*, not blindly the version the
      // check saw: a row carried over a partial lookup may point at a release
      // that has since been withdrawn or superseded.
      const release = newestUsableRelease(versions)
      // Compare against what is installed *now*, re-read after the await: the
      // plugin may have been upgraded elsewhere meanwhile, and measuring from
      // the checked version could then install a lower release (a downgrade).
      const installedNow = installedVersionNow(candidate)
      if (!release || installedNow === null || !hasNewerVersion(installedNow, release.version)) {
        updateLog.info('candidate dropped: channel no longer offers a newer release', {
          pluginId,
          detected: candidate.latestVersion,
        })
        candidate.status = 'idle'
        candidates.value = candidates.value.filter((entry) => entry.pluginId !== pluginId)
        return false
      }
      if (release.version !== candidate.latestVersion) {
        updateLog.info('newest release differs from the checked one', {
          pluginId,
          detected: candidate.latestVersion,
          installing: release.version,
        })
        candidate.latestVersion = release.version
      }
      candidate.currentVersion = installedNow
      const packageUrl = release.package_url
      const packageSha256 = release.package_sha256
      if (!packageUrl || !packageSha256) {
        return failCandidate(candidate, 'market.installFailed', 'release has no package_url/sha256')
      }

      try {
        await mirror.ensureDownloadPreferences()
      } catch {
        return failCandidate(candidate, 'mirrorSource.saveFailed', 'download preferences unavailable')
      }

      const res = await fetchBridge(preview ? '/market/upgrade-preview' : '/market/install', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          package_url: packageUrl,
          canonical_package_url: packageUrl,
          package_sha256: packageSha256,
          payload_hash: release.payload_hash ?? null,
          plugin_id: candidate.marketId,
          version: release.version,
          channel: release.channel || candidate.channel,
          published_at: release.created_at || null,
          // Matches the active lock entry: the backend looks up by plugin.toml
          // id first and only falls back to the Market id.
          expected_plugin_toml_id: candidate.pluginId,
          expected_current_version: installedNow,
          mode: 'upgrade',
          on_conflict: 'fail',
        }),
      // A rejected fetch lands in the catch below as `installFailed`; only a
      // missing token is left to mean "pairing required".
      }, { throwOnTransportError: true })
      if (!res) {
        return failCandidate(candidate, 'market.pairRequired', 'bridge token unavailable')
      }
      if (res.status === 403) {
        return failCandidate(candidate, 'market.pairRequired', 'bridge token rejected')
      }

      if (!res.ok) {
        if (preview && res.status === 404) {
          return failCandidate(candidate, 'pluginUpdates.previewUnavailable', 'upgrade preview endpoint unavailable')
        }
        const body = await res.json().catch(() => null)
        const code = normalizePluginInstallErrorCode(readErrorCode(body))
        if (MANUAL_UPGRADE_CODES.has(code)) return requireManualUpgrade(candidate, code)
        return failCandidate(
          candidate,
          // Shown once by the update window (ElMessage): its words must be there.
          await messageKeyReady(resolvePluginInstallErrorKey(code)),
          `install rejected status=${res.status} code=${code || 'unknown'}`,
        )
      }

      const body = await res.json().catch(() => null) as { task_id?: string } | null
      if (!body?.task_id) {
        if (preview) {
          return failCandidate(candidate, 'pluginUpdates.previewUnavailable', 'upgrade preview task missing')
        }
        await finishCandidate(candidate)
        return true
      }

      return await followUpdate(String(body.task_id))
    } catch (err) {
      return failCandidate(candidate, 'market.installFailed', err)
    } finally {
      if (preview && candidate.errorKey === 'market.confirmationChanged') {
        await usePluginStore().fetchPluginSummaries().catch((err: unknown) => {
          updateLog.warn('could not refresh plugins after a stale preview', err)
        })
      }
      installTask.release('float')
    }
  }

  /** Serial by construction: concurrent upgrades would fight over the same
   *  plugin directories and the backend's replacement transaction. */
  async function updateAll(): Promise<void> {
    if (batchRunning.value) return
    const queue = candidates.value
      .filter((candidate) => !candidate.needsManualUpgrade && candidate.status !== 'updating')
      .map((candidate) => candidate.pluginId)
    if (queue.length === 0) return

    const closuresAtStart = popupClosures
    batchRunning.value = true
    batchTotal.value = queue.length
    batchDone.value = 0
    updateLog.info('batch start', { count: queue.length })

    try {
      for (const pluginId of queue) {
        if (popupClosures !== closuresAtStart) break
        // Earlier iterations may have removed this candidate (success) or sent
        // it down the manual path; re-read instead of trusting the queue.
        const current = candidates.value.find((entry) => entry.pluginId === pluginId)
        if (current && !current.needsManualUpgrade) await updateOne(pluginId, { preview: true })
        batchDone.value += 1
      }
      updateLog.info('batch finished', { done: batchDone.value, total: batchTotal.value })
      // Reconcile once at the end; per-item registry syncs already happened.
      // Kept inside the batch flag so a click cannot start a second round while
      // the list is being rebuilt.
      await check({ force: true })
    } finally {
      batchRunning.value = false
    }
  }

  // ─── popup plumbing ──────────────────────────────────────────────────────

  function closePopup(): void {
    popupClosures += 1
    popupOpen.value = false
  }

  /** Toolbar button: always gives feedback, even when there is nothing to show. */
  async function openFromButton(): Promise<void> {
    popupOpen.value = true
    if (busy.value) return
    await check({ force: true })
  }

  /**
   * Once per panel window load, a short while after the first screen. Opens nothing: what it
   * finds shows as a dot on the sidebar's plugins entry and a line on the Installed tab, and the
   * list opens only when asked for there.
   */
  async function checkOnBoot(): Promise<void> {
    await check()
    updateLog.info('boot check done', {
      count: candidates.value.length,
      unresolved: unresolved.value,
      failed: checkFailed.value,
    })
  }

  return {
    candidates,
    checking,
    checkFailed,
    unresolved,
    popupOpen,
    batchRunning,
    batchDone,
    batchTotal,
    completedUpgrades,
    busy,
    check,
    resumeUpgrade,
    updateOne,
    updateAll,
    closePopup,
    openFromButton,
    checkOnBoot,
  }
})
