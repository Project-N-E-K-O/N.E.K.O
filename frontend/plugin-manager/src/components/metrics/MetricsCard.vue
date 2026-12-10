<template>
  <el-card class="metrics-card">
    <template #header>
      <div class="card-header">
        <span class="metrics-card__title nk-mono">{{ pluginId }}</span>
      </div>
    </template>

    <div v-if="metrics" class="metrics-content">
      <el-descriptions :column="2" border size="small">
        <el-descriptions-item :label="t('metrics.cpu')">
          <span class="metrics-card__value nk-num">{{ metrics.cpu_percent }}%</span>
        </el-descriptions-item>
        <el-descriptions-item :label="t('metrics.memoryMb')">
          <span class="metrics-card__value nk-num">{{ metrics.memory_mb.toFixed(2) }} MB</span>
        </el-descriptions-item>
        <el-descriptions-item :label="t('metrics.memoryPercent')">
          <span class="metrics-card__value nk-num">{{ metrics.memory_percent.toFixed(2) }}%</span>
        </el-descriptions-item>
        <el-descriptions-item :label="t('metrics.threads')">
          <span class="metrics-card__value nk-num">{{ metrics.num_threads }}</span>
        </el-descriptions-item>
        <el-descriptions-item :label="t('metrics.pendingRequests')">
          <span class="metrics-card__value nk-num">{{ metrics.pending_requests || 0 }}</span>
        </el-descriptions-item>
        <el-descriptions-item :label="t('metrics.updatedAt')">
          <span class="metrics-card__value nk-num">{{ formatTime(metrics.timestamp) }}</span>
        </el-descriptions-item>
      </el-descriptions>
    </div>
    <EmptyState v-else :description="t('metrics.noData')" />
  </el-card>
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

function formatTime(timestamp: string) {
  return dayjs(timestamp).format('YYYY-MM-DD HH:mm:ss')
}

onMounted(async () => {
  console.log(`[MetricsCard] Component mounted for plugin: ${props.pluginId}`)
  if (props.pluginId) {
    await metricsStore.fetchPluginMetrics(props.pluginId)
  } else {
    console.warn('[MetricsCard] Component mounted with empty pluginId')
  }
})
</script>

<style scoped>
.metrics-card {
  height: 100%;
}

.card-header {
  font-weight: 500;
  color: var(--nk-ink);
}

.metrics-card__title {
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
}

.metrics-card__value {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-weight: 500;
  color: var(--nk-ink);
}

.metrics-content {
  padding: var(--nk-s-3) 0;
}
</style>

