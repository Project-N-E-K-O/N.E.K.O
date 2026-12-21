<template>
  <div class="logs-page" data-yui-guide-id="logs-page">
    <!-- Frameless briefing header matching Dashboard.vue cadence -->
    <header class="logs-hero" data-yui-guide-id="logs-card-header">
      <div class="logs-hero__main">
        <h1 class="logs-title" data-yui-guide-id="logs-title">
          <span class="nk-capbox">{{ isServerLog ? $t('logs.serverLogs') : $t('logs.pluginLogs') }}</span>
          <template v-if="!isServerLog && pluginId">
            <span class="logs-title__sep" aria-hidden="true">·</span>
            <span class="logs-title__plugin nk-capbox">{{ pluginId }}</span>
          </template>
        </h1>
      </div>

      <div class="logs-hero__actions">
        <el-button
          circle
          class="logs-hero__refresh"
          data-yui-guide-id="logs-refresh"
          :aria-label="$t('common.refresh')"
          :title="$t('common.refresh')"
          :loading="viewer?.loading"
          @click="viewer?.refresh()"
        >
          <el-icon v-if="!viewer?.loading" aria-hidden="true"><RefreshIcon /></el-icon>
        </el-button>
      </div>
    </header>

    <!-- Single unified glass surface card (no nested card-in-card) -->
    <section class="logs-surface nk-card" data-yui-guide-id="logs-card">
      <div class="logs-viewer-wrap" data-yui-guide-id="logs-viewer-wrap">
        <LogViewer ref="viewer" :plugin-id="pluginId" standalone />
      </div>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { iconRefresh } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { PANEL_HOST_MIN_HEIGHT } from '@/utils/constants'
import LogViewer from '@/components/logs/LogViewer.vue'
const RefreshIcon = nekoElIcon(iconRefresh)

const route = useRoute()
const viewer = ref<InstanceType<typeof LogViewer> | null>(null)

const pluginId = computed(() => (route.params.id as string) || '')
const isServerLog = computed(() => pluginId.value === '_server')
</script>

<style scoped>
.logs-page {
  padding: var(--content-padding);
  box-sizing: border-box;
  /* 面板用 height:100% 填满容器：这里提供确定高度（理由见 utils/constants.ts） */
  height: 100%;
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
  min-height: v-bind('PANEL_HOST_MIN_HEIGHT');
  min-width: 0;
}

.logs-hero {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
  padding: var(--nk-s-1) var(--nk-s-1) 0;
  flex-shrink: 0;
  min-width: 0;
}

.logs-hero__main {
  min-width: 0;
  flex: 1 1 auto;
}

.logs-title {
  margin: 0;
  display: inline-flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  font: var(--nk-type-page-title);
  letter-spacing: var(--nk-type-page-title-track);
  color: var(--nk-ink);
  max-width: 100%;
}

.logs-title__sep {
  color: var(--nk-ink-3);
  font-family: var(--nk-font);
  font-size: var(--nk-fs-md);
  letter-spacing: 0;
}

.logs-title__plugin {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-sm);
  font-weight: 400;
  letter-spacing: 0;
  color: var(--nk-ink-2);
  overflow-wrap: anywhere;
}

.logs-hero__actions {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  flex-shrink: 0;
}

.logs-hero__refresh {
  flex-shrink: 0;
}

.logs-surface {
  flex: 1 1 0;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  overflow: clip;
}

.logs-viewer-wrap {
  flex: 1 1 0;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

@media (max-width: 640px) {
  .logs-page {
    padding: var(--content-padding-compact);
    gap: var(--nk-s-3);
  }
}
</style>
