<template>
  <div v-if="tasks.length" class="paused-tasks" :class="{ 'paused-tasks--floating': owner === 'handoff' }">
    <div v-for="item in tasks" :key="item.taskId" class="paused-tasks__row" data-testid="market-paused-install">
      <span role="status">
        <strong>{{ item.context.name }} {{ item.context.toVersion }}</strong>
        {{ t('market.trackingPaused') }}
      </span>
      <div>
        <el-button size="small" type="primary" :disabled="busy" @click="emit('check', item)">
          {{ t('market.checkSubmission') }}
        </el-button>
        <el-button size="small" text :disabled="busy" @click="paused.forget(item.taskId)">
          {{ t('market.dismissTracking') }}
        </el-button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { usePausedMarketTasks, type PausedMarketTask } from '@/stores/pausedMarketTasks'

const props = defineProps<{ owner: 'panel' | 'handoff' | 'float'; busy: boolean; items?: PausedMarketTask[] }>()
const emit = defineEmits<{ check: [task: PausedMarketTask] }>()
const { t } = useI18n()
const paused = usePausedMarketTasks()
const tasks = computed(() => props.items ?? paused.tasks.filter(item => item.owner === props.owner))
</script>

<style scoped>
.paused-tasks {
  max-height: 35vh;
  overflow: auto;
  border: 1px solid var(--el-border-color);
  border-radius: var(--radius-chip);
  color: var(--el-text-color-regular);
  background: var(--surface-card, var(--el-bg-color));
}

.paused-tasks--floating {
  position: fixed;
  right: 20px;
  bottom: 20px;
  z-index: 2000;
  width: min(380px, calc(100vw - 40px));
  box-shadow: var(--surface-shadow);
}

.paused-tasks__row,
.paused-tasks__row > div {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.paused-tasks__row {
  justify-content: space-between;
  padding: 10px 12px;
  overflow-wrap: anywhere;
  font-size: 13px;
}
</style>
