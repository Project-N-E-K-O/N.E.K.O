<template>
  <span class="plugin-start-mode">
    <PowerIcon class="plugin-start-mode__icon" aria-hidden="true" />
    <span class="nk-capbox">{{ t('plugins.autoStart') }}</span>
  </span>
</template>

<script setup lang="ts">
import { iconPower } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { useI18n } from 'vue-i18n'
const PowerIcon = nekoElIcon(iconPower)

const { t } = useI18n()
</script>

<style scoped>
.plugin-start-mode {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-1);
  min-width: 0;
  max-width: 100%;
  min-height: var(--plugin-card-control-height, 22px);
  padding: 1px var(--nk-s-2);
  border: 1px solid color-mix(in srgb, var(--nk-primary) 35%, var(--nk-card-edge));
  border-radius: var(--nk-r-pill);
  background: var(--nk-surface-2);
  color: var(--nk-primary-ink);
  font: 500 var(--nk-fs-xs) / 1.4 var(--nk-font);
  letter-spacing: calc(var(--nk-ls, 1) * .06em);
}

.plugin-start-mode__icon {
  width: 1em;
  height: 1em;
  flex-shrink: 0;
}

.plugin-start-mode > span {
  min-width: 0;
  overflow-wrap: anywhere;
}
</style>
