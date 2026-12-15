<template>
  <!-- The list of updates: opened from the Installed tab's "worth a look" line or its "check for updates".
       It is never opened by itself; the sidebar's plugins entry carries a small dot while updates wait. -->
  <ConsoleDrawer
    :model-value="updates.popupOpen"
    :title="w('updates.title')"
    :close-label="w('updates.close')"
    :close-on-click-modal="false"
    :before-close="holdWhileWorking"
    @update:model-value="onModel"
  >
    <template #sub><span data-testid="plugin-update-sub">{{ subText }}</span></template>
    <template #actions>
      <el-button size="small" :loading="updates.checking" :disabled="updates.busy" data-testid="plugin-update-recheck" @click="updates.check({ force: true })">
        {{ w('updates.recheck') }}
      </el-button>
    </template>

    <div class="update-list" data-yui-guide-id="plugin-update-float" data-testid="plugin-update-drawer">
      <MarketPausedTasks
        owner="float"
        :items="detachedTasks"
        :busy="updates.busy || !!installTask.reservation || installTask.running"
        @check="handleResume"
      />
      <p v-if="updates.checking && updates.candidates.length === 0" class="update-list__hint" role="status">
        {{ t('pluginUpdates.checking') }}
      </p>
      <ConsoleEmpty v-else-if="updates.candidates.length === 0 && !detachedTasks.length && !showProgress" :text="emptyText" />
      <div v-else class="update-list__rows">
        <ListRow
          v-for="candidate in updates.candidates"
          :key="candidate.pluginId"
          class="update-item"
          :title="candidate.name"
          :data-yui-guide-id="`plugin-update-item-${candidate.pluginId}`"
          :data-plugin-id="candidate.pluginId"
        >
          <template #sub>
            <span class="update-item__versions">
              <span class="update-item__version">{{ candidate.currentVersion || '—' }}</span>
              <span aria-hidden="true">→</span>
              <span class="update-item__version update-item__version--target">{{ candidate.latestVersion }}</span>
              <span class="update-item__channel">· {{ t(`plugins.installSource.channelLabels.${candidate.channel}`) }}</span>
            </span>
            <span v-if="candidate.needsManualUpgrade" class="update-item__note">
              {{ t(candidate.errorKey ?? 'pluginUpdates.manualRequired') }}
            </span>
            <span v-else-if="candidate.status === 'idle' && paused.findUpgrade(candidate)" class="update-item__note">
              {{ t('market.trackingPaused') }}
            </span>
            <span v-else-if="candidate.status === 'failed' && candidate.errorKey" class="update-item__note update-item__note--error">
              {{ t(candidate.errorKey) }}
            </span>
          </template>
          <template #trail>
            <el-button
              class="update-item__button"
              type="primary"
              plain
              size="small"
              :loading="candidate.status === 'updating'"
              :disabled="isItemDisabled(candidate)"
              @click="handleUpdate(candidate.pluginId)"
            >
              {{ candidate.status === 'updating' ? t('pluginUpdates.updating')
                : paused.findUpgrade(candidate) ? t('market.checkSubmission') : t('pluginUpdates.update') }}
            </el-button>
          </template>
        </ListRow>
      </div>

      <section
        v-if="showProgress"
        class="update-list__progress"
        :class="{ 'update-list__progress--preview': installTask.upgradePreview }"
      >
        <div
          v-if="installTask.upgradePreview"
          class="upgrade-preview"
          aria-labelledby="plugin-upgrade-preview-title"
        >
          <h3 id="plugin-upgrade-preview-title">{{ t('pluginUpdates.previewTitle') }}</h3>
          <p>{{ t('pluginUpdates.previewVersions', {
            from: installTask.upgradePreview.current_version || '—',
            to: installTask.upgradePreview.target_version,
          }) }}</p>
          <ul v-if="installTask.upgradePreview.permission_changes?.length">
            <li
              v-for="permission in installTask.upgradePreview.permission_changes"
              :key="permission.id"
            >
              {{ t(`pluginUpdates.previewPermission.${permission.change}`, { permission: permission.id }) }}
            </li>
          </ul>
          <p v-else-if="installTask.upgradePreview.permission_changes === null">
            {{ t('pluginUpdates.previewPermissionsUnknown') }}
          </p>
          <p v-else-if="!installTask.upgradePreview.undeclared_permission_change">
            {{ t('pluginUpdates.previewPermissionsUnchanged') }}
          </p>
          <p v-if="installTask.upgradePreview.undeclared_permission_change">
            {{ t(`pluginUpdates.previewUndeclaredPermission.${installTask.upgradePreview.undeclared_permission_change}`) }}
          </p>
          <p v-if="installTask.upgradePreview.lock_changed">{{ t('pluginUpdates.previewLockChanged') }}</p>
          <p v-if="installTask.upgradePreview.excluding_python_requirement" class="upgrade-preview__warning">
            {{ t('pluginUpdates.previewPythonMismatch', {
              current: installTask.upgradePreview.python_version,
              required: installTask.upgradePreview.excluding_python_requirement,
            }) }}
          </p>
          <p v-else-if="installTask.upgradePreview.lock_python_check_incomplete" class="upgrade-preview__warning">
            {{ t('pluginUpdates.previewLockPythonUnknown') }}
          </p>
          <div class="upgrade-preview__actions">
            <el-button
              text
              size="small"
              :loading="installTask.cancelling"
              :disabled="installTask.upgradeConfirmation === 'sending' || installTask.task?.cancel_requested"
              @click="handleCancelUpdate"
            >{{ t('common.cancel') }}</el-button>
            <el-button
              type="primary"
              size="small"
              :loading="installTask.upgradeConfirmation === 'sending'"
              :disabled="installTask.cancelling || installTask.task?.cancel_requested"
              @click="handleConfirmUpgrade"
            >{{ t('pluginUpdates.previewConfirm') }}</el-button>
          </div>
        </div>
        <MarketInstallProgress
          v-else
          compact
          show-cancel
          :show-version-transition="false"
          @cancel="handleCancelUpdate"
        />
      </section>
    </div>

    <template v-if="showFooter" #footer>
      <span class="update-list__batch">
        {{ updates.batchRunning
          ? t('pluginUpdates.updateAllProgress', {
              done: Math.min(updates.batchDone + 1, updates.batchTotal),
              total: updates.batchTotal,
            })
          : '' }}
      </span>
      <el-button
        type="primary"
        :loading="updates.batchRunning"
        :disabled="!canUpdateAll"
        data-testid="plugin-update-all"
        @click="handleUpdateAll"
      >
        {{ t('pluginUpdates.updateAll') }}
      </el-button>
    </template>
  </ConsoleDrawer>
</template>

<script setup lang="ts">
import { computed, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'

import MarketInstallProgress from '@/components/plugin/MarketInstallProgress.vue'
import MarketPausedTasks from '@/components/plugin/MarketPausedTasks.vue'
import ConsoleDrawer from '@/components/console/ConsoleDrawer.vue'
import ListRow from '@/components/console/ListRow.vue'
import ConsoleEmpty from '@/components/console/ConsoleEmpty.vue'
import { usePluginConsoleWords } from '@/components/plugin/console/words'
import { useMarketInstallTaskStore } from '@/stores/marketInstallTask'
import { usePausedMarketTasks, type PausedMarketTask } from '@/stores/pausedMarketTasks'
import { usePluginUpdatesStore, type MarketUpdateCandidate } from '@/stores/pluginUpdates'

const { t } = useI18n()
const { w } = usePluginConsoleWords()
const updates = usePluginUpdatesStore()
const paused = usePausedMarketTasks()
const installTask = useMarketInstallTaskStore()
const detachedTasks = computed(() => paused.tasks.filter(item => item.owner === 'float'
  && !updates.candidates.some(candidate => !candidate.needsManualUpgrade
    && paused.findUpgrade(candidate)?.taskId === item.taskId)))

/** Only one install runs at a time, so one shared progress panel is enough —
 *  but never render a task the Market dialog owns. */
const showProgress = computed(() => !!installTask.task && installTask.owner === 'float')

/** Once the popup is gone the task panel has nowhere to be shown — but only
 *  release a task this surface started, never one the Market dialog owns.
 *  A held reservation means the next upgrade is already between its version
 *  lookup and its POST: `dismiss` would free that slot and let the Market page
 *  start a concurrent worker. `track` replaces the finished task anyway.
 *  Re-evaluated when the slot or the task settles, so a preflight that fails
 *  before creating its task still clears the stale panel it left behind. */
watch(
  () => [updates.popupOpen, installTask.reservation, installTask.done] as const,
  ([open, reservation, done]) => {
    if (!open && done && reservation !== 'float') installTask.dismiss('float')
  },
)

// Closing during the download also cancels the preview when the first poll
// delivers it. Watch the ID so later polls of the same task cannot resend it.
const hiddenPreviewTaskId = computed(() => !updates.popupOpen && installTask.owner === 'float'
  && installTask.upgradePreview && installTask.upgradeConfirmation === 'idle'
  && !installTask.task?.cancel_requested ? installTask.taskId : null)

let cancellationRequest: { taskId: string | null; result: ReturnType<typeof installTask.cancel> } | null = null

// Let the close watcher share a cancel that the user has already started.
async function cancelUpdate() {
  const taskId = installTask.taskId
  if (cancellationRequest?.taskId === taskId) return cancellationRequest.result
  const cancellation = { taskId, result: installTask.cancel('float') }
  cancellationRequest = cancellation
  let accepted = false
  try {
    const result = await cancellation.result
    accepted = result === 'ok'
    return result
  } finally {
    // A poll started before the request can still show the preview after it succeeds.
    if (!accepted && cancellationRequest === cancellation) cancellationRequest = null
  }
}

watch(hiddenPreviewTaskId, async (taskId, _previousTaskId, onCleanup) => {
  if (!taskId) return
  let active = true
  onCleanup(() => { active = false })
  const result = await cancelUpdate()
  if (result === 'failed' && active && hiddenPreviewTaskId.value === taskId) {
    await cancelUpdate()
  }
})

// The line under the title: how many can be updated.
const subText = computed(() => (
  updates.candidates.length > 0
    ? w('updates.sub', { count: updates.candidates.length }, updates.candidates.length)
    : updates.checking ? t('pluginUpdates.checking') : w('updates.subNone')
))

function onModel(open: boolean): void {
  if (!open) updates.closePopup()
}

/**
 * Closing the list stops "update all" before its next plugin and cancels an upgrade waiting for
 * its preview to be confirmed (the old window was not modal: only its own close button did that).
 * So a click beside the drawer never closes it, and Esc does only while nothing is under way;
 * the close button always does, as before.
 */
function holdWhileWorking(done: () => void): void {
  const working = updates.batchRunning
    || !!installTask.upgradePreview
    || (installTask.owner === 'float' && installTask.running)
  if (!working) done()
}

// A failed or partial check must not read as "nothing to update" — the two
// cases need different copy so the user knows which one they are looking at.
const emptyText = computed(() => (
  updates.checkFailed || updates.unresolved > 0
    ? t('pluginUpdates.checkIncomplete')
    : t('pluginUpdates.allUpToDate')
))

const showFooter = computed(() => (
  updates.candidates.length > 0 || updates.batchRunning
))

const canUpdateAll = computed(() => (
  !updates.busy
  && !installTask.running
  && !installTask.reservation
  && updates.candidates.some((candidate) => !candidate.needsManualUpgrade)
))

function isItemDisabled(candidate: MarketUpdateCandidate): boolean {
  return candidate.needsManualUpgrade
    || updates.checking
    || updates.batchRunning
    || installTask.running
    || !!installTask.reservation
    || candidate.status === 'updating'
}

/** Failures stay visible in the list; the toast only confirms the click was
 *  understood. Nothing here blocks the rest of the panel. */
function announceOutcome(pluginId: string, name: string, succeeded: boolean): void {
  const candidate = updates.candidates.find((entry) => entry.pluginId === pluginId)
  if (succeeded) {
    // The progress panel already turned amber for a warned install; a green
    // toast next to it would contradict that verdict.
    const warnings = installTask.owner === 'float' && installTask.context?.pluginId === pluginId
      ? installTask.warnings
      : []
    if (warnings.length > 0) {
      ElMessage.warning(t('package.install.completedWithWarnings', { plugin: name, reasons: warnings.join('; ') }))
    } else {
      ElMessage.success(t('pluginUpdates.updateSucceeded', { name }))
    }
    return
  }
  // Dropped without an upgrade (no longer installed / no longer outdated): the
  // row simply disappears, which is the whole answer.
  if (!candidate) return
  if (candidate.needsManualUpgrade) {
    ElMessage.warning(t(candidate.errorKey ?? 'pluginUpdates.manualRequired'))
    return
  }
  if (candidate.status === 'failed' && candidate.errorKey) {
    ElMessage.error(t(candidate.errorKey))
  }
}

async function handleResume(saved: PausedMarketTask): Promise<void> {
  const outcome = await updates.resumeUpgrade(saved)
  if (outcome.ok) announceOutcome(saved.context.pluginId, saved.context.name, true)
  else if (outcome.errorKey && !outcome.canceled) ElMessage.warning(t(outcome.errorKey))
}

async function handleUpdate(pluginId: string): Promise<void> {
  const candidate = updates.candidates.find((entry) => entry.pluginId === pluginId)
  const saved = candidate && paused.findUpgrade(candidate)
  if (saved) return handleResume(saved)
  const name = candidate?.name || pluginId
  const succeeded = await updates.updateOne(pluginId, { preview: true })
  announceOutcome(pluginId, name, succeeded)
}

async function handleConfirmUpgrade(): Promise<void> {
  const result = await installTask.confirmUpgrade()
  if (result === 'unpaired') ElMessage.warning(t('market.pairRequired'))
  else if (result === 'unavailable') ElMessage.warning(t('pluginUpdates.previewConfirmFailed'))
}

async function handleCancelUpdate(): Promise<void> {
  const result = await cancelUpdate()
  if (!updates.popupOpen) return
  if (result === 'unpaired') ElMessage.warning(t('market.pairRequired'))
  else if (result === 'failed') ElMessage.warning(t('market.cancelInstallUnknown'))
  else if (result !== 'ok') ElMessage.warning(t('market.cancelInstallUnavailable'))
}

async function handleUpdateAll(): Promise<void> {
  await updates.updateAll()
}
</script>

<style scoped>
.update-list { display: flex; flex-direction: column; gap: var(--nk-s-5); min-width: 0; }
.update-list__hint { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.update-list__rows { margin-inline: calc(-1 * var(--nk-s-4)); }
.update-item :deep(.list-row__sub) { display: flex; flex-direction: column; gap: 4px; white-space: normal; }
.update-item__versions { display: inline-flex; align-items: baseline; flex-wrap: wrap; gap: 6px; }
.update-item__version { font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; letter-spacing: 0; }
.update-item__version--target { color: var(--nk-ink); font-weight: 600; }
.update-item__channel { color: var(--nk-ink-3); }
.update-item__note { color: var(--nk-ink-2); }
.update-item__note--error { color: var(--nk-danger); }
/* What is being installed: below the list, set off by a thin line (not a box). */
.update-list__progress { padding-top: var(--nk-s-5); border-top: 1px solid var(--nk-line); }
.upgrade-preview h3 { margin: 0 0 var(--nk-s-2); color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.upgrade-preview p, .upgrade-preview li { margin: 0 0 6px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.upgrade-preview ul { margin: 0 0 6px; padding-inline-start: 1.2em; }
.upgrade-preview__warning { color: var(--nk-warn) !important; }
.upgrade-preview__actions { display: flex; justify-content: flex-end; gap: var(--nk-s-2); margin-top: var(--nk-s-3); }
.update-list__batch { margin-inline-end: auto; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
