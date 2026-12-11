<template>
  <div class="metrics-card">
    <dl v-if="metrics" class="metrics-card__list">
      <div v-for="row in rows" :key="row.label" class="metrics-card__row">
        <dt>{{ row.label }}</dt>
        <dd class="metrics-card__value nk-num">{{ row.value }}</dd>
      </div>
    </dl>
    <EmptyState v-else :description="t('metrics.noData')" />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import dayjs from 'dayjs'
import { useMetricsStore } from '@/stores/metrics'
import EmptyState from '@/components/common/EmptyState.vue'

interface Props {
  pluginId: string
}

const props = defineProps<Props>()
const { t } = useI18n()
const metricsStore = useMetricsStore()

const metrics = computed(() => {
  return metricsStore.getCurrentMetrics(props.pluginId)
})

const rows = computed(() => {
  const now = metrics.value
  if (!now) return []
  return [
    { label: t('metrics.cpu'), value: `${now.cpu_percent}%` },
    { label: t('metrics.memoryMb'), value: `${now.memory_mb.toFixed(2)} MB` },
    { label: t('metrics.memoryPercent'), value: `${now.memory_percent.toFixed(2)}%` },
    { label: t('metrics.threads'), value: String(now.num_threads) },
    { label: t('metrics.pendingRequests'), value: String(now.pending_requests || 0) },
    { label: t('metrics.updatedAt'), value: formatTime(now.timestamp) },
  ]
})

function formatTime(timestamp: string) {
  return dayjs(timestamp).format('YYYY-MM-DD HH:mm:ss')
}

onMounted(async () => {
  if (props.pluginId) await metricsStore.fetchPluginMetrics(props.pluginId)
})
</script>

<style scoped>
/* Each measure a small label over its number, told apart by space. */
.metrics-card__list { display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: var(--nk-s-6) var(--nk-s-5); margin: 0; }
.metrics-card__row { min-width: 0; }
.metrics-card__row dt { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.metrics-card__value { margin: 6px 0 0; color: var(--nk-ink); font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; font-size: var(--nk-fs-lg); }
</style>
