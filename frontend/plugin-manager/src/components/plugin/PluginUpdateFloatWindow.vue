<template>
  <Transition name="update-float-transition">
    <div
      v-if="updates.popupOpen"
      ref="floatEl"
      class="update-float"
      :style="floatStyle"
      role="dialog"
      aria-live="polite"
      data-yui-guide-id="plugin-update-float"
    >
      <div
        class="update-float__header"
        :class="{ 'update-float__header--dragging': dragging }"
        :title="t('pluginUpdates.dragHint')"
        @pointerdown="onDragStart"
      >
        <div class="update-float__title">
          <el-icon><Top /></el-icon>
          <span class="nk-capbox">{{ title }}</span>
        </div>
        <div class="update-float__actions">
          <button
            class="update-float__icon-btn nk-winbtn"
            type="button"
            :title="t('pluginUpdates.refresh')"
            :disabled="updates.busy"
            @click="updates.check({ force: true })"
          >
            <el-icon :class="{ 'is-spinning': updates.checking }"><Refresh /></el-icon>
          </button>
          <button
            class="update-float__icon-btn nk-winbtn nk-winbtn--close"
            type="button"
            :title="t('pluginUpdates.close')"
            @click="updates.closePopup()"
          >
            <el-icon><Close /></el-icon>
          </button>
        </div>
      </div>

    <div class="update-float__body">
      <div v-if="updates.checking && updates.candidates.length === 0" class="update-float__hint">
        <el-icon class="is-spinning"><Loading /></el-icon>
        <span>{{ t('pluginUpdates.checking') }}</span>
      </div>

      <div v-else-if="updates.candidates.length === 0" class="update-float__hint">
        <span>{{ emptyText }}</span>
      </div>

      <ul v-else class="update-float__list">
        <li
          v-for="candidate in updates.candidates"
          :key="candidate.pluginId"
          class="update-item"
          :data-yui-guide-id="`plugin-update-item-${candidate.pluginId}`"
        >
          <div class="update-item__info">
            <div class="update-item__name" :title="candidate.name">{{ candidate.name }}</div>
            <div class="update-item__versions">
              <span class="update-item__version">{{ candidate.currentVersion || '—' }}</span>
              <el-icon class="update-item__arrow"><Right /></el-icon>
              <span class="update-item__version update-item__version--target">
                {{ candidate.latestVersion }}
              </span>
              <el-tag size="small" effect="plain" class="update-item__channel">
                {{ t(`plugins.installSource.channelLabels.${candidate.channel}`) }}
              </el-tag>
            </div>
            <div v-if="candidate.needsManualUpgrade" class="update-item__note">
              {{ t(candidate.errorKey ?? 'pluginUpdates.manualRequired') }}
            </div>
            <div
              v-else-if="candidate.status === 'failed' && candidate.errorKey"
              class="update-item__note update-item__note--error"
            >
              {{ t(candidate.errorKey) }}
            </div>
          </div>
          <el-button
            class="update-item__button"
            type="primary"
            plain
            size="small"
            :loading="candidate.status === 'updating'"
            :disabled="isItemDisabled(candidate)"
            @click="handleUpdate(candidate.pluginId)"
          >
            {{ candidate.status === 'updating' ? t('pluginUpdates.updating') : t('pluginUpdates.update') }}
          </el-button>
        </li>
      </ul>
    </div>

    <div
      v-if="showProgress"
      class="update-float__progress-panel"
      :class="{ 'update-float__progress-panel--preview': installTask.upgradePreview }"
    >
      <section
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
      </section>
      <MarketInstallProgress
        v-else
        compact
        show-cancel
        :show-version-transition="false"
        @cancel="handleCancelUpdate"
      />
    </div>

    <div v-if="showFooter" class="update-float__footer">
      <span class="update-float__progress">
        {{ updates.batchRunning
          ? t('pluginUpdates.updateAllProgress', {
              done: Math.min(updates.batchDone + 1, updates.batchTotal),
              total: updates.batchTotal,
            })
          : '' }}
      </span>
      <el-button
        type="primary"
        size="small"
        :loading="updates.batchRunning"
        :disabled="!canUpdateAll"
        @click="handleUpdateAll"
      >
        {{ t('pluginUpdates.updateAll') }}
      </el-button>
    </div>
    </div>
  </Transition>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { Close, Loading, Refresh, Right, Top } from '@element-plus/icons-vue'

import MarketInstallProgress from '@/components/plugin/MarketInstallProgress.vue'
import { useMarketInstallTaskStore } from '@/stores/marketInstallTask'
import { usePluginUpdatesStore, type MarketUpdateCandidate } from '@/stores/pluginUpdates'

const { t } = useI18n()
const updates = usePluginUpdatesStore()
const installTask = useMarketInstallTaskStore()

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

// ─── drag handle ────────────────────────────────────────────────────────────
//
// The window is anchored below the connection banner in CSS. Once the
// user drags it, that anchor is replaced by explicit offsets measured from the
// same offsetParent, so the two never fight each other.

const floatEl = ref<HTMLElement | null>(null)
const dragOffset = ref<{ x: number; y: number } | null>(null)
const dragging = ref(false)

/** Never drag the window fully out of reach. */
const MIN_VISIBLE_EDGE_PX = 8
const MIN_VISIBLE_BOTTOM_PX = 48

let activePointerId: number | null = null
const dragStart = {
  pointerX: 0,
  pointerY: 0,
  left: 0,
  top: 0,
  boxLeft: 0,
  boxTop: 0,
  boxWidth: 0,
  minViewportTop: 0,
  maxViewportLeft: 0,
  maxViewportTop: 0,
}

const floatStyle = computed<Record<string, string> | undefined>(() => (
  dragOffset.value
    ? { left: `${dragOffset.value.x}px`, top: `${dragOffset.value.y}px`, right: 'auto' }
    : undefined
))

// Reopening always starts from the anchored corner again, so a window dragged
// into an awkward spot once does not come back there forever.
watch(() => updates.popupOpen, (open) => {
  if (!open) {
    dragOffset.value = null
    stopDragTracking()
  }
})

function clamp(value: number, min: number, max: number): number {
  if (max < min) return min
  return Math.min(Math.max(value, min), max)
}

/** Tracking on ``window`` (rather than pointer capture) keeps the drag alive
 *  when the pointer leaves the window mid-gesture, and keeps working on older
 *  WebViews that do not implement capture. */
function stopDragTracking(): void {
  window.removeEventListener('pointermove', onDragMove)
  window.removeEventListener('pointerup', onDragEnd)
  window.removeEventListener('pointercancel', onDragEnd)
  activePointerId = null
  dragging.value = false
}

function onDragStart(event: PointerEvent): void {
  if (event.button !== 0) return
  // The header also carries the refresh / close buttons.
  if ((event.target as HTMLElement | null)?.closest('button')) return
  const el = floatEl.value
  if (!el) return

  const box = el.getBoundingClientRect()
  const parentBox = (el.offsetParent as HTMLElement | null)?.getBoundingClientRect()

  dragStart.pointerX = event.clientX
  dragStart.pointerY = event.clientY
  dragStart.left = el.offsetLeft
  dragStart.top = el.offsetTop
  dragStart.boxLeft = box.left
  dragStart.boxTop = box.top
  dragStart.boxWidth = box.width
  // Stay below the content's top edge, clear of the titlebar and any banner.
  dragStart.minViewportTop = parentBox?.bottom ?? 0
  dragStart.maxViewportLeft = window.innerWidth - MIN_VISIBLE_EDGE_PX
  dragStart.maxViewportTop = window.innerHeight - MIN_VISIBLE_BOTTOM_PX

  activePointerId = event.pointerId
  dragging.value = true
  window.addEventListener('pointermove', onDragMove)
  window.addEventListener('pointerup', onDragEnd)
  window.addEventListener('pointercancel', onDragEnd)
  event.preventDefault()
}

function onDragMove(event: PointerEvent): void {
  if (activePointerId === null || event.pointerId !== activePointerId) return

  const dx = event.clientX - dragStart.pointerX
  const dy = event.clientY - dragStart.pointerY
  const nextViewportLeft = clamp(
    dragStart.boxLeft + dx,
    MIN_VISIBLE_EDGE_PX,
    dragStart.maxViewportLeft - dragStart.boxWidth,
  )
  const nextViewportTop = clamp(
    dragStart.boxTop + dy,
    dragStart.minViewportTop,
    dragStart.maxViewportTop,
  )
  dragOffset.value = {
    x: dragStart.left + (nextViewportLeft - dragStart.boxLeft),
    y: dragStart.top + (nextViewportTop - dragStart.boxTop),
  }
}

function onDragEnd(event: PointerEvent): void {
  if (activePointerId === null || event.pointerId !== activePointerId) return
  stopDragTracking()
}

/** Dragged offsets are only clamped while dragging; after the app window
 *  shrinks they can sit entirely off-screen, with the close control out of
 *  reach. Fall back to the anchored corner, like reopening does — and end a
 *  drag in progress, whose bounds were measured against the old viewport. */
function onViewportResize(): void {
  if (dragging.value) stopDragTracking()
  dragOffset.value = null
}

window.addEventListener('resize', onViewportResize)

onBeforeUnmount(() => {
  stopDragTracking()
  window.removeEventListener('resize', onViewportResize)
})

const title = computed(() => (
  updates.candidates.length > 0
    ? t('pluginUpdates.titleWithCount', { count: updates.candidates.length })
    : t('pluginUpdates.title')
))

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

async function handleUpdate(pluginId: string): Promise<void> {
  const name = updates.candidates.find((entry) => entry.pluginId === pluginId)?.name || pluginId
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
  else if (result !== 'ok') ElMessage.warning(t('market.cancelInstallUnavailable'))
}

async function handleUpdateAll(): Promise<void> {
  await updates.updateAll()
}
</script>

<style scoped>
.update-float {
  /* AppLayout provides a zero-height anchor below the connection banner,
     keeping this popup clear of the titlebar without a separate header row. */
  position: absolute;
  top: calc(100% + 10px);
  right: var(--nk-s-5);
  z-index: var(--nk-z-sheet);
  display: flex;
  flex-direction: column;
  width: 380px;
  max-width: calc(100% - 40px);
  max-height: min(60vh, 520px);
  border: var(--nk-stroke) solid var(--nk-line-strong);
  border-radius: var(--nk-r-card);
  background: var(--nk-surface-solid);
  box-shadow: var(--nk-shadow-2);
  color: var(--nk-ink);
  overflow: hidden;
}

.update-float-transition-enter-active {
  transition:
    opacity var(--nk-t-base) var(--nk-ease),
    transform var(--nk-t-base) var(--nk-ease),
    border-color var(--nk-t-base) var(--nk-ease);
}

.update-float-transition-leave-active {
  transition:
    opacity var(--nk-t-fast) var(--nk-ease),
    transform var(--nk-t-fast) var(--nk-ease);
}

.update-float-transition-enter-from,
.update-float-transition-leave-to {
  opacity: 0;
  transform: translateY(var(--nk-rise-shift, 14px));
}

.update-float-transition-enter-from {
  border-color: var(--nk-primary);
}

.update-float__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-2);
  padding: var(--nk-s-3) var(--nk-s-3) var(--nk-s-3) var(--nk-s-4);
  border-bottom: 1px solid var(--nk-line);
  cursor: grab;
  /* Keep a touch drag from scrolling the page behind the window. */
  touch-action: none;
  user-select: none;
}

.update-float__header--dragging {
  cursor: grabbing;
}

.update-float__title {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  font-size: var(--nk-fs-md);
  font-weight: 500;
  color: var(--nk-ink);
  min-width: 0;
}

.update-float__actions {
  display: flex;
  align-items: center;
  gap: var(--nk-s-1);
  flex-shrink: 0;
}

.update-float__icon-btn {
  width: 28px;
  height: 28px;
}

.update-float__icon-btn:disabled {
  opacity: 0.4;
  cursor: default;
}

.update-float__body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: var(--nk-s-2) 0;
}

.update-float__hint {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  padding: 18px var(--nk-s-4);
  font-size: var(--nk-fs-sm);
  line-height: 1.5;
  color: var(--nk-ink-2);
}

.update-float__list {
  margin: 0;
  padding: 0;
  list-style: none;
}

.update-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px var(--nk-s-4);
}

.update-item + .update-item {
  border-top: 1px solid var(--nk-line);
}

.update-item__info {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-1);
}

.update-item__name {
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: var(--nk-ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.update-item__versions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink-2);
}

.update-item__version {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  font-variant-numeric: tabular-nums;
}

.update-item__version--target {
  color: var(--nk-primary-ink);
  font-weight: 500;
}

.update-item__arrow {
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink-3);
}

.update-item__channel {
  flex: none;
}

.update-item__note {
  font-size: var(--nk-fs-xs);
  line-height: 1.4;
  color: var(--nk-ink-2);
}

.update-item__note--error {
  color: var(--nk-danger);
}

.update-item__button {
  flex: none;
}

.update-float__progress-panel {
  padding: 10px var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
}

.update-float__progress-panel--preview {
  min-height: 0;
  overflow-y: auto;
}

.upgrade-preview {
  display: grid;
  gap: var(--nk-s-2);
  font-size: var(--nk-fs-xs);
  line-height: 1.45;
  color: var(--nk-ink-2);
  overflow-wrap: anywhere;
}

.upgrade-preview h3,
.upgrade-preview p,
.upgrade-preview ul {
  margin: 0;
}

.upgrade-preview h3 {
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: var(--nk-ink);
}

.upgrade-preview ul {
  padding-inline-start: 18px;
}

.upgrade-preview__warning {
  color: var(--nk-warn);
}

.upgrade-preview__actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--nk-s-2);
}

.update-float__footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-2);
  padding: 10px var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
}

.update-float__progress {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink-2);
  font-variant-numeric: tabular-nums;
}

.is-spinning {
  animation: update-float-spin 0.8s linear infinite;
}

@keyframes update-float-spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}

@media (prefers-reduced-motion: reduce) {
  .is-spinning {
    animation: none;
  }

  .update-float-transition-enter-active,
  .update-float-transition-leave-active {
    transition: none;
  }

  .update-float-transition-enter-from,
  .update-float-transition-leave-to {
    transform: none;
  }
}
</style>
