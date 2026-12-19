<template>
  <div
    class="loading-spinner"
    v-if="loading"
    role="status"
    aria-live="polite"
    :aria-busy="loading"
    :aria-label="text || t('common.loading')"
  >
    <el-icon class="is-loading" aria-hidden="true">
      <SpinnerIcon />
    </el-icon>
    <span v-if="text" class="loading-text nk-capbox">{{ text }}</span>
    <span v-else class="sr-only">{{ t('common.loading') }}</span>
  </div>
</template>

<script setup lang="ts">
import { iconSpinner } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { useI18n } from 'vue-i18n'
const SpinnerIcon = nekoElIcon(iconSpinner)

interface Props {
  loading: boolean
  text?: string
}

defineProps<Props>()
const { t } = useI18n()
</script>

<style scoped>
.loading-spinner {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--nk-s-2);
  padding: var(--nk-s-5);
  color: var(--nk-primary-ink);
}

.loading-text {
  font-size: var(--nk-fs-sm);
  color: var(--nk-ink-2);
}

.is-loading {
  animation: rotating 2s linear infinite;
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

@keyframes rotating {
  0% {
    transform: rotate(0deg);
  }
  100% {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .is-loading {
    animation: none;
  }
}
</style>
