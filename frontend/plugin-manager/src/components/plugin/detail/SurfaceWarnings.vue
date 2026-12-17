<template>
  <!-- What is wrong with how the plugin declares its own pages. -->
  <div v-if="warnings.length" class="surface-warnings" role="note" data-testid="surface-warnings">
    <p class="surface-warnings__lead"><i class="surface-warnings__dot" aria-hidden="true" />{{ t('plugins.ui.surfaceWarnings') }}</p>
    <ul class="surface-warnings__list">
      <li v-for="warning in warnings" :key="`${warning.path}:${warning.code}:${warning.message}`">
        <code>{{ warning.path }}</code>
        <span>{{ warning.message }}</span>
      </li>
    </ul>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import type { PluginUiWarning } from '@/types/api'

defineProps<{ warnings: readonly PluginUiWarning[] }>()
const { t } = useI18n()
</script>

<style scoped>
.surface-warnings { margin-top: var(--nk-s-3); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.surface-warnings__lead { display: flex; align-items: center; gap: 10px; margin: 0; color: var(--nk-ink); }
.surface-warnings__dot { flex: none; width: 8px; height: 8px; border-radius: 50%; background: var(--nk-dot-warn); }
.surface-warnings__list { margin: 6px 0 0; padding: 0 0 0 18px; list-style: none; }
.surface-warnings__list li { line-height: 1.7; overflow-wrap: anywhere; }
.surface-warnings__list code { margin-inline-end: var(--nk-s-2); font-family: var(--nk-font-mono); letter-spacing: 0; color: var(--nk-ink); }
</style>
