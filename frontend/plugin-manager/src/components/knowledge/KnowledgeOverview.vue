<template>
  <div v-loading="loading && !status" class="overview">
    <template v-if="status">
      <!-- Primary control strip: global toggle + inline pure-typographic service status (no duplicate title, no pill tags) -->
      <section class="control-card nk-card">
        <div class="global-switch">
          <div class="global-switch__copy">
            <div class="global-switch__head">
              <h2 class="global-switch__title">
                <span class="nk-capbox">{{ t('knowledge.globalSwitch') }}</span>
              </h2>
              <div class="state-meta">
                <span
                  class="state-meta__item"
                  :class="`state-meta__item--${serviceStateTone}`"
                  data-testid="knowledge-state"
                >
                  <span class="status-dot" :class="`status-dot--${serviceStateTone}`" aria-hidden="true" />
                  <span class="nk-capbox">{{ serviceStateLabel }}</span>
                </span>
                <span class="meta-sep" aria-hidden="true">·</span>
                <span class="state-meta__item state-meta__tool">
                  <span
                    class="status-dot"
                    :class="status.tool_available ? 'status-dot--ok' : 'status-dot--off'"
                    aria-hidden="true"
                  />
                  <span class="nk-capbox">
                    {{ status.tool_available ? t('knowledge.toolOffered') : t('knowledge.toolNotOffered') }}
                  </span>
                </span>
              </div>
            </div>
            <p class="global-switch__hint">{{ t('knowledge.globalSwitchHint') }}</p>
          </div>
          <el-switch
            :model-value="status.enabled === true"
            :loading="savingEnabled"
            :disabled="status.state !== 'ready'"
            :aria-label="t('knowledge.globalSwitch')"
            data-testid="knowledge-global-switch"
            @change="emit('enabled', Boolean($event))"
          />
        </div>
      </section>

      <!-- Contextual state notices: 3px left accent + static dot, no full-bleed tinted boxes -->
      <div
        v-if="status.state === 'starting'"
        class="overview-notice nk-accent-card"
        role="status"
      >
        <span class="status-dot status-dot--primary" aria-hidden="true" />
        <div class="overview-notice__body">
          <strong class="overview-notice__title">{{ t('knowledge.startingHint') }}</strong>
        </div>
      </div>

      <div
        v-else-if="status.state === 'unavailable'"
        class="overview-notice nk-accent-card nk-accent-card--danger"
        role="alert"
      >
        <span class="status-dot status-dot--danger" aria-hidden="true" />
        <div class="overview-notice__body">
          <strong class="overview-notice__title">{{ t('knowledge.unavailableHint') }}</strong>
          <p v-if="statusErrorMessage" class="overview-notice__detail">{{ statusErrorMessage }}</p>
        </div>
      </div>

      <div
        v-if="brokenPackIds.length"
        class="overview-notice nk-accent-card nk-accent-card--warn"
        role="alert"
      >
        <span class="status-dot status-dot--warn" aria-hidden="true" />
        <div class="overview-notice__body">
          <strong class="overview-notice__title">{{ t('knowledge.brokenPacksTitle') }}</strong>
          <p class="overview-notice__detail">
            {{ t('knowledge.brokenPacksHint', { packs: brokenPackIds.join(', ') }) }}
          </p>
        </div>
      </div>

      <template v-if="status.state === 'ready'">
        <!-- Unified 3-column hairline KPI strip (Dashboard.vue rhythm) -->
        <dl class="stats-strip nk-card">
          <div class="stat-cell">
            <dt class="stat-cell__label">
              <span class="status-dot status-dot--primary" aria-hidden="true" />
              <span class="nk-capbox">{{ t('knowledge.entries') }}</span>
            </dt>
            <dd class="stat-cell__value">{{ status.entries ?? 0 }}</dd>
          </div>
          <div class="stat-cell">
            <dt class="stat-cell__label">
              <span class="nk-capbox">{{ t('knowledge.packs') }}</span>
            </dt>
            <dd class="stat-cell__value">{{ status.packs ?? 0 }}</dd>
          </div>
          <div
            class="stat-cell"
            :class="{
              'is-muted': (status.disabled_entries ?? 0) === 0,
              'is-warn': (status.disabled_entries ?? 0) > 0,
            }"
          >
            <dt class="stat-cell__label">
              <span
                v-if="(status.disabled_entries ?? 0) > 0"
                class="status-dot status-dot--warn"
                aria-hidden="true"
              />
              <span class="nk-capbox">{{ t('knowledge.disabledEntries') }}</span>
            </dt>
            <dd class="stat-cell__value">{{ status.disabled_entries ?? 0 }}</dd>
          </div>
        </dl>

        <!-- Two-column workspace: Vector index + Material split | Source distribution -->
        <div class="overview-grid">
          <section class="overview-panel nk-card">
            <div class="panel-block">
              <header class="panel-block__head">
                <h3 class="panel__title">
                  <span class="nk-capbox">{{ t('knowledge.vectorIndex') }}</span>
                </h3>
                <span class="state-meta__item" :class="`state-meta__item--${embeddingTone}`">
                  <span class="status-dot" :class="`status-dot--${embeddingTone}`" aria-hidden="true" />
                  <span class="nk-capbox">{{ embeddingStateLabel }}</span>
                </span>
              </header>

              <template v-if="(status.chunks_total ?? 0) > 0">
                <div class="meter-row">
                  <div class="meter-row__head">
                    <span class="meter-row__meta">
                      {{ t('knowledge.vectorCounts', { ready: status.chunks_ready ?? 0, total: status.chunks_total ?? 0 }) }}
                      <template v-if="(status.chunks_failed ?? 0) > 0">
                        <span class="meta-sep" aria-hidden="true">·</span>
                        <span class="text-warning">{{ t('knowledge.chunksFailed', { count: status.chunks_failed }) }}</span>
                      </template>
                    </span>
                    <span class="meter-row__percent">{{ overviewVectorPercent }}%</span>
                  </div>
                  <div
                    class="meter-bar"
                    role="progressbar"
                    :aria-label="t('knowledge.vectorIndex')"
                    :aria-valuenow="Math.round(overviewVectorPercent)"
                    aria-valuemin="0"
                    aria-valuemax="100"
                  >
                    <div
                      class="meter-bar__fill"
                      :class="{ 'is-complete': overviewVectorPercent >= 100 }"
                      :style="{ width: `${vectorBarWidth}%` }"
                    />
                  </div>
                </div>
              </template>
              <p v-else class="panel__empty">{{ t('knowledge.noVectorChunks') }}</p>

              <div v-if="status.embedding?.model_id" class="kv-line">
                <span class="kv-line__label">{{ t('knowledge.embeddingModel') }}</span>
                <code class="kv-line__value" :title="status.embedding.model_id">{{ status.embedding.model_id }}</code>
              </div>
              <p class="panel__hint">{{ t('knowledge.vectorHint') }}</p>
            </div>

            <div class="panel-block panel-block--divided">
              <header class="panel-block__head">
                <h3 class="panel__title">
                  <span class="nk-capbox">{{ t('knowledge.materialSplit') }}</span>
                </h3>
              </header>

              <div class="split-bar" role="presentation">
                <span
                  v-if="knowledgeShare > 0"
                  class="split-bar__knowledge"
                  :style="{ width: `${knowledgeShare}%` }"
                />
                <span
                  v-if="100 - knowledgeShare > 0"
                  class="split-bar__corpus"
                  :style="{ width: `${100 - knowledgeShare}%` }"
                />
              </div>

              <div class="split-legend">
                <div class="split-legend__item">
                  <span class="split-legend__name">
                    <i class="status-dot status-dot--primary" aria-hidden="true" />
                    <span class="nk-capbox">{{ t('knowledge.typeKnowledge') }}</span>
                  </span>
                  <span class="split-legend__meta">
                    {{ t('knowledge.splitMeta', { packs: status.knowledge_packs ?? 0, entries: status.knowledge_entries ?? 0 }) }}
                  </span>
                </div>
                <div class="split-legend__item">
                  <span class="split-legend__name">
                    <i class="status-dot status-dot--corpus" aria-hidden="true" />
                    <span class="nk-capbox">{{ t('knowledge.typeCorpus') }}</span>
                  </span>
                  <span class="split-legend__meta">
                    {{ t('knowledge.splitMeta', { packs: status.corpus_packs ?? 0, entries: status.corpus_entries ?? 0 }) }}
                  </span>
                </div>
              </div>
            </div>
          </section>

          <section class="overview-panel nk-card">
            <header class="panel-block__head">
              <h3 class="panel__title">
                <span class="nk-capbox">{{ t('knowledge.sourceDistribution') }}</span>
              </h3>
              <span v-if="sourceRows.length" class="panel__count">{{ sourceRows.length }}</span>
            </header>

            <ul v-if="sourceRows.length" class="source-list">
              <li v-for="source in sourceRows" :key="source.pack_id" class="source-row">
                <span class="source-row__name nk-capbox" :title="source.pack_id">
                  {{ source.name || source.pack_id }}
                </span>
                <div class="source-row__bar" aria-hidden="true">
                  <span :style="{ width: `${source.share}%` }" />
                </div>
                <span class="source-row__count">{{ source.entries }}</span>
              </li>
            </ul>
            <p v-else class="panel__empty">{{ t('knowledge.noPacks') }}</p>
          </section>
        </div>
      </template>
    </template>

    <div v-else-if="!loading" class="overview-empty nk-card">
      <p>{{ t('knowledge.loadFailed') }}</p>
    </div>
  </div>
</template>

<script setup lang="ts">
/** Overview presentation only; the page owns status loading and the global write. */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { KnowledgePack, KnowledgeStatus } from '@/api/knowledge'
import { vectorProgressPercent } from '@/utils/knowledgeDisplay'

const props = defineProps<{
  status: KnowledgeStatus | null
  packs: KnowledgePack[]
  loading: boolean
  savingEnabled: boolean
}>()
const emit = defineEmits<{ enabled: [enabled: boolean] }>()
const { t } = useI18n()

const serviceStateTone = computed<'ok' | 'warn' | 'danger'>(() => {
  const state = props.status?.state
  if (state === 'ready') return 'ok'
  if (state === 'starting') return 'warn'
  return 'danger'
})

const serviceStateLabel = computed(() => {
  const state = props.status?.state
  if (state === 'ready') return t('knowledge.stateReady')
  if (state === 'starting') return t('knowledge.stateStarting')
  return t('knowledge.stateUnavailable')
})

const statusErrorMessage = computed(() => {
  const code = String(props.status?.error_code || '').trim()
  if (!code) return ''
  if (code === 'registry_invalid') return t('knowledge.statusErrorRegistryInvalid')
  return t('knowledge.statusErrorGeneric', { code })
})

const brokenPackIds = computed(() => {
  const fromStatus = props.status?.broken_packs ?? []
  const fromPacks = props.packs.filter((pack) => pack.broken).map((pack) => pack.pack_id)
  return [...new Set([...fromStatus, ...fromPacks])]
})

const knowledgeShare = computed(() => {
  const knowledge = Math.max(0, Number(props.status?.knowledge_entries) || 0)
  const corpus = Math.max(0, Number(props.status?.corpus_entries) || 0)
  const total = knowledge + corpus
  return total > 0 ? Math.round((knowledge * 1000) / total) / 10 : 100
})

const overviewVectorPercent = computed(() =>
  vectorProgressPercent(props.status?.chunks_ready, props.status?.chunks_total),
)

const vectorBarWidth = computed(() =>
  overviewVectorPercent.value > 0 ? Math.max(overviewVectorPercent.value, 2) : 0,
)

const embeddingTone = computed<'ok' | 'primary' | 'warn' | 'off'>(() => {
  const state = props.status?.embedding?.state
  if (state === 'ready') return 'ok'
  if (state === 'loading') return 'primary'
  if (state === 'unavailable') return 'warn'
  return 'off'
})

const embeddingStateLabel = computed(() => {
  const state = props.status?.embedding?.state
  if (state === 'ready') return t('knowledge.embeddingReady')
  if (state === 'loading') return t('knowledge.embeddingLoading')
  if (state === 'disabled') return t('knowledge.embeddingDisabled')
  return t('knowledge.embeddingUnavailable')
})

const sourceRows = computed(() => {
  const sources = (props.status?.sources ?? [])
    .map((source) => ({ ...source, entries: Math.max(0, Number(source.entries) || 0) }))
    .sort((a, b) => b.entries - a.entries)
  const max = Math.max(1, ...sources.map((source) => source.entries))
  return sources.map((source) => ({ ...source, share: Math.round((source.entries * 100) / max) }))
})
</script>

<style scoped>
.overview {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
  min-height: 120px;
}

/* ── Control & inline service status card ── */
.control-card {
  padding: var(--nk-s-4) var(--nk-s-5);
}

.global-switch {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-4);
}

.global-switch__copy {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  min-width: 0;
  flex: 1 1 auto;
}

.global-switch__head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-2) var(--nk-s-4);
}

.global-switch__title {
  margin: 0;
  display: inline-flex;
  align-items: center;
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
}

.global-switch__hint {
  margin: 0;
  max-width: 68ch;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.55;
}

/* ── Frameless pure-typographic status strip ── */
.state-meta {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-1) var(--nk-s-2);
}

.state-meta__item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  font-weight: 500;
  color: var(--nk-ink-2);
}

.state-meta__item--ok {
  color: var(--nk-ok);
}

.state-meta__item--primary {
  color: var(--nk-primary-ink);
}

.state-meta__item--warn {
  color: var(--nk-warn);
}

.state-meta__item--danger {
  color: var(--nk-danger);
}

.state-meta__item--off,
.state-meta__tool {
  color: var(--nk-ink-2);
  font-weight: 400;
}

.meta-sep {
  color: var(--nk-ink-3);
  user-select: none;
}

/* ── Static 8px semantic dot ── */
.status-dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--nk-ink-3);
}

.status-dot--ok {
  background: var(--nk-ok);
}

.status-dot--primary {
  background: var(--nk-primary);
}

.status-dot--warn {
  background: var(--nk-warn);
}

.status-dot--danger {
  background: var(--nk-danger);
}

.status-dot--off {
  background: var(--nk-ink-3);
}

.status-dot--corpus {
  background: var(--code-number, var(--nk-ok));
}

/* ── Contextual left-accent notices ── */
.overview-notice {
  display: flex;
  align-items: flex-start;
  gap: var(--nk-s-3);
  padding: var(--nk-s-3) var(--nk-s-4) var(--nk-s-3) calc(var(--nk-s-4) + 3px);
  border-radius: var(--nk-r-ctl);
}

.overview-notice .status-dot {
  margin-top: 6px;
}

.overview-notice__body {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.overview-notice__title {
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
}

.overview-notice__detail {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.55;
  overflow-wrap: anywhere;
}

/* ── Unified 3-column hairline KPI strip (Dashboard.vue alignment) ── */
.stats-strip {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  margin: 0;
  padding: var(--nk-s-1) 0;
}

.stat-cell {
  position: relative;
  display: flex;
  flex-direction: column-reverse;
  gap: var(--nk-s-2);
  min-width: 0;
  padding: var(--nk-s-4) var(--nk-s-5);
}

.stat-cell + .stat-cell::before {
  content: '';
  position: absolute;
  inset: var(--nk-s-4) auto var(--nk-s-4) 0;
  width: 1px;
  background: var(--nk-line);
  pointer-events: none;
}

.stat-cell__value {
  margin: 0;
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-2xl);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  line-height: 1.08;
  color: var(--nk-ink);
}

.stat-cell.is-muted .stat-cell__value {
  color: var(--nk-ink-3);
}

.stat-cell.is-warn .stat-cell__value {
  color: var(--nk-warn);
}

.stat-cell__label {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.stat-cell.is-warn .stat-cell__label {
  color: var(--nk-warn);
  font-weight: 500;
}

/* ── Two-column detail workspace ── */
.overview-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
  gap: var(--nk-s-4);
  align-items: start;
}

.overview-panel {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
  min-width: 0;
  padding: var(--nk-s-5);
}

.panel-block {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
  min-width: 0;
}

.panel-block--divided {
  padding-top: var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
}

.panel-block__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--nk-s-2) var(--nk-s-3);
}

.panel__title {
  margin: 0;
  display: inline-flex;
  align-items: center;
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-ink);
}

.panel__count {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink-3);
}

.panel__empty {
  margin: 0;
  padding: var(--nk-s-2) 0;
  color: var(--nk-ink-3);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

.panel__hint {
  margin: 0;
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.55;
}

/* ── Vector index progress track ── */
.meter-row {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
}

.meter-row__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
}

.meter-row__meta {
  display: inline-flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 6px;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  font-variant-numeric: tabular-nums;
}

.meter-row__percent {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xl);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  line-height: 1.1;
  color: var(--nk-ink);
}

.meter-bar {
  width: 100%;
  height: 6px;
  border-radius: var(--nk-r-pill);
  background: var(--nk-groove);
  overflow: hidden;
}

.meter-bar__fill {
  height: 100%;
  border-radius: inherit;
  background: var(--nk-primary);
  transition: width var(--nk-t-slow) var(--nk-ease);
}

.meter-bar__fill.is-complete {
  background: var(--nk-lit);
}

/* ── Monospace KV line for embedding model ── */
.kv-line {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--nk-s-3);
  padding-top: var(--nk-s-2);
  border-top: 1px solid var(--nk-line);
  min-width: 0;
}

.kv-line__label {
  flex-shrink: 0;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-3);
}

.kv-line__value {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

/* ── Material split bar & baseline-aligned legend ── */
.split-bar {
  display: flex;
  gap: 2px;
  height: 6px;
  overflow: hidden;
  border-radius: var(--nk-r-pill);
  background: var(--nk-groove);
}

.split-bar__knowledge {
  background: var(--nk-primary);
  border-radius: var(--nk-r-pill);
}

.split-bar__corpus {
  background: var(--code-number, var(--nk-ok));
  border-radius: var(--nk-r-pill);
}

.split-legend {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
}

.split-legend__item {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--nk-s-3);
  min-width: 0;
}

.split-legend__name {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
}

.split-legend__meta {
  color: var(--nk-ink-2);
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-variant-numeric: tabular-nums;
  text-align: right;
}

/* ── Source distribution hairline list ── */
.source-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.source-row {
  display: grid;
  grid-template-columns: minmax(0, 1.3fr) minmax(60px, 1fr) 52px;
  gap: var(--nk-s-3);
  align-items: center;
  padding: 10px 0;
}

.source-row + .source-row {
  border-top: 1px solid var(--nk-line);
}

.source-row__name {
  min-width: 0;
  overflow-x: clip;
  overflow-y: visible;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
}

.source-row__bar {
  height: 5px;
  overflow: hidden;
  border-radius: var(--nk-r-pill);
  background: var(--nk-groove);
}

.source-row__bar span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--nk-primary);
}

.source-row__count {
  color: var(--nk-ink);
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.overview-empty {
  padding: var(--nk-s-6);
  text-align: center;
  color: var(--nk-ink-3);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

.overview-empty p {
  margin: 0;
}

.text-warning {
  color: var(--nk-warn);
  font-weight: 500;
}

@media (max-width: 859px) {
  .overview-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 640px) {
  .control-card,
  .overview-panel {
    padding: var(--nk-s-4);
  }

  .global-switch {
    align-items: flex-start;
  }

  .stats-strip {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    padding: 0;
  }

  .stat-cell {
    padding: var(--nk-s-4);
  }

  .stat-cell:nth-child(odd)::before {
    display: none;
  }

  .stat-cell:nth-child(3) {
    grid-column: 1 / -1;
    border-top: 1px solid var(--nk-line);
  }

  .source-row {
    grid-template-columns: minmax(0, 1fr) 48px;
  }

  .source-row__bar {
    display: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .meter-bar__fill {
    transition: none;
  }
}
</style>
