<template>
  <div class="header__actions">
    <LanguageSwitcher />
    <button
      type="button"
      class="header-btn nk-winbtn"
      :title="themeToggleLabel"
      :aria-label="themeToggleLabel"
      :aria-pressed="isDark"
      data-testid="theme-switcher"
      @click="toggleDarkMode"
    >
      <el-icon :size="16"><Sunny v-if="isDark" /><Moon v-else /></el-icon>
    </button>
    <button
      type="button"
      class="header-btn nk-winbtn"
      :disabled="refreshing"
      :title="$t('common.refresh')"
      :aria-label="$t('common.refresh')"
      @click="handleRefresh"
    >
      <el-icon :size="16" :class="{ 'spin': refreshing }"><Refresh /></el-icon>
    </button>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Refresh, Sunny, Moon } from '@element-plus/icons-vue'
import { PluginDataRefreshError, usePluginStore } from '@/stores/plugin'
import { ElMessage } from 'element-plus'
import LanguageSwitcher from '@/components/common/LanguageSwitcher.vue'
import { useDarkMode } from '@/composables/useDarkMode'

const pluginStore = usePluginStore()
const { t } = useI18n()
const refreshing = ref(false)
const { isDark, toggleDarkMode } = useDarkMode()

const themeToggleLabel = computed(() =>
  isDark.value ? t('common.switchToLight') : t('common.switchToDark'),
)

async function handleRefresh() {
  if (refreshing.value) return
  refreshing.value = true
  try {
    const [data, status] = await Promise.allSettled([
      pluginStore.refreshLoadedPluginData(),
      pluginStore.fetchPluginStatus(),
    ])
    const dataUpdated = data.status === 'fulfilled'
    const dataPartiallyUpdated = data.status === 'rejected'
      && data.reason instanceof PluginDataRefreshError
      && data.reason.successfulRequests > 0
    const statusUpdated = status.status === 'fulfilled' && status.value === 'applied'
    const statusSuperseded = status.status === 'fulfilled' && status.value === 'superseded'
    // `superseded` confirms a newer query has already applied successfully.
    if (dataUpdated && statusSuperseded) return
    if (dataUpdated && statusUpdated) ElMessage.success(t('messages.operationSuccess'))
    else if (dataUpdated || dataPartiallyUpdated || statusUpdated || statusSuperseded) ElMessage.warning(t('messages.refreshPartialFailure'))
    else ElMessage.error(t('messages.operationFailed'))
  } finally {
    refreshing.value = false
  }
}
</script>

<style scoped>
.header__actions {
  display: flex;
  align-items: center;
  gap: 4px;
  -webkit-app-region: no-drag;
}

.header-btn:disabled {
  opacity: .45;
  pointer-events: none;
}

.spin {
  display: inline-block;
  animation: spin-rotate 0.8s linear infinite;
}

@keyframes spin-rotate {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}

@media (prefers-reduced-motion: reduce) {
  .spin { animation: none; }
}
</style>
