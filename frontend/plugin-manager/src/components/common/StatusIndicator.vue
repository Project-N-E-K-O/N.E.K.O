<template>
  <div class="status-indicator">
    <el-tag
      :type="tagType"
      :effect="effect"
      size="small"
      :class="['status-tag', `status-${status}`]"
      :style="{ '--status-color': statusColor }"
    >
      <span class="status-dot" aria-hidden="true"></span>
      <span class="nk-capbox">{{ statusText }}</span>
    </el-tag>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { STATUS_COLORS, STATUS_TEXT_KEYS, PluginStatus } from '@/utils/constants'

interface Props {
  status: PluginStatus | string
  effect?: 'dark' | 'light' | 'plain'
}

const props = withDefaults(defineProps<Props>(), {
  effect: 'light'
})

const { t } = useI18n()

const statusColor = computed(() => {
  return STATUS_COLORS[props.status as PluginStatus] || STATUS_COLORS[PluginStatus.STOPPED]
})

const statusText = computed(() => {
  return t(STATUS_TEXT_KEYS[props.status as PluginStatus] || 'common.unknown')
})

const tagType = computed(() => {
  switch (props.status) {
    case PluginStatus.RUNNING:
      return 'success'
    case PluginStatus.STOPPED:
      return 'info'
    case PluginStatus.CRASHED:
    case PluginStatus.LOAD_FAILED:
      return 'danger'
    case PluginStatus.LOADING:
    case PluginStatus.PENDING:
    case PluginStatus.DEPENDENCIES_PENDING:
      return 'warning'
    case PluginStatus.DISABLED:
      return 'info'
    default:
      return 'info'
  }
})
</script>

<style scoped>
.status-indicator {
  display: inline-flex;
  align-items: center;
}

.status-tag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border-color: transparent;
}

.status-tag :deep(.el-tag__content) {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  display: inline-block;
  flex-shrink: 0;
  background: var(--nk-dot-off);
}

.status-running .status-dot {
  background: var(--nk-dot-ok);
}

.status-loading .status-dot,
.status-pending .status-dot,
.status-dependencies_pending .status-dot {
  background: var(--nk-dot-warn);
}

.status-crashed .status-dot,
.status-load_failed .status-dot {
  background: var(--nk-danger);
}

.status-stopped .status-dot,
.status-disabled .status-dot {
  background: var(--nk-dot-off);
}
</style>
