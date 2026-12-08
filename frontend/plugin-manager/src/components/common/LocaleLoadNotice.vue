<template>
  <div
    v-if="localeLoadState.pending || localeLoadState.error"
    class="locale-load-notice"
    role="status"
    data-testid="locale-load-notice"
  >
    <span v-if="localeLoadState.pending"
      >{{ t('common.languageLoading') }} ({{ localeLoadState.pending }})</span
    >
    <template v-else>
      <span>{{ t('common.languageLoadFailed') }}</span>
      <button
        v-if="!localeLoadState.reloadRequired"
        type="button"
        data-testid="locale-retry"
        @click="retryLocale()"
      >
        {{ t('common.languageRetry') }}
      </button>
      <button type="button" data-testid="locale-reload" @click="reloadLocalePage">
        {{ t('common.languageReload') }}
      </button>
    </template>
  </div>
</template>
<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { localeLoadState, retryLocale, reloadLocalePage } from '@/i18n'
const { t } = useI18n()
</script>
<style scoped>
.locale-load-notice {
  position: fixed;
  right: var(--nk-s-4);
  bottom: var(--nk-s-4);
  z-index: 12001;
  max-width: min(440px, calc(100vw - 32px));
  padding: var(--nk-s-3) var(--nk-s-4);
  display: flex;
  gap: var(--nk-s-2);
  flex-wrap: wrap;
  align-items: center;
  background: var(--nk-surface-solid);
  color: var(--nk-ink);
  border: var(--nk-stroke) solid var(--nk-line-strong);
  border-radius: var(--nk-r-ctl);
  box-shadow: var(--nk-shadow-2);
  font-size: var(--nk-fs-sm);
}
button {
  cursor: pointer;
  padding: 4px 12px;
  border: var(--nk-stroke) solid var(--nk-edge);
  border-radius: var(--nk-r-pill);
  background: var(--nk-surface-2);
  color: var(--nk-primary-ink-base);
  font-family: var(--nk-font);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  letter-spacing: calc(var(--nk-ls, 1) * .1em);
  transition:
    background-color var(--nk-t-base) var(--nk-ease),
    border-color var(--nk-t-base) var(--nk-ease),
    box-shadow var(--nk-t-base) var(--nk-ease),
    filter var(--nk-t-base) var(--nk-ease),
    transform var(--nk-t-fast) var(--nk-ease);
}
button:hover {
  background: var(--nk-secondary-bg-hover);
  border-color: var(--nk-primary);
  filter: var(--nk-soft-btn-filter-hover);
  box-shadow: var(--nk-hover-ring);
}
button:active {
  transform: scale(var(--nk-press));
}
@media (prefers-reduced-motion: reduce) {
  button {
    transition: none;
  }
}
</style>
