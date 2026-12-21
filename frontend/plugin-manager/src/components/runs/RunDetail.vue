<template>
  <div class="run-detail-content" data-yui-guide-id="runs-detail-summary">
    <div class="run-summary">
      <div class="run-summary__identity">
        <h2>{{ run.entry_id }}</h2>
        <p class="run-summary__plugin">{{ run.plugin_id }}</p>
      </div>
      <RunStatusBadge :status="run.status" />
    </div>

    <div v-if="detail.error" class="detail-feedback" role="alert">
      <span class="detail-feedback__text">{{ t(detail.error) }}</span>
      <el-button size="small" @click="$emit('retry')">{{ t('runs.retry') }}</el-button>
    </div>

    <div v-if="!detail.loaded && !detail.error" class="detail-loading" role="status">
      <span>{{ t('runs.loadingDetail') }}</span>
      <i></i><i></i><i></i>
    </div>

    <dl v-if="detail.loaded" class="run-facts">
      <div>
        <dt>{{ t('runs.startedAt') }}</dt>
        <dd class="run-fact--num">{{ formatRunTimestamp(run.started_at) }}</dd>
      </div>
      <div>
        <dt>{{ t(active ? 'runs.elapsed' : 'runs.duration') }}</dt>
        <dd class="run-fact--num">{{ duration }}</dd>
      </div>
      <div v-if="run.finished_at">
        <dt>{{ t('runs.finishedAt') }}</dt>
        <dd class="run-fact--num">{{ formatRunTimestamp(run.finished_at) }}</dd>
      </div>
      <div v-if="run.stage">
        <dt>{{ t('runs.stage') }}</dt>
        <dd class="run-fact--mono">{{ run.stage }}</dd>
      </div>
    </dl>

    <details v-if="detail.loaded" class="run-metadata">
      <summary class="run-metadata__summary">
        <NekoIcon :icon="iconChevDown" class="run-metadata__caret" />
        <span class="nk-capbox">{{ t('runs.moreDetails') }}</span>
      </summary>
      <dl class="run-metadata__kv">
        <div>
          <dt>{{ t('runs.runId') }}</dt>
          <dd class="run-id">{{ run.run_id }}</dd>
        </div>
        <div>
          <dt>{{ t('runs.createdAt') }}</dt>
          <dd class="run-fact--num">{{ formatRunTimestamp(run.created_at) }}</dd>
        </div>
        <div v-if="run.message">
          <dt>{{ t('runs.message') }}</dt>
          <dd>{{ run.message }}</dd>
        </div>
      </dl>
    </details>

    <div v-if="detail.loaded && active" class="run-execution">
      <p v-if="run.status === 'cancel_requested'" class="run-execution__note">
        <span class="run-execution__dot run-execution__dot--warn" aria-hidden="true" />
        <span>{{ t('runs.cancelSuccess') }}</span>
      </p>
      <div v-else-if="progress !== null" class="run-progress">
        <span class="run-progress__label">{{ t('runs.progress') }}</span>
        <strong class="run-progress__value">{{ progress }}%</strong>
        <el-progress :percentage="progress" :show-text="false" :stroke-width="6" />
      </div>
      <p v-else class="run-execution__note">
        <span
          class="run-execution__dot"
          :class="run.status === 'queued' ? 'run-execution__dot--warn' : 'run-execution__dot--primary'"
          aria-hidden="true"
        />
        <span>{{ t(run.status === 'queued' ? 'runs.waitingForStart' : 'runs.progressUnknown') }}</span>
      </p>
    </div>

    <div v-if="cancelUncertain" class="detail-feedback" role="alert">
      <span class="detail-feedback__text">{{ t('runs.operationOutcomeUnknown') }}</span>
    </div>

    <section
      v-if="detail.loaded && (run.error || ['failed', 'timeout'].includes(run.status))"
      class="run-error"
      role="status"
    >
      <h3>{{ t(runStatusKey(run.status)) }}</h3>
      <p v-if="errorMessage">{{ errorMessage }}</p>
      <details v-if="run.error" class="run-error__details">
        <summary class="run-error__summary">
          <NekoIcon :icon="iconChevDown" class="run-metadata__caret" />
          <span class="nk-capbox">{{ t('runs.errorDetails') }}</span>
        </summary>
        <pre>{{ formattedError }}</pre>
      </details>
    </section>

    <RunOutput :items="outputs" :resource="output" @retry="$emit('retry-output')" />
  </div>
</template>

<script setup lang="ts">
import { iconChevDown } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useDocumentVisibility, useIntervalFn } from '@vueuse/core'
import type { RunRecord, ExportItem } from '@/api/runs'
import type { RunResourceState } from '@/composables/useRunWorkbench'
import {
  formatRunTimestamp,
  formatRunDuration,
  runDurationSeconds,
  runProgress,
  runStatusKey,
} from '@/utils/runDisplay'
import RunStatusBadge from './RunStatusBadge.vue'
import RunOutput from './RunOutput.vue'

const props = defineProps<{
  run: RunRecord
  outputs: ExportItem[]
  detail: RunResourceState
  output: RunResourceState
  cancelUncertain: boolean
  visible?: boolean
}>()
defineEmits<{ retry: []; 'retry-output': [] }>()
const { t, locale } = useI18n()
const now = ref(Date.now() / 1000)
const active = computed(() => ['running', 'queued', 'cancel_requested'].includes(props.run.status))
const visibility = useDocumentVisibility()
const { pause, resume } = useIntervalFn(
  () => {
    now.value = Date.now() / 1000
  },
  1000,
  { immediate: false }
)
watch(
  () => [props.run.run_id, props.run.status, props.run.started_at, props.visible, visibility.value],
  () => {
    pause()
    now.value = Date.now() / 1000
    if (
      active.value &&
      props.run.started_at &&
      props.visible !== false &&
      visibility.value === 'visible'
    )
      resume()
  },
  { immediate: true }
)
const duration = computed(() =>
  formatRunDuration(runDurationSeconds(props.run, now.value), locale.value)
)
const progress = computed(() => runProgress(props.run.progress))
const errorMessage = computed(() =>
  typeof props.run.error === 'object' ? props.run.error?.message : props.run.error
)
const formattedError = computed(() =>
  typeof props.run.error === 'string' ? props.run.error : JSON.stringify(props.run.error, null, 2)
)
</script>

<style scoped>
.run-detail-content {
  min-width: 0;
}

.run-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--nk-s-2) var(--nk-s-3);
}

.run-summary__identity {
  min-width: 0;
  flex: 1 1 12rem;
}

.run-summary h2 {
  margin: 0;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-lg);
  font-weight: 500;
  line-height: 1.35;
  letter-spacing: 0;
  color: var(--nk-ink);
  overflow-wrap: anywhere;
  -webkit-user-select: text;
  user-select: text;
}

.run-summary__plugin {
  margin: var(--nk-s-1) 0 0;
  color: var(--nk-ink-2);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  line-height: 1.4;
  overflow-wrap: anywhere;
  -webkit-user-select: text;
  user-select: text;
}

.run-summary :deep(.run-status) {
  flex-shrink: 0;
  padding: 4px 10px;
  border-radius: var(--run-radius);
  background: color-mix(in srgb, var(--run-status-color) 11%, transparent);
}

/* ── Hairline-framed key facts strip ── */
.run-facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(132px, 1fr));
  gap: var(--nk-s-3) var(--nk-s-4);
  padding: var(--nk-s-3) 0;
  margin: var(--nk-s-3) 0 0;
  border-top: 1px solid var(--nk-line);
  border-bottom: 1px solid var(--nk-line);
}

.run-facts > div {
  min-width: 0;
}

.run-facts dt {
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  margin-bottom: 2px;
}

.run-facts dd {
  margin: 0;
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  overflow-wrap: anywhere;
  font-variant-numeric: tabular-nums;
  -webkit-user-select: text;
  user-select: text;
}

.run-fact--num {
  font-family: var(--nk-font-num);
  letter-spacing: 0;
}

.run-fact--mono {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
}

.run-id {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  user-select: text;
}

/* ── Progressive disclosure metadata (.nk-kv cadence) ── */
.run-metadata {
  margin-top: var(--nk-s-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.run-metadata__summary,
.run-error__summary {
  list-style: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  width: fit-content;
  padding: 4px var(--nk-s-2) 4px 2px;
  border-radius: var(--nk-r-mark);
  color: var(--nk-ink-2);
  transition:
    background-color var(--nk-t-fast) var(--nk-ease),
    color var(--nk-t-fast) var(--nk-ease);
}

.run-metadata__summary::-webkit-details-marker,
.run-error__summary::-webkit-details-marker {
  display: none;
}

.run-metadata__summary:hover,
.run-error__summary:hover {
  background: var(--nk-primary-soft);
  color: var(--nk-ink);
}

.run-metadata__summary:focus-visible,
.run-error__summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
}

.run-metadata__caret {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
  transform: rotate(-90deg);
  transition: transform var(--nk-t-fast) var(--nk-ease);
}

.run-metadata[open] > .run-metadata__summary .run-metadata__caret,
.run-error__details[open] > .run-error__summary .run-metadata__caret {
  transform: rotate(0deg);
}

.run-metadata__kv {
  margin: var(--nk-s-2) 0 0;
  padding: 0;
  border-top: 1px solid color-mix(in srgb, var(--nk-line) 55%, transparent);
}

.run-metadata__kv > div {
  display: grid;
  grid-template-columns: minmax(88px, 132px) minmax(0, 1fr);
  gap: var(--nk-s-3);
  align-items: baseline;
  padding: var(--nk-s-2) 0;
  border-bottom: 1px solid color-mix(in srgb, var(--nk-line) 55%, transparent);
  min-width: 0;
}

.run-metadata__kv dt {
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  margin: 0;
}

.run-metadata__kv dd {
  margin: 0;
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
  overflow-wrap: anywhere;
  font-variant-numeric: tabular-nums;
  -webkit-user-select: text;
  user-select: text;
}

/* ── Active execution / progress bar ── */
.run-execution {
  margin-top: var(--nk-s-3);
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

.run-execution__note {
  margin: 0;
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
}

.run-execution__dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--nk-ink-3);
}

.run-execution__dot--primary {
  background: var(--nk-primary);
}

.run-execution__dot--warn {
  background: var(--nk-warn);
}

.run-progress {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: baseline;
  gap: var(--nk-s-2) var(--nk-s-3);
}

.run-progress__label {
  color: var(--nk-ink-2);
}

.run-progress__value {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-md);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink);
}

.run-progress :deep(.el-progress) {
  grid-column: 1 / -1;
}

.run-progress :deep(.el-progress-bar__outer) {
  background: var(--nk-groove);
}

.run-progress :deep(.el-progress-bar__inner) {
  background: var(--nk-lit);
}

/* ── Error callout (left-accent rail, no red wash) ── */
.run-error {
  margin-top: var(--nk-s-4);
  padding: var(--nk-s-3) var(--nk-s-4);
  border: 1px solid var(--nk-card-edge);
  border-inline-start: 3px solid var(--nk-danger);
  border-radius: var(--run-radius);
  background: var(--nk-surface-2);
}

.run-error h3 {
  margin: 0 0 6px;
  color: var(--nk-danger);
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
}

.run-error p {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  overflow-wrap: anywhere;
  -webkit-user-select: text;
  user-select: text;
}

.run-error__details {
  margin-top: var(--nk-s-2);
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}

.run-error pre {
  margin: var(--nk-s-2) 0 0;
  padding: var(--nk-s-3);
  border-radius: var(--nk-r-row);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  line-height: 1.6;
  letter-spacing: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.detail-feedback {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-2) var(--nk-s-3);
  margin-top: var(--nk-s-4);
  padding: var(--nk-s-2) var(--nk-s-3);
  border: 1px solid var(--nk-card-edge);
  border-inline-start: 3px solid var(--nk-warn);
  border-radius: var(--run-radius);
  background: var(--nk-surface-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

.detail-feedback__text {
  color: var(--nk-warn);
  font-weight: 500;
}

.detail-loading {
  padding: var(--nk-s-5) 0;
  display: grid;
  gap: var(--nk-s-3);
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

.detail-loading i {
  display: block;
  width: 80%;
  height: 10px;
  background: color-mix(in srgb, var(--nk-line) 55%, transparent);
  border-radius: var(--nk-r-pill);
}

.detail-loading i:last-child {
  width: 58%;
}

@container run-workbench (max-width: 440px) {
  .run-metadata__kv > div {
    grid-template-columns: minmax(0, 1fr);
    gap: 2px;
  }
}

@container run-workbench (max-width: 380px) {
  .run-facts {
    grid-template-columns: minmax(0, 1fr);
    gap: var(--nk-s-2);
  }
  .run-facts > div {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    gap: 4px var(--nk-s-3);
  }
  .run-facts dt {
    margin-bottom: 0;
  }
  .run-facts dd {
    text-align: end;
  }
}

@media (prefers-reduced-motion: reduce) {
  .run-metadata__summary,
  .run-error__summary,
  .run-metadata__caret {
    transition: none;
  }
}
</style>
