<template>
  <ol class="steps">
    <li v-for="(step, index) in steps" :key="index" class="steps__one" :data-step="step.status" :aria-current="step.status === 'in_progress' ? 'step' : undefined">
      <i class="nk-pawmark steps__mark" :class="{ 'is-on': step.status === 'completed' }" aria-hidden="true" /><span class="steps__text" @pointerenter="titleWhenCut">{{ step.text }}</span>
    </li>
  </ol>
</template>

<script setup lang="ts">
import { titleWhenCut } from '@/utils/cutTitle'
import type { PlanEntry } from '../journal/types'

/** Its own list. Done: a lit square with a paw in it. The one it is at: an empty square with light around it. `whole`: no step is cut to one line. */
defineProps<{ steps: PlanEntry['steps'] }>()
</script>

<style scoped>
.steps { display: grid; row-gap: 9px; margin: 0; padding: 0; list-style: none; }
.steps__one { display: grid; grid-template-columns: 20px minmax(0, 1fr); align-items: center; column-gap: 10px; min-height: 20px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.steps__text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.steps__one[data-step="in_progress"] { color: var(--nk-ink); }
.steps__one[data-step="in_progress"] .steps__mark { border-color: var(--nk-primary); box-shadow: 0 0 0 4px var(--nk-primary-soft); }
</style>
