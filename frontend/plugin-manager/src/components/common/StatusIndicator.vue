<template>
  <div class="status-indicator">
    <span
      :data-status-type="tagType"
      :class="['status-tag', `status-${status}`, statusToneClass]"
      :style="{ '--status-color': statusColor }"
    >
      <span class="status-dot" aria-hidden="true"></span>
      <span class="status-label nk-capbox">{{ statusText }}</span>
    </span>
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

const statusToneClass = computed(() => {
  switch (tagType.value) {
    case 'success':
      return 'nk-status--ok'
    case 'warning':
      return 'nk-status--warn'
    case 'danger':
      return 'nk-status--danger'
    default:
      return ''
  }
})
</script>

<style scoped>
.status-indicator {
  display: inline-flex;
  align-items: center;
  min-width: 0;
  max-width: 100%;
}

/* 对齐主仓 .nk-status 语义：8px 静止状态圆点 + 纯文字，无底色胶囊、无边框，双主题对比度 >= 4.5。 */
.status-tag {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  color: var(--nk-ink-2);
  font: 500 var(--nk-fs-sm) / 1.35 var(--nk-font);
  letter-spacing: var(--nk-type-note-track);
  min-width: 0;
  max-width: 100%;
}

.status-label {
  min-width: 0;
  overflow-wrap: anywhere;
}

.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  display: inline-block;
  flex-shrink: 0;
  background: var(--nk-dot-off);
}

.status-running {
  color: var(--nk-ok);
}

.status-running .status-dot {
  background: var(--nk-dot-ok);
  box-shadow: 0 0 0 3px var(--nk-ok-soft);
}

.status-loading,
.status-pending,
.status-dependencies_pending {
  color: var(--nk-warn);
}

.status-loading .status-dot,
.status-pending .status-dot,
.status-dependencies_pending .status-dot {
  background: var(--nk-dot-warn);
  box-shadow: 0 0 0 3px var(--nk-warn-soft);
}

.status-crashed,
.status-load_failed {
  color: var(--nk-danger);
}

.status-crashed .status-dot,
.status-load_failed .status-dot {
  background: var(--nk-danger);
  box-shadow: 0 0 0 3px var(--nk-danger-soft);
}

.status-stopped,
.status-disabled {
  color: var(--nk-ink-2);
}

.status-stopped .status-dot,
.status-disabled .status-dot {
  background: var(--nk-dot-off);
}
</style>
