<template>
  <div class="who">
    <FamiliarBadge size="lg" :avatar="row.avatar" :preset="row.preset" :runtime="row.runtime" :pose="live ? poseOf(row) : 'idle'" />
    <span class="who__name">{{ row.name }}</span>
    <span class="who__time">{{ momentWords(at, now, locale) }}</span>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import FamiliarBadge from './FamiliarBadge.vue'
import { momentWords } from '../format'
import type { SessionRow } from '../journal/types'
import { poseOf } from '../sessions/status'
import { useNow } from '../useNow'

/** Whose words and work come next: at the start of a turn, and again after somebody else spoke in the middle of it. */
defineProps<{ row: SessionRow; at: number; live: boolean }>()
const { locale } = useI18n()
const now = useNow()
</script>

<style scoped>
.who { display: flex; align-items: center; gap: 10px; }
.who__name { font: var(--nk-type-row); font-size: var(--nk-fs-sm); letter-spacing: var(--nk-type-row-track); color: var(--nk-ink); }
.who__time { font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; color: var(--nk-ink-3); }
</style>
