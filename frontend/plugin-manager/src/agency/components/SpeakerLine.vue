<template>
  <div class="who">
    <!-- Of another program that nobody of the house works in: its letters, and no figure. -->
    <span v-if="!row.preset" class="who__kind"><KindTag :kind="row.runtime" /></span>
    <FamiliarBadge v-else size="lg" :avatar="row.avatar" :preset="row.preset" :runtime="row.runtime" :pose="live ? poseOf(row) : 'idle'" />
    <span class="who__name">{{ row.preset ? row.name : kindOf(row.runtime).full }}</span>
    <span class="who__time">{{ momentWords(at, now, locale) }}</span>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import FamiliarBadge from './FamiliarBadge.vue'
import KindTag from './KindTag.vue'
import { momentWords } from '../format'
import type { SessionRow } from '../journal/types'
import { kindOf } from '../kinds'
import { poseOf } from '../sessions/status'
import { useNow } from '../useNow'

/** Whose words and work come next: at the start of a turn, and again after somebody else spoke in the middle of it. */
defineProps<{ row: SessionRow; at: number; live: boolean }>()
const { locale } = useI18n()
const now = useNow()
</script>

<style scoped>
.who__kind { position: relative; display: grid; place-items: center; width: 34px; height: 34px; border-radius: 50%; background: var(--nk-card); box-shadow: 0 0 0 .75px var(--nk-card-edge); }
.who__kind > * { position: static; }
.who { display: flex; align-items: center; gap: 10px; }
.who__name { font: var(--nk-type-row); font-size: var(--nk-fs-sm); letter-spacing: var(--nk-type-row-track); color: var(--nk-ink); }
.who__time { font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; color: var(--nk-ink-3); }
</style>
