<template>
  <span
    class="run-status"
    :style="{ '--run-status-color': colorVar }"
    :title="status"
  >
    <span class="nk-capbox">{{ t(runStatusKey(status)) }}</span>
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { RUN_STATUS_TONES, runStatusKey } from '@/utils/runDisplay'

const props = defineProps<{ status: string }>()
const { t } = useI18n()

const TONE_COLOR_VARS: Record<string, string> = {
  primary: 'var(--nk-primary-ink)',
  success: 'var(--nk-ok)',
  warning: 'var(--nk-warn)',
  danger: 'var(--nk-danger)',
  info: 'var(--nk-ink-2)',
}

const colorVar = computed(() => {
  const tone = Object.hasOwn(RUN_STATUS_TONES, props.status) ? RUN_STATUS_TONES[props.status] : 'info'
  return TONE_COLOR_VARS[tone] ?? 'var(--nk-ink-2)'
})
</script>

<style scoped>
.run-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--run-status-color);
  font: var(--nk-type-note);
  font-weight: 500;
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.4;
  overflow-wrap: break-word;
  min-width: 0;
}

/* Two lines where the column is too narrow for one, broken between words only. Japanese has no spaces to break at:
   whole, its longest state would leave the entry's name no room on a phone. */
.run-status:not(:lang(ja)) {
  word-break: keep-all;
}

.run-status::before {
  content: '';
  width: 7px;
  height: 7px;
  flex-shrink: 0;
  border-radius: 50%;
  background: currentColor;
}
</style>
