<template>
  <p class="still" :data-still="still.kind" data-testid="still"><i class="nk-star" /><SaidText :text="words" /></p>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import SaidText from './SaidText.vue'
import type { Still } from '../journal/still'
import { useWords } from '../words'

/** Nothing is heard of it for a while, or it is at one step for long. In whole minutes: nobody need watch it count. */
const props = defineProps<{ still: Still }>()
const { t, n, said } = useWords()
const words = computed(() => {
  const { kind, minutes } = props.still
  const time = minutes < 60 ? n('turn.minutes', minutes) : t('time.hoursMinutes', { hours: Math.floor(minutes / 60), minutes: minutes % 60 })
  return said(kind === 'step' ? 'turn.longStep' : 'turn.quiet', { time })
})
</script>

<style scoped>
/* As large as what it did, and no warning: nothing went wrong that anybody knows of. */
.still { display: inline-flex; align-items: center; gap: 8px; margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.still .nk-star { width: 10px; height: 10px; color: var(--nk-ink-3); }
.still[data-still="step"] .nk-star { color: var(--nk-primary); }
</style>
