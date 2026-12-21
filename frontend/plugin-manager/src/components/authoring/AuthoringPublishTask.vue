<template>
  <section class="authoring-publish-task">
    <h4 class="authoring-publish-task__head">
      <el-tag
        size="small"
        :type="TASK_TAG_TYPES[task.status]"
        class="authoring-task-status"
        :class="`authoring-task-status--${task.status}`"
      >
        <span class="authoring-task-status__dot" aria-hidden="true" />
        <span>{{
          t(
            task.status === 'succeeded' &&
              task.market_status &&
              !['published', 'already_published', 'approved'].includes(task.market_status)
              ? 'authoring.publishTaskMarketAccepted'
              : TASK_LABELS[task.status]
          )
        }}</span>
      </el-tag>
      <span v-if="finishedAt" class="authoring-publish-task__time authoring-muted authoring-small">{{
        t('authoring.publishTaskLastRun', { time: finishedAt })
      }}</span>
      <span v-if="task.message" class="authoring-publish-task__message authoring-small">{{
        task.message
      }}</span>
      <a
        v-if="task.status === 'succeeded' && task.release_url"
        class="authoring-publish-task__url"
        href="#"
        @click.prevent="openExternalUrl(task.release_url)"
        >{{ task.release_url }}</a
      >
      <el-button
        v-if="active"
        type="danger"
        class="authoring-publish-task__cancel"
        size="small"
        :icon="XIcon"
        :loading="canceling"
        @click="emit('cancel')"
      >
        {{ t('authoring.publishCancelTask') }}
      </el-button>
    </h4>
    <!-- Only a failure watched here opens the log; an earlier run stays collapsed. -->
    <details
      v-if="task.log.length"
      class="authoring-publish-task__details"
      :open="task.status === 'failed' && watched"
    >
      <summary class="authoring-publish-task__summary"><NekoIcon :icon="iconChevDown" class="fold-chev" />{{ t('authoring.publishTaskLog') }}</summary>
      <pre class="authoring-publish-task__log">{{ task.log.join('\n') }}</pre>
    </details>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconChevDown, iconX } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { publishTaskActive, type PublishTask, type PublishTaskStatus } from '@/api/pluginProjects'
import { openExternalUrl } from '@/utils/openExternal'
import { formatRunTimestamp } from '@/utils/runDisplay'
const XIcon = nekoElIcon(iconX)

const TASK_TAG_TYPES: Record<PublishTaskStatus, 'success' | 'danger' | 'warning' | 'info'> = {
  queued: 'info',
  running: 'warning',
  succeeded: 'success',
  failed: 'danger',
  canceled: 'info',
}
const TASK_LABELS: Record<PublishTaskStatus, string> = {
  queued: 'authoring.publishTaskQueued',
  running: 'authoring.publishTaskRunning',
  succeeded: 'authoring.publishTaskSucceeded',
  failed: 'authoring.publishTaskFailed',
  canceled: 'authoring.publishTaskCanceled',
}

/** The latest publish task, shown inside the step its mode belongs to. */
const props = defineProps<{
  task: PublishTask
  /** True once the panel saw the task active, so its outcome is news, not history. */
  watched: boolean
  canceling: boolean
}>()
const emit = defineEmits<{ cancel: [] }>()
const { t } = useI18n()
const active = computed(() => publishTaskActive(props.task))
const finishedAt = computed(() =>
  props.task.finished_at ? formatRunTimestamp(props.task.finished_at, true) : ''
)
</script>

<style scoped>
/* Hairline-separated section inside step card (eliminates nested card chrome) */
.authoring-publish-task {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.authoring-publish-task__head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-2) var(--nk-s-3);
  margin: 0;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink);
}

/* De-pilled status indicator preserving the .el-tag test hook */
.authoring-task-status.el-tag {
  display: inline-flex;
  align-items: center;
  height: auto;
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  white-space: nowrap;
  font: 500 var(--nk-fs-sm) / 1.35 var(--nk-font);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.authoring-task-status.el-tag :deep(.el-tag__content) {
  display: inline-flex;
  align-items: center;
  gap: 7px;
}

.authoring-task-status__dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
  background: currentColor;
}

.authoring-task-status--succeeded.el-tag {
  color: var(--nk-ok);
}

.authoring-task-status--failed.el-tag {
  color: var(--nk-danger);
}

.authoring-task-status--running.el-tag {
  color: var(--nk-warn);
}

.authoring-task-status--queued.el-tag {
  color: var(--nk-primary-ink);
}

.authoring-task-status--canceled.el-tag {
  color: var(--nk-ink-2);
}

.authoring-publish-task__time {
  font-variant-numeric: tabular-nums;
}

.authoring-publish-task__message {
  color: var(--nk-ink);
  font-weight: 400;
}

.authoring-publish-task__url {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-primary-ink);
  text-decoration: none;
  overflow-wrap: anywhere;
}

.authoring-publish-task__url:hover {
  text-decoration: underline;
}

.authoring-publish-task__cancel {
  margin-inline-start: auto;
}

.authoring-publish-task__summary {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  padding: 2px 0;
  cursor: pointer;
  list-style: none;
  font: var(--nk-type-note);
  font-weight: 500;
  color: var(--nk-ink-2);
  transition: color var(--nk-t-fast) var(--nk-ease);
}

.authoring-publish-task__summary::-webkit-details-marker {
  display: none;
}

/* The fold arrow: the registry's chev-down, pointing right while closed and down when open. */
.authoring-publish-task__summary > .fold-chev {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
  color: var(--nk-ink-3);
  transform: rotate(-90deg);
  transition: transform var(--nk-t-fast) var(--nk-ease), color var(--nk-t-fast) var(--nk-ease);
}

.authoring-publish-task__details[open] > .authoring-publish-task__summary > .fold-chev {
  transform: none;
  color: var(--nk-primary-ink);
}

.authoring-publish-task__summary:hover {
  color: var(--nk-primary-ink);
}

.authoring-publish-task__summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
  border-radius: var(--nk-r-ctl);
}

.authoring-publish-task__log {
  margin: var(--nk-s-2) 0 0;
  max-height: 260px;
  overflow: auto;
  padding: var(--nk-s-2) var(--nk-s-3);
  border: 1px solid var(--nk-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink-2);
  font: 400 var(--nk-fs-xs) / 1.7 var(--nk-font-mono);
  letter-spacing: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

@media (prefers-reduced-motion: reduce) {
  .authoring-publish-task__summary,
  .authoring-publish-task__summary > .fold-chev {
    transition: none;
  }
}
</style>
