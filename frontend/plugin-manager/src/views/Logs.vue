<template>
  <div class="logs-page" data-yui-guide-id="logs-page">
    <el-card data-yui-guide-id="logs-card">
      <template #header>
        <div class="card-header" data-yui-guide-id="logs-card-header">
          <span class="logs-title" data-yui-guide-id="logs-title">
            <span class="nk-star nk-star--mark nk-star--idle logs-title__star" aria-hidden="true" />
            <span class="nk-capbox">{{ isServerLog ? $t('logs.serverLogs') : $t('logs.pluginLogs') + ': ' + pluginId }}</span>
          </span>
          <el-button :icon="Refresh" data-yui-guide-id="logs-refresh" @click="viewer?.refresh()" :loading="viewer?.loading">
            {{ $t('common.refresh') }}
          </el-button>
        </div>
      </template>

      <div data-yui-guide-id="logs-viewer-wrap">
        <LogViewer ref="viewer" :plugin-id="pluginId" />
      </div>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { Refresh } from '@element-plus/icons-vue'
import { PANEL_HOST_MIN_HEIGHT } from '@/utils/constants'
import LogViewer from '@/components/logs/LogViewer.vue'

const route = useRoute()
const viewer = ref<InstanceType<typeof LogViewer> | null>(null)

const pluginId = computed(() => (route.params.id as string) || '')
const isServerLog = computed(() => pluginId.value === '_server')
</script>

<style scoped>
.logs-page {
  padding: 0;
  /* 面板用 height:100% 填满容器：这里提供确定高度（理由见 utils/constants.ts） */
  height: 100%;
  display: flex;
  flex-direction: column;
  min-height: v-bind('PANEL_HOST_MIN_HEIGHT');
}

.logs-page :deep(.el-card) {
  flex: 1 1 0;
  min-height: 0;
}

.logs-page :deep(.el-card__body) {
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.logs-page [data-yui-guide-id='logs-viewer-wrap'] {
  flex: 1 1 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--nk-s-3);
}

.logs-title {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  font: var(--nk-type-title);
  letter-spacing: var(--nk-type-title-track);
  color: var(--nk-ink);
  min-width: 0;
}

.logs-title__star {
  width: 14px;
  height: 14px;
}
</style>

