<template>
  <!-- How a kind stands, in the words of the page it is chosen on, and why where something is wrong with it. -->
  <span class="ksw" :class="`ksw--${toneOf(state)}`"><i class="nk-status-dot" /><span>{{ stateWords(state, words) }}</span><small v-if="why" :title="why">{{ why }}</small></span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { stateOf, stateWords, toneOf, whyWords } from '@/agency/summon/kindRow'
import type { KindRow } from '@/agency/summon/kindRow'
import { useWords } from '@/agency/words'

const props = defineProps<{ row: KindRow }>()
const words = useWords()
const state = computed(() => stateOf(props.row))
const why = computed(() => whyWords(props.row, words))
</script>

<style scoped>
.ksw { display: inline-flex; align-items: center; gap: 10px; min-width: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); white-space: nowrap; }
.ksw .nk-status-dot { flex: none; width: 8px; height: 8px; --d: var(--nk-dot-off); background: var(--d); box-shadow: 0 0 0 3px color-mix(in srgb, var(--d) 22%, transparent); }
.ksw--ok .nk-status-dot { --d: var(--nk-dot-ok); }
.ksw--warn .nk-status-dot { --d: var(--nk-dot-warn); }
.ksw--warn { color: var(--nk-warn); }
.ksw small { min-width: 0; overflow: hidden; text-overflow: ellipsis; font: inherit; }
</style>
