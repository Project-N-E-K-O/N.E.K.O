<template>
  <div class="packs-view">
    <!-- Frameless action header + single-line format meta -->
    <div class="packs-bar">
      <div class="toolbar packs-toolbar">
        <input ref="fileInput" type="file" accept=".json,.zip,.txt,.md,.docx,.pdf" hidden @change="emit('import', $event)" />
        <el-button type="primary" :loading="importing" @click="fileInput?.click()">
          {{ t('knowledge.importPack') }}
        </el-button>
        <!-- Completed artifacts remain accessible independently of installed packs. -->
        <el-button data-testid="knowledge-completed-exports" @click="emit('open-exports')">
          {{ t('knowledge.exportHistoryTitle') }}
        </el-button>
        <el-button class="toolbar__end" :loading="marketOpening" @click="emit('open-market')">
          {{ t('knowledge.openMarket') }}
        </el-button>
      </div>
      <p class="packs-format-hint">{{ t('knowledge.importHint') }}</p>
    </div>

    <!-- Active background jobs (compact single accent card, hairline rows, no pill badges) -->
    <section v-if="activeJobs.length" class="job-panel nk-accent-card" aria-live="polite">
      <header class="job-panel__head">
        <div class="job-panel__title-row">
          <span class="kn-status-dot kn-status-dot--primary" aria-hidden="true" />
          <h3 class="job-panel__title">
            <span class="nk-capbox">{{ t('knowledge.activeJobs') }}</span>
          </h3>
          <span class="job-panel__count kn-num">{{ activeJobs.length }}</span>
        </div>
        <p class="job-panel__hint">{{ t('knowledge.activeJobsHint') }}</p>
      </header>
      <div class="job-list">
        <div v-for="job in activeJobs" :key="job.job_id" class="job-row" :data-job-id="job.job_id">
          <div class="job-row__identity">
            <span class="job-row__name kn-mono">{{ job.pack_id || job.job_id }}</span>
            <span class="job-row__meta kn-num">
              {{ t('knowledge.jobMeta', { entries: job.entries_total ?? 0, chunks: job.chunks_total ?? 0 }) }}
            </span>
          </div>
          <div class="job-row__tail">
            <div class="job-row__track" role="progressbar" :aria-label="jobStateLabel(job.state)">
              <span class="job-row__track-bar" />
            </div>
            <span class="job-row__state job-row__state--active">
              <span class="kn-status-dot kn-status-dot--primary" aria-hidden="true" />
              <span class="nk-capbox">{{ jobStateLabel(job.state) }}</span>
            </span>
            <el-button
              size="small"
              :loading="pendingJobs.has(job.job_id)"
              :disabled="pendingJobs.has(job.job_id)"
              @click="emit('cancel-job', job)"
            >
              {{ t('knowledge.cancelJob') }}
            </el-button>
          </div>
        </div>
      </div>
    </section>

    <!-- Unfinished / failed jobs (single .nk-card with warn accent, hairline rows) -->
    <section v-if="finishedFailedJobs.length" class="job-panel nk-accent-card nk-accent-card--warn" aria-live="polite">
      <header class="job-panel__head">
        <div class="job-panel__title-row">
          <span class="kn-status-dot kn-status-dot--warn" aria-hidden="true" />
          <h3 class="job-panel__title">
            <span class="nk-capbox">{{ t('knowledge.failedJobs') }}</span>
          </h3>
          <span class="job-panel__count kn-num">{{ finishedFailedJobs.length }}</span>
        </div>
      </header>
      <div class="job-list">
        <div v-for="job in finishedFailedJobs" :key="job.job_id" class="job-row" :data-job-id="job.job_id">
          <div class="job-row__identity">
            <span class="job-row__name kn-mono">{{ job.pack_id || job.job_id }}</span>
            <span class="job-row__meta">
              {{ jobStateLabel(job.state) }}<template v-if="job.reason"> · {{ reasonMessage(job.reason) }}</template>
            </span>
          </div>
          <div class="job-row__actions">
            <el-button
              size="small"
              type="primary"
              plain
              :loading="pendingJobs.has(job.job_id)"
              :disabled="pendingJobs.has(job.job_id)"
              @click="emit('retry-job', job)"
            >
              {{ t('knowledge.retryJob') }}
            </el-button>
            <el-button
              size="small"
              :loading="pendingJobs.has(job.job_id)"
              :disabled="pendingJobs.has(job.job_id)"
              @click="emit('discard-job', job)"
            >
              {{ t('knowledge.discardJob') }}
            </el-button>
          </div>
        </div>
      </div>
    </section>

    <!-- Structured hairline pack list (.nk-groupcard cadence, zero horizontal scroll at 720px & 1280px) -->
    <section v-loading="packsLoading" class="packs-card nk-card packs-table">
      <p v-if="!packs.length" class="packs-empty">{{ t('knowledge.noPacks') }}</p>

      <article
        v-for="pack in packs"
        :key="pack.pack_id"
        class="pack-row"
        :class="{ 'is-broken': pack.broken }"
      >
        <div class="pack-row__top">
          <div class="pack-identity">
            <div class="pack-identity__title">
              <h3 class="pack-identity__name" :title="pack.pack_id">
                {{ pack.source?.name || pack.pack_id }}
              </h3>
              <el-tooltip v-if="pack.broken" :content="t('knowledge.brokenHint')" placement="top">
                <span class="pack-flag pack-flag--danger">
                  <span class="kn-status-dot kn-status-dot--danger" aria-hidden="true" />
                  <span class="nk-capbox">{{ t('knowledge.brokenTag') }}</span>
                </span>
              </el-tooltip>
              <span v-if="pack.retained" class="pack-flag pack-flag--muted">
                {{ t('knowledge.retainedPack') }}
              </span>
              <el-tooltip v-if="pack.subscription" :content="t('knowledge.subscribedHint')" placement="top">
                <span class="pack-flag pack-flag--ok">
                  <span class="kn-status-dot kn-status-dot--ok" aria-hidden="true" />
                  <span class="nk-capbox">{{ t('knowledge.subscribedTag', { version: pack.subscription.version }) }}</span>
                </span>
              </el-tooltip>
            </div>

            <div class="pack-identity__meta">
              <span>{{ originLabel(pack) }}</span>
              <span class="kn-sep" aria-hidden="true">·</span>
              <code class="kn-mono pack-identity__id">{{ pack.pack_id }}</code>
              <template v-if="pack.source?.license">
                <span class="kn-sep" aria-hidden="true">·</span>
                <span>{{ t('knowledge.license') }}: {{ pack.source.license }}</span>
              </template>
              <template v-if="pack.source?.homepage">
                <span class="kn-sep" aria-hidden="true">·</span>
                <a
                  href="#"
                  class="pack-identity__link"
                  @click.prevent="openExternalUrl(pack.source.homepage)"
                >{{ t('knowledge.homepage') }}</a>
              </template>
            </div>
          </div>

          <div class="pack-row__side">
            <div class="pack-stats">
              <div class="pack-count">
                <span class="pack-count__main">
                  <span class="pack-count__value kn-num">{{ pack.entries ?? 0 }}</span>
                  <span class="pack-count__label">{{ t('knowledge.entries') }}</span>
                </span>
                <small v-if="pack.disabled_entries > 0" class="pack-count__sub kn-num">
                  {{ t('knowledge.disabledCount', { count: pack.disabled_entries }) }}
                </small>
              </div>

              <div class="pack-count pack-count--left">
                <el-tag
                  class="pack-vector-tag"
                  :type="vectorStateTagType(pack.vector_state)"
                  effect="plain"
                  size="small"
                >{{ vectorStateLabel(pack.vector_state) }}</el-tag>
                <small v-if="pack.chunks_total > 0" class="pack-count__sub kn-num">
                  {{ pack.chunks_ready }} / {{ pack.chunks_total }}
                  <template v-if="pack.chunks_failed > 0">
                    · <span class="text-warning">{{ t('knowledge.chunksFailed', { count: pack.chunks_failed }) }}</span>
                  </template>
                </small>
              </div>
            </div>

            <div class="pack-actions">
              <el-button size="small" type="primary" plain @click="emit('open-pack', pack)">
                {{ t('knowledge.managePack') }}
              </el-button>
              <el-button
                size="small"
                type="danger"
                :disabled="pack.retained || pendingPacks.has(pack.pack_id)"
                @click="emit('remove-pack', pack)"
              >
                {{ t('knowledge.remove') }}
              </el-button>
            </div>
          </div>
        </div>

        <div class="pack-row__controls">
          <div class="pack-control">
            <span class="pack-control__label nk-capbox">{{ t('knowledge.packEnabled') }}</span>
            <el-switch
              size="small"
              :model-value="pack.enabled !== false"
              :disabled="pack.broken || pack.retained || pendingPacks.has(pack.pack_id)"
              :aria-label="t('knowledge.packEnabled')"
              :data-testid="`pack-enabled-${pack.pack_id}`"
              @change="emit('enabled', pack, Boolean($event))"
            />
          </div>

          <div class="pack-control">
            <el-tooltip :content="t('knowledge.localVectorsHint')" placement="top">
              <span class="pack-control__label column-hint nk-capbox">{{ t('knowledge.localVectors') }}</span>
            </el-tooltip>
            <el-switch
              size="small"
              :model-value="pack.local_embedding === true"
              :disabled="pack.broken || pack.retained || pendingPacks.has(pack.pack_id)"
              :aria-label="t('knowledge.localVectors')"
              @change="emit('index-policy', pack, Boolean($event))"
            />
          </div>

          <div class="pack-control">
            <el-tooltip :content="t('knowledge.autoContextHint')" placement="top">
              <span class="pack-control__label column-hint nk-capbox">{{ t('knowledge.autoContext') }}</span>
            </el-tooltip>
            <el-switch
              size="small"
              :model-value="pack.auto_context === true"
              :disabled="pack.broken || pack.retained || pendingPacks.has(pack.pack_id)"
              :aria-label="t('knowledge.autoContext')"
              @change="emit('auto-context', pack, Boolean($event))"
            />
          </div>

          <div class="pack-control pack-control--select">
            <span class="pack-control__label nk-capbox">{{ t('knowledge.materialType') }}</span>
            <el-select
              class="pack-material-select"
              :model-value="pack.material_type_override ?? MATERIAL_FOLLOW"
              :disabled="pack.broken || pack.retained || pendingPacks.has(pack.pack_id)"
              :aria-label="t('knowledge.materialType')"
              size="small"
              @change="emit('material-type', pack, String($event))"
            >
              <el-option
                :value="MATERIAL_FOLLOW"
                :label="t('knowledge.materialFollow', { type: materialTypeLabel(pack.declared_material_type) })"
              />
              <el-option value="knowledge" :label="t('knowledge.typeKnowledge')" />
              <el-option value="corpus" :label="t('knowledge.typeCorpus')" />
            </el-select>
          </div>
        </div>
      </article>
    </section>

    <!-- Progressive disclosure for indexing & auto-context explanations -->
    <details class="packs-notes">
      <summary class="packs-notes__summary">
        <span class="packs-notes__caret" aria-hidden="true" />
        <span class="nk-capbox">{{ t('knowledge.localVectors') }} · {{ t('knowledge.autoContext') }}</span>
      </summary>
      <dl class="packs-notes__body">
        <div class="packs-notes__item">
          <dt>{{ t('knowledge.localVectors') }}</dt>
          <dd>{{ t('knowledge.localVectorsHint') }}</dd>
        </div>
        <div class="packs-notes__item">
          <dt>{{ t('knowledge.autoContext') }}</dt>
          <dd>{{ t('knowledge.autoContextHint') }}</dd>
        </div>
      </dl>
    </details>
  </div>
</template>

<script setup lang="ts">
/** Pack/task display emits user intent; admission, consent and polling stay on the page. */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  isActiveKnowledgeJob, isKnownKnowledgeReason,
  type KnowledgeMaterialType, type KnowledgePack, type KnowledgePackJob, type KnowledgeVectorState,
} from '@/api/knowledge'
import { vectorStateTagType } from '@/utils/knowledgeDisplay'
import { openExternalUrl } from '@/utils/openExternal'

const props = defineProps<{
  packs: KnowledgePack[]
  packsLoading: boolean
  jobs: KnowledgePackJob[]
  retriedJobs: ReadonlySet<string>
  pendingJobs: ReadonlySet<string>
  pendingPacks: ReadonlySet<string>
  importing: boolean
  marketOpening: boolean
}>()
const emit = defineEmits<{
  import: [event: Event]
  'open-market': []
  'open-exports': []
  'cancel-job': [job: KnowledgePackJob]
  'retry-job': [job: KnowledgePackJob]
  'discard-job': [job: KnowledgePackJob]
  enabled: [pack: KnowledgePack, enabled: boolean]
  'material-type': [pack: KnowledgePack, value: string]
  'index-policy': [pack: KnowledgePack, enabled: boolean]
  'auto-context': [pack: KnowledgePack, enabled: boolean]
  'open-pack': [pack: KnowledgePack]
  'remove-pack': [pack: KnowledgePack]
}>()
const { t } = useI18n()
// Keep the real input in the component that renders it; pass its event unchanged.
const fileInput = ref<HTMLInputElement | null>(null)
const MATERIAL_FOLLOW = '__follow__'
const EMPTY_MARK = '—'
const activeJobs = computed(() => props.jobs.filter(isActiveKnowledgeJob))
const finishedFailedJobs = computed(() =>
  props.jobs.filter((job) => (job.state === 'failed' || job.state === 'cancelled') && !props.retriedJobs.has(job.job_id)),
)

function reasonMessage(reason: unknown): string {
  const key = isKnownKnowledgeReason(reason) ? reason : 'operation_failed'
  return t(`knowledge.reasons.${key}`)
}

function materialTypeLabel(type: KnowledgeMaterialType | string | null | undefined): string {
  return type === 'corpus' ? t('knowledge.typeCorpus') : t('knowledge.typeKnowledge')
}

function vectorStateLabel(state: KnowledgeVectorState | string): string {
  const keys: Record<string, string> = {
    // This is the same repair state already described by the pack badge.
    unavailable: 'knowledge.brokenTag',
    none: 'knowledge.vectorNone',
    complete: 'knowledge.vectorComplete',
    building: 'knowledge.vectorBuilding',
    waiting: 'knowledge.vectorWaiting',
    paused: 'knowledge.vectorPaused',
    off: 'knowledge.vectorOff',
    partial: 'knowledge.vectorPartial',
  }
  return keys[state] ? t(keys[state]) : String(state || EMPTY_MARK)
}

function jobStateLabel(state: string): string {
  const keys: Record<string, string> = {
    queued: 'knowledge.jobQueued',
    building: 'knowledge.jobBuilding',
    active: 'knowledge.jobActive',
    failed: 'knowledge.jobFailed',
    cancelled: 'knowledge.jobCancelled',
  }
  return keys[state] ? t(keys[state]) : String(state || EMPTY_MARK)
}

function originLabel(row: KnowledgePack) {
  const origin = row.origin ?? (row.subscription ? 'market' : 'builtin')
  return t(`knowledge.${origin === 'imported' ? 'originImported' : origin === 'market' ? 'originMarket' : 'originBuiltin'}`)
}
</script>

<!-- Scope shared table chrome to this component, never to unrelated pages. -->
<style scoped src="./knowledgeTables.css"></style>

<style scoped>
.packs-view {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
  min-width: 0;
}

.packs-bar {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
}

.packs-format-hint {
  margin: 0;
  color: var(--nk-ink-3);
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  font-variant-numeric: tabular-nums;
}

/* ── Active / failed jobs (compact single accent card + hairline rows, zero nested boxes) ── */
.job-panel {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  min-width: 0;
  padding: var(--nk-s-3) var(--nk-s-4) var(--nk-s-3) calc(var(--nk-s-4) + 3px);
}

.job-panel__head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 2px var(--nk-s-3);
}

.job-panel__title-row {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
}

.job-panel__title {
  margin: 0;
  color: var(--nk-ink);
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
}

.job-panel__count {
  color: var(--nk-ink-3);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
}

.job-panel__hint {
  margin: 0;
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}

.job-list {
  display: flex;
  flex-direction: column;
}

.job-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-2) var(--nk-s-3);
  min-width: 0;
  padding: var(--nk-s-2) 0;
  border-top: 1px solid var(--nk-line);
}

.job-row:last-child {
  padding-bottom: 0;
}

.job-row__identity {
  display: flex;
  flex-direction: column;
  flex: 1 1 200px;
  gap: 2px;
  min-width: 0;
}

.job-row__tail {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-3);
  margin-inline-start: auto;
  flex: 0 1 auto;
  min-width: 0;
}

.job-row__name {
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  overflow-wrap: anywhere;
}

.job-row__meta {
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
  overflow-wrap: anywhere;
}

.job-row__track {
  position: relative;
  width: 112px;
  height: 5px;
  flex-shrink: 0;
  overflow: hidden;
  border-radius: var(--nk-r-pill);
  background: var(--nk-groove);
}

.job-row__track-bar {
  position: absolute;
  inset: 0 auto 0 0;
  width: 42%;
  border-radius: inherit;
  background: var(--nk-primary);
  animation: knowledge-job-slide 1.6s var(--nk-ease) infinite;
}

@keyframes knowledge-job-slide {
  0% { transform: translateX(-100%); }
  100% { transform: translateX(340%); }
}

.job-row__state {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  font-weight: 500;
  color: var(--nk-primary-ink);
  white-space: nowrap;
}

.job-row__state .kn-status-dot {
  width: 6px;
  height: 6px;
}

.job-row__actions {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  margin-inline-start: auto;
  flex-shrink: 0;
}

.job-row__actions .el-button + .el-button {
  margin-left: 0;
}

/* ── Structured pack groupcard (no horizontal table overflow, de-pilled metadata) ── */
.packs-card {
  overflow: hidden;
  min-width: 0;
}

.packs-empty {
  margin: 0;
  padding: var(--nk-s-6);
  text-align: center;
  color: var(--nk-ink-3);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

.pack-row {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
  padding: var(--nk-s-4) var(--nk-s-5);
  transition: background-color var(--nk-t-fast) var(--nk-ease);
}

.pack-row + .pack-row {
  border-top: 1px solid var(--nk-line);
}

.pack-row:hover {
  background: color-mix(in srgb, var(--nk-primary-soft) 45%, transparent);
}

.pack-row.is-broken::before {
  content: '';
  position: absolute;
  inset: 0 auto 0 0;
  width: 3px;
  background: var(--nk-danger);
  pointer-events: none;
}

.pack-row__top {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--nk-s-3) var(--nk-s-4);
  min-width: 0;
}

.pack-identity {
  display: flex;
  flex-direction: column;
  gap: 5px;
  flex: 1 1 280px;
  min-width: 0;
}

.pack-identity__title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2) var(--nk-s-3);
  min-width: 0;
}

.pack-identity__name {
  margin: 0;
  min-width: 0;
  color: var(--nk-ink);
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  overflow-wrap: anywhere;
}

/* Pure-typographic flags (zero capsule pill borders) */
.pack-flag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  font-weight: 500;
}

.pack-flag .kn-status-dot {
  width: 6px;
  height: 6px;
}

.pack-flag--danger {
  color: var(--nk-danger);
}

.pack-flag--ok {
  color: var(--nk-ok);
}

.pack-flag--muted {
  color: var(--nk-ink-3);
  font-weight: 400;
}

.pack-identity__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 6px;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}

.pack-identity__id {
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
  overflow-wrap: anywhere;
}

.pack-identity__link {
  color: var(--nk-primary-ink);
  text-decoration: none;
}

.pack-identity__link:hover {
  text-decoration: underline;
}

.pack-row__side {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-3) var(--nk-s-4);
  flex-shrink: 0;
}

.pack-stats {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-3) var(--nk-s-4);
}

.pack-count {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.pack-count--left {
  align-items: flex-start;
}

.pack-count__main {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
}

.pack-count__value {
  color: var(--nk-ink);
  font-size: var(--nk-fs-lg);
  font-weight: 500;
  line-height: 1.1;
}

.pack-count__label {
  color: var(--nk-ink-3);
  font-size: var(--nk-fs-xs);
}

.pack-count__sub {
  color: var(--nk-ink-3);
  font-size: var(--nk-fs-xs);
}

/* De-pilled inline vector status tag (preserves .pack-count--left .el-tag.el-tag--danger DOM contract) */
.pack-vector-tag {
  height: auto;
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  line-height: 1.3;
  --vec-dot: var(--nk-ink-3);
}

.pack-vector-tag.el-tag--success {
  color: var(--nk-ok);
  --vec-dot: var(--nk-ok);
}

.pack-vector-tag.el-tag--primary {
  color: var(--nk-primary-ink);
  --vec-dot: var(--nk-primary);
}

.pack-vector-tag.el-tag--warning {
  color: var(--nk-warn);
  --vec-dot: var(--nk-warn);
}

.pack-vector-tag.el-tag--danger {
  color: var(--nk-danger);
  --vec-dot: var(--nk-danger);
}

.pack-vector-tag.el-tag--info {
  color: var(--nk-ink-2);
  --vec-dot: var(--nk-ink-3);
}

.pack-vector-tag::before {
  content: '';
  display: inline-block;
  width: 6px;
  height: 6px;
  margin-right: 6px;
  border-radius: 50%;
  background: var(--vec-dot);
  vertical-align: middle;
}

.pack-actions {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
}

.pack-actions .el-button + .el-button {
  margin-left: 0;
}

/* ── Inline policy controls band ── */
.pack-row__controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2) var(--nk-s-5);
  padding-top: var(--nk-s-3);
  border-top: 1px dashed var(--nk-line);
}

.pack-control {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  min-width: 0;
}

.pack-control--select {
  margin-inline-start: auto;
}

.pack-control__label {
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  white-space: nowrap;
}

.pack-material-select {
  width: 196px;
  flex: 0 0 196px;
}

.column-hint {
  border-bottom: 1px dashed var(--nk-ink-3);
  cursor: help;
}

.text-warning {
  color: var(--nk-warn);
  font-weight: 500;
}

/* ── Progressive disclosure footer (<details>) ── */
.packs-notes {
  border-top: 1px solid var(--nk-line);
  padding-top: var(--nk-s-2);
}

.packs-notes__summary {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  padding: var(--nk-s-1) 6px;
  margin-left: -6px;
  border-radius: var(--nk-r-row);
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  font-weight: 500;
  cursor: pointer;
  list-style: none;
  user-select: none;
  transition:
    color var(--nk-t-fast) var(--nk-ease),
    background-color var(--nk-t-fast) var(--nk-ease);
}

.packs-notes__summary::-webkit-details-marker {
  display: none;
}

.packs-notes__summary:hover {
  color: var(--nk-ink);
  background: var(--nk-primary-soft);
}

.packs-notes__summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
}

.packs-notes__caret {
  width: 6px;
  height: 6px;
  flex-shrink: 0;
  border-right: 1.5px solid currentColor;
  border-bottom: 1.5px solid currentColor;
  transform: rotate(-45deg);
  transition: transform var(--nk-t-base) var(--nk-ease);
}

.packs-notes[open] .packs-notes__caret {
  transform: rotate(45deg);
}

.packs-notes::details-content {
  opacity: 0;
  transition:
    opacity var(--nk-t-base) var(--nk-ease),
    content-visibility var(--nk-t-base) allow-discrete;
}

.packs-notes[open]::details-content {
  opacity: 1;
}

.packs-notes__body {
  display: grid;
  gap: var(--nk-s-2);
  margin: var(--nk-s-2) 0 0;
  padding: var(--nk-s-3) var(--nk-s-4);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
}

.packs-notes__item {
  display: grid;
  grid-template-columns: minmax(84px, auto) minmax(0, 1fr);
  gap: var(--nk-s-3);
  align-items: baseline;
}

.packs-notes__item dt {
  color: var(--nk-ink);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
}

.packs-notes__item dd {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.55;
}

@media (max-width: 760px) {
  .pack-row {
    padding: var(--nk-s-4);
  }

  .pack-row__side {
    width: 100%;
    justify-content: space-between;
  }

  .pack-control--select {
    margin-inline-start: 0;
    flex: 0 0 auto;
  }

  .pack-material-select {
    width: 196px;
    flex: 0 0 196px;
  }
}

@media (max-width: 560px) {
  .packs-notes__item {
    grid-template-columns: minmax(0, 1fr);
    gap: 2px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .pack-row,
  .packs-notes__summary,
  .packs-notes__caret,
  .packs-notes::details-content {
    transition: none;
  }

  .job-row__track-bar {
    animation: none;
    width: 100%;
    opacity: 0.45;
  }
}
</style>
