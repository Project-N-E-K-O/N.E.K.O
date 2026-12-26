<template>
  <!-- One line, as the one about the allowance: asked once, where something was just handed over. -->
  <div class="ask nk-surface-enter" role="status" data-testid="notice-ask">
    <NekoIcon :icon="iconBell" :size="15" class="ask__sign" />
    <span class="ask__said">{{ t('rail.notice.ask') }}</span>
    <button type="button" class="ask__do" data-testid="notice-yes" @click="turn(true)">{{ t('rail.notice.yes') }}</button>
    <button type="button" class="nk-winbtn ask__x" :aria-label="t('rail.notice.no')" :title="t('rail.notice.no')" data-testid="notice-no" @click="putAway"><NekoIcon :icon="iconX" :size="13" /></button>
  </div>
</template>

<script setup lang="ts">
import { iconBell, iconX } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { useWords } from '../words'
import { useNoticeChoice } from './notice'

/** Whether the system may tell them when it is over. The browser asks once more itself. */
const { t } = useWords()
const { turn, putAway } = useNoticeChoice()
</script>

<style scoped>
.ask { display: flex; align-items: center; gap: 8px; min-height: 36px; margin-bottom: 6px; padding: 0 6px 0 18px; }
.ask__said { flex: 1; min-width: 0; overflow-wrap: anywhere; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.ask__sign { flex: none; color: var(--nk-ink-2); }
.ask__do { flex: none; height: 28px; padding: 0 10px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-primary-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); white-space: nowrap; }
.ask__do:hover { background: var(--nk-primary-soft); }
.ask__x { flex: none; width: 26px; height: 26px; color: var(--nk-ink-3); }
</style>
