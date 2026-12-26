<template>
  <!-- Asked once, where something was just handed over. -->
  <HeedLine :said="t('rail.notice.ask')" :bad="false" closes :sign="iconBell" :away="t('rail.notice.no')" data-testid="notice-ask" @close="putAway">
    <button type="button" class="ask" data-testid="notice-yes" @click="turn(true)">{{ t('rail.notice.yes') }}</button>
  </HeedLine>
</template>

<script setup lang="ts">
import { iconBell } from 'virtual:neko-icons'
import HeedLine from '../components/HeedLine.vue'
import { useWords } from '../words'
import { useNoticeChoice } from './notice'

/** Whether the system may tell them when it is over. The browser asks once more itself. */
const { t } = useWords()
const { turn, putAway } = useNoticeChoice()
</script>

<style scoped>
.ask { flex: none; height: 28px; padding: 0 10px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-primary-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); white-space: nowrap; }
.ask:hover { background: var(--nk-primary-soft); }
</style>
