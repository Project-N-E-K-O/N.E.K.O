<template>
  <!-- Imports and exports under way, and those that did not finish: one list each, above the packs. -->
  <KnowledgeSection v-if="active.length" :title="w('packs.jobs')" :note="t('knowledge.activeJobsHint')" aria-live="polite">
    <div class="nk-card knowledge-jobs" data-testid="knowledge-active-jobs">
      <ListRow v-for="job in active" :key="job.job_id" :title="nameOf(job)" :data-job-id="job.job_id">
        <template #sub>{{ kindOf(job) }} · {{ t('knowledge.jobMeta', { entries: job.entries_total ?? 0, chunks: job.chunks_total ?? 0 }) }}</template>
        <template #meta><StateDot kind="update" :text="stateOf(job)" /></template>
        <template #trail>
          <el-button size="small" :loading="pendingJobs.has(job.job_id)" :disabled="pendingJobs.has(job.job_id)" @click="emit('cancel-job', job)">
            {{ job.kind === 'pack_export' ? w('packs.cancelExport') : t('knowledge.cancelJob') }}
          </el-button>
        </template>
      </ListRow>
    </div>
  </KnowledgeSection>

  <KnowledgeSection v-if="unfinished.length" :title="w('packs.unfinished')" aria-live="polite">
    <div class="nk-card knowledge-jobs" data-testid="knowledge-unfinished-jobs">
      <ListRow v-for="job in unfinished" :key="job.job_id" class="knowledge-jobs__stopped" :title="nameOf(job)" :data-job-id="job.job_id">
        <template #sub>{{ kindOf(job) }}<template v-if="job.reason"> · {{ reasonMessage(job.reason) }}</template></template>
        <template #meta><StateDot :kind="job.state === 'failed' ? 'error' : 'off'" :text="stateOf(job)" /></template>
        <template #trail>
          <el-button size="small" :loading="pendingJobs.has(job.job_id)" :disabled="pendingJobs.has(job.job_id)" @click="emit('retry-job', job)">
            {{ t('knowledge.retryJob') }}
          </el-button>
          <el-button size="small" :loading="pendingJobs.has(job.job_id)" :disabled="pendingJobs.has(job.job_id)" @click="emit('discard-job', job)">
            {{ t('knowledge.discardJob') }}
          </el-button>
        </template>
      </ListRow>
    </div>
  </KnowledgeSection>
</template>

<script setup lang="ts">
/** Task display emits user intent; admission and polling stay on the page. */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { isActiveKnowledgeJob, isKnownKnowledgeReason, type KnowledgeJobState, type KnowledgePack, type KnowledgePackJob } from '@/api/knowledge'
import ListRow from '@/components/console/ListRow.vue'
import StateDot from '@/components/console/StateDot.vue'
import KnowledgeSection from './KnowledgeSection.vue'
import { useKnowledgeWords } from './words'

const STATE_KEYS: Record<KnowledgeJobState, string> = {
  queued: 'knowledge.jobQueued', building: 'knowledge.jobBuilding', active: 'knowledge.jobActive',
  failed: 'knowledge.jobFailed', cancelled: 'knowledge.jobCancelled',
}

const props = defineProps<{
  jobs: readonly KnowledgePackJob[]
  packs: readonly KnowledgePack[]
  retriedJobs: ReadonlySet<string>
  pendingJobs: ReadonlySet<string>
}>()
const emit = defineEmits<{
  'cancel-job': [job: KnowledgePackJob]
  'retry-job': [job: KnowledgePackJob]
  'discard-job': [job: KnowledgePackJob]
}>()
const { t } = useI18n()
const { w } = useKnowledgeWords()

const active = computed(() => props.jobs.filter(isActiveKnowledgeJob))
const unfinished = computed(() =>
  props.jobs.filter((job) => (job.state === 'failed' || job.state === 'cancelled') && !props.retriedJobs.has(job.job_id)),
)

function nameOf(job: KnowledgePackJob): string {
  return job.result?.name || props.packs.find((pack) => pack.pack_id === job.pack_id)?.source?.name || job.pack_id || job.job_id
}
const kindOf = (job: KnowledgePackJob) => (job.kind === 'pack_export' ? w('packs.jobExport') : w('packs.jobImport'))
const stateOf = (job: KnowledgePackJob) => (STATE_KEYS[job.state] ? t(STATE_KEYS[job.state]) : String(job.state))
function reasonMessage(reason: unknown): string {
  return t(`knowledge.reasons.${isKnownKnowledgeReason(reason) ? reason : 'operation_failed'}`)
}
</script>

<style scoped>
.knowledge-jobs { padding: var(--nk-s-2) var(--nk-s-3); }
/* Why it stopped is read in full. */
.knowledge-jobs__stopped :deep(.list-row__sub) { white-space: normal; }
.knowledge-jobs :deep(.el-button + .el-button) { margin-left: 0; }
@media (max-width: 960px) {
  .knowledge-jobs :deep(.list-row) { grid-template-columns: minmax(0, 1fr) auto; gap: 6px var(--nk-s-4); }
  .knowledge-jobs :deep(.list-row__meta) { grid-column: 1; grid-row: 2; }
  .knowledge-jobs :deep(.list-row__trail) { grid-column: 2; grid-row: 1 / span 2; flex-wrap: wrap; }
}
</style>
