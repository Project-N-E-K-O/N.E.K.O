<template>
  <!-- Packs exported as files: to save, to put on the market, to delete. Used on the packs tab (all of
       them) and in a pack's drawer (its own); what they do is one instance for both (useKnowledgeExports). -->
  <ul class="artifact-rows" data-testid="knowledge-exports">
    <li v-for="job in jobs" :key="job.job_id" class="artifact-row" :data-job-id="job.job_id">
      <div class="artifact-main">
        <div class="artifact-name">{{ exports.nameOf(job) }}</div>
        <div class="artifact-meta">
          <StateDot v-if="job.state !== 'active'" :kind="job.state === 'failed' ? 'error' : job.state === 'cancelled' ? 'off' : 'update'" :text="t(STATE_KEYS[job.state])" />
          <time :datetime="job.created_at" :title="t('knowledge.exportTime')">{{ formatKnowledgeTime(job.created_at, true) }}</time>
          <span v-if="job.result" :title="t('knowledge.exportSize')">{{ formatKnowledgeSize(job.result.bytes, locale) }}</span>
        </div>
      </div>
      <div v-if="job.state === 'active' && job.result?.artifact_id" class="artifact-actions">
        <el-button size="small" :loading="exports.downloading === job.job_id" :disabled="exports.deleting === job.job_id" data-artifact="download" @click="exports.download(job)">
          {{ t('knowledge.downloadExport') }}
        </el-button>
        <el-button size="small" :disabled="exports.deleting === job.job_id" data-artifact="publish" @click="exports.preparePublication(job)">
          {{ t('knowledge.publishMarket') }}
        </el-button>
        <IconButton
          :icon="iconTrash"
          danger
          :label="t('knowledge.deleteExport')"
          :disabled="exports.deleting === job.job_id || exports.downloading === job.job_id || exports.publishing || exports.inPublication(job)"
          data-artifact="delete"
          @click="exports.remove(job)"
        />
      </div>
    </li>
  </ul>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import type { KnowledgeJobState, KnowledgePackJob } from '@/api/knowledge'
import StateDot from '@/components/console/StateDot.vue'
import { useKnowledgeExports } from '@/composables/useKnowledgeExports'
import { formatKnowledgeSize, formatKnowledgeTime } from '@/utils/knowledgeDisplay'
import { iconTrash } from 'virtual:neko-icons'
import IconButton from './KnowledgeIconButton.vue'

const STATE_KEYS: Record<KnowledgeJobState, string> = {
  queued: 'knowledge.jobQueued', building: 'knowledge.jobBuilding', active: 'knowledge.exportCompleted',
  failed: 'knowledge.jobFailed', cancelled: 'knowledge.jobCancelled',
}

defineProps<{ jobs: readonly KnowledgePackJob[] }>()
const { t, locale } = useI18n()
const exports = useKnowledgeExports()
</script>

<style scoped>
.artifact-rows { margin: 0; padding: 0; list-style: none; }
.artifact-row { display: flex; align-items: center; flex-wrap: wrap; gap: 10px var(--nk-s-5); min-height: 64px; padding: 12px var(--nk-s-4); box-sizing: border-box; }
.artifact-row + .artifact-row { border-top: 1px solid var(--nk-line); }
.artifact-main { flex: 1 1 200px; min-width: 0; }
.artifact-name { color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); overflow-wrap: anywhere; }
.artifact-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 4px var(--nk-s-4); margin-top: 3px; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); font-variant-numeric: tabular-nums; }
.artifact-actions { display: flex; align-items: center; gap: var(--nk-s-2); margin-inline-start: auto; }
.artifact-actions :deep(.el-button + .el-button) { margin-left: 0; }
</style>
