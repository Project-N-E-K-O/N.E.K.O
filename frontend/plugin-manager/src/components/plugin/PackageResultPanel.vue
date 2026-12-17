<template>
  <el-dialog
    :model-value="visible"
    width="min(1180px, 92vw)"
    top="6vh"
    destroy-on-close
    append-to-body
    class="package-result-dialog"
    @update:model-value="$emit('update:visible', $event)"
  >
    <template #header>
      <div class="dialog-header">
        <div>
          <div class="dialog-title">{{ t('package.dialog.title') }}</div>
          <div class="dialog-subtitle">
            {{ t('package.dialog.subtitle', { count: resultHistory.length }) }}
          </div>
        </div>
      </div>
    </template>

    <div v-if="resultHistory.length === 0" class="dialog-empty">
      <el-empty :description="t('package.empty')" />
    </div>

    <div v-else class="dialog-layout">
      <aside class="history-pane">
        <button
          v-for="record in resultHistory"
          :key="record.id"
          type="button"
          class="history-item"
          :class="{ 'history-item--active': record.id === activeResultId }"
          @click="$emit('select', record.id)"
        >
          <div class="history-item__top">
            <el-tag size="small" effect="dark" type="info">{{ kindLabel(record.kind) }}</el-tag>
            <span class="history-item__time">{{ record.createdAt }}</span>
          </div>
          <div class="history-item__summary">
            {{ record.summaryHighlights[0]?.value || record.summaryWarnings[0] || t('package.viewDetail') }}
          </div>
        </button>
      </aside>

      <section class="detail-pane">
        <template v-if="activeResultRecord">
          <div class="detail-header">
            <div>
              <div class="detail-title">{{ t('package.detail.title') }}</div>
              <div class="detail-meta">{{ activeResultRecord.createdAt }}</div>
            </div>
            <el-tag type="primary" effect="plain">{{ kindLabel(activeResultRecord.kind) }}</el-tag>
          </div>

          <div v-if="activeResultRecord.summaryMetrics.length > 0" class="summary-grid">
            <div
              v-for="metric in activeResultRecord.summaryMetrics"
              :key="metric.label"
              class="summary-metric"
            >
              <div class="summary-metric__label">{{ metric.label }}</div>
              <div class="summary-metric__value">{{ metric.value }}</div>
            </div>
          </div>

          <div v-if="activeResultRecord.inspectResult" class="inspect-panel">
            <el-descriptions :column="2" border class="inspect-summary">
              <el-descriptions-item :label="t('package.detail.field.packageId')">{{ activeResultRecord.inspectResult.package_id }}</el-descriptions-item>
              <el-descriptions-item :label="t('package.detail.field.kind')">{{ activeResultRecord.inspectResult.package_type }}</el-descriptions-item>
              <el-descriptions-item :label="t('package.detail.field.version')">{{ activeResultRecord.inspectResult.version || '-' }}</el-descriptions-item>
              <el-descriptions-item :label="t('package.detail.field.schema')">{{ activeResultRecord.inspectResult.schema_version || '-' }}</el-descriptions-item>
              <el-descriptions-item :label="t('package.detail.field.hashCheck')">
                <el-tag
                  :type="activeResultRecord.inspectResult.payload_hash_verified === true ? 'success' : activeResultRecord.inspectResult.payload_hash_verified === false ? 'danger' : 'info'"
                >
                  {{
                    activeResultRecord.inspectResult.payload_hash_verified === null
                      ? t('package.hash.notVerified')
                      : activeResultRecord.inspectResult.payload_hash_verified
                        ? t('package.hash.passed')
                        : t('package.hash.failed')
                  }}
                </el-tag>
              </el-descriptions-item>
              <el-descriptions-item :label="t('package.detail.field.profiles')">
                {{ activeResultRecord.inspectResult.profile_names.join(', ') || '-' }}
              </el-descriptions-item>
            </el-descriptions>
          </div>

          <div v-if="activeResultRecord.summaryHighlights.length > 0" class="summary-section">
            <div
              v-for="item in activeResultRecord.summaryHighlights"
              :key="`${item.label}-${item.value}`"
              class="summary-row"
            >
              <span class="summary-row__label">{{ item.label }}</span>
              <span class="summary-row__value">{{ item.value }}</span>
            </div>
          </div>

          <div v-if="activeResultRecord.summaryListItems.length > 0" class="summary-section">
            <div class="summary-section__title">{{ t('package.detail.list') }}</div>
            <div class="summary-chip-list">
              <el-tag
                v-for="item in activeResultRecord.summaryListItems"
                :key="item"
                effect="plain"
                class="summary-chip"
              >
                {{ item }}
              </el-tag>
            </div>
          </div>

          <div v-if="activeResultRecord.summaryWarnings.length > 0" class="summary-section">
            <div class="summary-section__title">{{ t('package.detail.warning') }}</div>
            <div class="summary-warning-list">
              <div
                v-for="warning in activeResultRecord.summaryWarnings"
                :key="warning"
                class="summary-warning"
              >
                {{ warning }}
              </div>
            </div>
          </div>

          <div class="summary-section">
            <div class="summary-section__title">{{ t('package.detail.rawJson') }}</div>
            <pre class="result-block">{{ activeResultRecord.resultText }}</pre>
          </div>
        </template>
      </section>
    </div>
  </el-dialog>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import type { PackageResultRecord } from '@/composables/usePackageManager'

defineProps<{
  visible: boolean
  resultHistory: PackageResultRecord[]
  activeResultId: string
  activeResultRecord: PackageResultRecord | null
}>()

defineEmits<{
  'update:visible': [value: boolean]
  select: [recordId: string]
}>()

const { t } = useI18n()

/**
 * Map a ``PackageResultRecord.kind`` enum value to its localized label.
 *
 * Bug 1.7 (PR #1480 review-fix): the previous implementation rendered
 * ``record.kind`` directly, exposing the raw enum literal (e.g.
 * ``"build"``) to non-zh-CN users. We translate via ``package.kind.*``
 * keys; the ``t(key, default)`` second argument falls back to the raw
 * kind string so that:
 *   - any future enum addition (e.g. ``"publish"``) doesn't render an
 *     empty string until a translator catches up;
 *   - test fixtures that stub the i18n layer continue to work without
 *     needing every key registered.
 *
 * The set of known kinds is kept in sync with
 * ``usePackageManager.ts::PackageResultKind``. Adding a new kind
 * requires extending both this function and every locale's
 * ``package.kind.*`` block.
 */
function kindLabel(kind: PackageResultRecord['kind']): string {
  return t(`package.kind.${kind}`, kind)
}
</script>

<style scoped>
.dialog-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.dialog-title {
  font: var(--nk-type-page-title);
  letter-spacing: var(--nk-type-page-title-track);
  color: var(--nk-ink);
}

.dialog-subtitle {
  margin-top: 6px;
  font-size: var(--nk-fs-sm);
  color: var(--nk-ink-2);
}

.dialog-empty {
  padding: var(--nk-s-6) 0 var(--nk-s-2);
}

.dialog-layout {
  display: grid;
  grid-template-columns: 300px minmax(0, 1fr);
  gap: var(--nk-s-5);
  min-height: 60vh;
}

.history-pane {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-right: 10px;
  max-height: 72vh;
  overflow: auto;
}

.history-item {
  width: 100%;
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-ctl);
  padding: 14px;
  background: var(--nk-card);
  text-align: left;
  cursor: pointer;
  transition:
    border-color var(--nk-t-base) var(--nk-ease),
    background-color var(--nk-t-base) var(--nk-ease),
    box-shadow var(--nk-t-base) var(--nk-ease),
    filter var(--nk-t-base) var(--nk-ease);
}

.history-item:hover {
  border-color: var(--nk-primary);
  filter: var(--nk-hover);
  box-shadow: var(--nk-hover-ring);
}

.history-item--active {
  border-color: var(--nk-primary);
  background: var(--nk-primary-soft);
  box-shadow: var(--nk-lit-glow);
}

.history-item__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.history-item__time {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink-2);
}

.history-item__summary {
  margin-top: 10px;
  font-size: var(--nk-fs-sm);
  line-height: 1.5;
  color: var(--nk-ink);
  word-break: break-word;
}

.detail-pane {
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-card);
  padding: var(--nk-s-5);
  background: var(--nk-card);
  box-shadow: var(--nk-card-shadow);
  max-height: 72vh;
  overflow: auto;
}

.detail-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--nk-s-3);
  margin-bottom: 18px;
}

.detail-title {
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-ink);
}

.detail-meta {
  margin-top: 6px;
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-size: var(--nk-fs-sm);
  color: var(--nk-ink-2);
}

.inspect-summary {
  width: 100%;
  margin-bottom: var(--nk-s-4);
}

.summary-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--nk-s-3);
  margin-bottom: var(--nk-s-4);
}

.summary-metric {
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-ctl);
  padding: var(--nk-s-3) 14px;
  background: var(--nk-surface-sunken);
}

.summary-metric__label {
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink-2);
}

.summary-metric__value {
  margin-top: 6px;
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-size: var(--nk-fs-xl);
  font-weight: 500;
  color: var(--nk-ink);
}

.summary-section {
  margin-bottom: var(--nk-s-4);
}

.summary-section__title {
  margin-bottom: var(--nk-s-2);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: var(--nk-ink-2);
}

.summary-row {
  display: flex;
  gap: 10px;
  padding: var(--nk-s-2) 0;
  border-bottom: 1px dashed var(--nk-line);
}

.summary-row:last-child {
  border-bottom: none;
}

.summary-row__label {
  flex-shrink: 0;
  width: 88px;
  font-size: var(--nk-fs-sm);
  color: var(--nk-ink-2);
}

.summary-row__value {
  min-width: 0;
  font-size: var(--nk-fs-sm);
  color: var(--nk-ink);
  word-break: break-all;
}

.summary-chip-list {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
}

.summary-chip {
  max-width: 100%;
}

.summary-warning-list {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
}

.summary-warning {
  border: 1px solid var(--nk-card-edge);
  border-left: 3px solid var(--nk-warn);
  background: var(--nk-card);
  border-radius: var(--nk-r-ctl);
  padding: 10px var(--nk-s-3);
  font-size: var(--nk-fs-sm);
  color: var(--nk-ink-2);
  -webkit-user-select: text;
  user-select: text;
}

.result-block {
  margin: 0;
  padding: 14px;
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink);
  overflow: auto;
  max-height: 360px;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  line-height: 1.55;
}

@media (max-width: 980px) {
  .dialog-layout {
    grid-template-columns: 1fr;
  }

  .history-pane,
  .detail-pane {
    max-height: none;
  }

  .summary-grid {
    grid-template-columns: 1fr;
  }
}

@media (prefers-reduced-motion: reduce) {
  .history-item {
    transition: none;
  }
}
</style>
