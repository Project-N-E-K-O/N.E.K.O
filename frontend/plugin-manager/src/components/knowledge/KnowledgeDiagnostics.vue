<template>
  <div class="diagnostics-view">
    <!-- Primary diagnostics card: Recent queries with integrated filter header & de-pilled status column -->
    <section class="diag-card nk-card">
      <header class="toolbar diag-toolbar">
        <div class="diag-heading">
          <h3 class="diag-title">
            <span class="nk-capbox">{{ t('knowledge.recentQueries') }}</span>
          </h3>
          <span class="diag-count kn-num">{{ visibleQueries.length }}</span>
        </div>

        <div class="diag-controls">
          <el-checkbox v-model="showMisses" data-testid="knowledge-show-misses">
            {{ t('knowledge.showMisses') }}
          </el-checkbox>
          <span v-if="!showMisses && hiddenMissCount > 0" class="toolbar__hint">
            {{ t('knowledge.hiddenMisses', { count: hiddenMissCount }) }}
          </span>
        </div>
      </header>

      <div class="table-shell">
        <el-table
          class="diagnostics-table"
          :data="visibleQueries"
          v-loading="diagnosticsLoading"
          :empty-text="t('knowledge.noQueries')"
        >
          <el-table-column :label="t('knowledge.time')" width="118">
            <template #default="scope">
              <time class="diagnostic-time" :datetime="scope.row.timestamp">
                <span class="diagnostic-time__date kn-num">{{ formatDate(scope.row.timestamp) }}</span>
                <span class="diagnostic-time__clock kn-num">{{ formatClock(scope.row.timestamp) }}</span>
              </time>
            </template>
          </el-table-column>
          <el-table-column :label="t('knowledge.result')" width="112">
            <template #default="scope">
              <span
                class="result-tag"
                :class="`result-tag--${diagnosticResultTagType(scope.row.result)}`"
                :data-result="scope.row.result"
              >
                <span
                  class="kn-status-dot"
                  :class="`kn-status-dot--${resultDotTone(scope.row.result)}`"
                  aria-hidden="true"
                />
                <span class="nk-capbox">{{ queryResultLabel(scope.row.result) }}</span>
              </span>
            </template>
          </el-table-column>
          <el-table-column :label="t('knowledge.matchedTitle')" min-width="200" show-overflow-tooltip>
            <template #default="scope">
              <span :class="scope.row.entry_title ? 'matched-title' : 'is-empty'">
                {{ scope.row.entry_title || EMPTY_MARK }}
              </span>
            </template>
          </el-table-column>
          <el-table-column :label="t('knowledge.queryMode')" width="96">
            <template #default="scope">{{ queryModeLabel(scope.row.mode) }}</template>
          </el-table-column>
          <el-table-column :label="t('knowledge.retrievalMode')" :width="headRoom(t('knowledge.retrievalMode'), headRoom(t('knowledge.retrievalHybrid'), 98) + 6)">
            <template #default="scope">
              <span :class="{ 'kn-mono': scope.row.retrieval_mode === 'bm25' }">
                {{ retrievalModeLabel(scope.row.retrieval_mode) }}
              </span>
            </template>
          </el-table-column>
          <el-table-column :label="t('knowledge.hits')" :width="headRoom(t('knowledge.hits'), 70)" align="right">
            <template #default="scope">
              <span class="kn-num">{{ scope.row.hits ?? 0 }}</span>
            </template>
          </el-table-column>
          <el-table-column :label="t('knowledge.elapsedMs')" :width="headRoom(t('knowledge.elapsedMs'), 96)" align="right">
            <template #default="scope">
              <span class="kn-num">{{ scope.row.elapsed_ms ?? 0 }}</span>
            </template>
          </el-table-column>
          <el-table-column :label="t('knowledge.errorType')" min-width="136" show-overflow-tooltip>
            <template #default="scope">
              <code v-if="scope.row.error_type" class="kn-mono error-code">{{ scope.row.error_type }}</code>
              <span v-else class="is-empty">{{ EMPTY_MARK }}</span>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </section>

    <!-- Progressive disclosure (<details>) for lower-frequency index batch telemetry -->
    <details class="diag-batches nk-card" :open="hasFailedBatch">
      <summary class="diag-batches__summary">
        <span class="diag-batches__left">
          <NekoIcon :icon="iconChevDown" class="diag-batches__caret" />
          <span class="diag-title nk-capbox">{{ t('knowledge.indexBatches') }}</span>
          <span class="diag-count kn-num">{{ indexBatches.length }}</span>
        </span>
        <span class="diag-batches__meta">
          <code v-if="latestBatchModel" class="kn-mono diag-batches__model" :title="latestBatchModel">
            {{ latestBatchModel }}
          </code>
          <template v-if="latestBatchModel && latestBatchFailed > 0">
            <span class="kn-sep" aria-hidden="true">·</span>
          </template>
          <span v-if="latestBatchFailed > 0" class="diag-batches__failed kn-num">
            <span class="kn-status-dot kn-status-dot--warn" aria-hidden="true" />
            <span class="nk-capbox">{{ t('knowledge.chunksFailed', { count: latestBatchFailed }) }}</span>
          </span>
        </span>
      </summary>

      <div class="diag-batches__body">
        <div class="table-shell">
          <el-table :data="indexBatches" size="small" :empty-text="t('knowledge.noBatches')">
            <el-table-column :label="t('knowledge.time')" width="166">
              <template #default="scope">
                <span class="kn-num">{{ formatDate(scope.row.timestamp) }} {{ formatClock(scope.row.timestamp) }}</span>
              </template>
            </el-table-column>
            <el-table-column :label="t('knowledge.embeddingModel')" min-width="180" show-overflow-tooltip>
              <template #default="scope">
                <code v-if="scope.row.model_id" class="kn-mono">{{ scope.row.model_id }}</code>
                <span v-else class="is-empty">{{ EMPTY_MARK }}</span>
              </template>
            </el-table-column>
            <el-table-column :label="t('knowledge.batchSelected')" :width="headRoom(t('knowledge.batchSelected'), 84)" align="right">
              <template #default="scope">
                <span class="kn-num">{{ scope.row.selected }}</span>
              </template>
            </el-table-column>
            <el-table-column :label="t('knowledge.batchStored')" :width="headRoom(t('knowledge.batchStored'), 84)" align="right">
              <template #default="scope">
                <span class="kn-num">{{ scope.row.stored }}</span>
              </template>
            </el-table-column>
            <el-table-column :label="t('knowledge.batchFailed')" :width="headRoom(t('knowledge.batchFailed'), 84)" align="right">
              <template #default="scope">
                <span class="kn-num" :class="{ 'text-warning': scope.row.failed > 0 }">{{ scope.row.failed }}</span>
              </template>
            </el-table-column>
            <el-table-column :label="t('knowledge.elapsedMs')" :width="headRoom(t('knowledge.elapsedMs'), 96)" align="right">
              <template #default="scope">
                <span class="kn-num">{{ scope.row.elapsed_ms }}</span>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </div>
    </details>
  </div>
</template>

<script setup lang="ts">
import { iconChevDown } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
/** Diagnostics filtering is local presentation; the page owns fetch ordering. */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import dayjs from 'dayjs'
import type { KnowledgeDiagnosticQuery, KnowledgeIndexBatch } from '@/api/knowledge'
import { diagnosticResultTagType, visibleDiagnosticQueries } from '@/utils/knowledgeDisplay'

const props = defineProps<{
  queries: KnowledgeDiagnosticQuery[]
  indexBatches: KnowledgeIndexBatch[]
  diagnosticsLoading: boolean
}>()
const { t } = useI18n()
const showMisses = ref(false)
const EMPTY_MARK = '—'
const visibleQueries = computed(() => visibleDiagnosticQueries(props.queries, showMisses.value))
const hiddenMissCount = computed(() => props.queries.length - visibleQueries.value.length)
// Backend returns index_batches newest-first; surface the latest batch status in the summary.
const latestBatchFailed = computed(() =>
  Math.max(0, Number(props.indexBatches[0]?.failed) || 0),
)
const hasFailedBatch = computed(() => latestBatchFailed.value > 0)
const latestBatchModel = computed(() =>
  props.indexBatches.find((batch) => Boolean(batch.model_id))?.model_id ?? '',
)

/**
 * A column of numbers as wide as its heading needs to stay on one line, in any language: `least`, or about
 * 13px a CJK character and 7.2px any other at the heading's 12px, and the cell's padding.
 */
function headRoom(label: string, least: number): number {
  const words = Array.from(label).reduce((sum, char) => sum + (char > '\u1100' ? 13 : 7.2), 0)
  return Math.max(least, Math.ceil(words) + 26)
}

function resultDotTone(result: string): 'ok' | 'warn' | 'danger' | 'off' {
  const type = diagnosticResultTagType(result)
  if (type === 'success') return 'ok'
  if (type === 'warning') return 'warn'
  if (type === 'danger') return 'danger'
  return 'off'
}

function queryResultLabel(result: string): string {
  const keys: Record<string, string> = {
    matched: 'knowledge.resultMatched',
    miss: 'knowledge.resultMiss',
    timeout: 'knowledge.resultTimeout',
    busy: 'knowledge.resultBusy',
    error: 'knowledge.resultError',
    disabled: 'knowledge.resultDisabled',
    unavailable: 'knowledge.resultUnavailable',
  }
  return keys[result] ? t(keys[result]) : String(result || EMPTY_MARK)
}

function queryModeLabel(mode: string): string {
  if (mode === 'lookup') return t('knowledge.modeLookup')
  if (mode === 'sample') return t('knowledge.modeSample')
  if (mode === 'passive') return t('knowledge.autoContext')
  return mode || EMPTY_MARK
}

function retrievalModeLabel(mode: string): string {
  if (mode === 'bm25') return 'BM25'
  if (mode === 'hybrid') return t('knowledge.retrievalHybrid')
  if (mode === 'sample') return t('knowledge.modeSample')
  return EMPTY_MARK
}

function formatDate(value: unknown): string {
  const parsed = dayjs(String(value ?? ''))
  return parsed.isValid() ? parsed.format('YYYY-MM-DD') : EMPTY_MARK
}

function formatClock(value: unknown): string {
  const parsed = dayjs(String(value ?? ''))
  return parsed.isValid() ? parsed.format('HH:mm:ss') : ''
}
</script>

<!-- Scope shared table chrome to this component, never to unrelated pages. -->
<style scoped src="./knowledgeTables.css"></style>

<style scoped>
.diagnostics-view {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
  min-width: 0;
}

.diag-card {
  overflow: hidden;
  min-width: 0;
}

.diag-toolbar {
  justify-content: space-between;
  padding: var(--nk-s-4) var(--nk-s-5);
  border-bottom: 1px solid var(--nk-line);
}

.diag-heading {
  display: inline-flex;
  align-items: baseline;
  gap: var(--nk-s-2);
}

.diag-title {
  margin: 0;
  color: var(--nk-ink);
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
}

.diag-count {
  color: var(--nk-ink-3);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
}

.diag-controls {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-3);
}

.matched-title {
  color: var(--nk-ink);
  font-weight: 500;
}

.error-code {
  color: var(--nk-danger);
  font-size: var(--nk-fs-xs);
}

.text-warning {
  color: var(--nk-warn);
  font-weight: 500;
}

.diagnostic-time {
  display: inline-flex;
  flex-direction: column;
  gap: 2px;
  line-height: 1.2;
  white-space: nowrap;
}

.diagnostic-time__date {
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
}

.diagnostic-time__clock {
  color: var(--nk-ink-3);
  font-size: var(--nk-fs-xs);
}

/* De-pilled inline result indicator (preserves .result-tag[data-result] contract) */
.result-tag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  letter-spacing: var(--nk-type-note-track);
  white-space: nowrap;
}

.result-tag .kn-status-dot {
  width: 7px;
  height: 7px;
}

.result-tag--success {
  color: var(--nk-ok);
}

.result-tag--warning {
  color: var(--nk-warn);
}

.result-tag--danger {
  color: var(--nk-danger);
}

.result-tag--info,
.result-tag--primary {
  color: var(--nk-ink-2);
}

.is-empty {
  color: var(--nk-ink-3);
}

/* ── Progressive disclosure card for index batches (<details>) ── */
.diag-batches {
  overflow: hidden;
  min-width: 0;
}

.diag-batches__summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-2) var(--nk-s-4);
  padding: var(--nk-s-4) var(--nk-s-5);
  cursor: pointer;
  list-style: none;
  user-select: none;
  transition: background-color var(--nk-t-fast) var(--nk-ease);
}

.diag-batches__summary::-webkit-details-marker {
  display: none;
}

.diag-batches__summary:hover {
  background: var(--nk-primary-soft);
}

.diag-batches__summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: -2px;
  border-radius: var(--nk-r-card);
}

.diag-batches__left {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  min-width: 0;
}

/* The fold arrow: the registry's chev-down, pointing right while closed and down when open. */
.diag-batches__caret {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
  color: var(--nk-ink-2);
  transform: rotate(-90deg);
  transition: transform var(--nk-t-base) var(--nk-ease);
}

.diag-batches[open] .diag-batches__caret {
  transform: none;
}

.diag-batches__meta {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
  max-width: 100%;
}

.diag-batches__model {
  max-width: 280px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
}

.diag-batches__failed {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--nk-warn);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
}

.diag-batches__failed .kn-status-dot {
  width: 6px;
  height: 6px;
}

.diag-batches::details-content {
  opacity: 0;
  transition:
    opacity var(--nk-t-base) var(--nk-ease),
    content-visibility var(--nk-t-base) allow-discrete;
}

.diag-batches[open]::details-content {
  opacity: 1;
}

.diag-batches__body {
  border-top: 1px solid var(--nk-line);
}

@media (max-width: 640px) {
  .diag-toolbar,
  .diag-batches__summary {
    padding: var(--nk-s-3) var(--nk-s-4);
  }
}

@media (prefers-reduced-motion: reduce) {
  .diag-batches__summary,
  .diag-batches__caret,
  .diag-batches::details-content {
    transition: none;
  }
}
</style>
