<template>
  <!-- A small card flown out of what was pressed (`from`: where that is, seen from the card). Where the card
       stands is up to whoever shows it (position: absolute); usePopCard has its comings and goings. -->
  <section
    ref="card" class="pop-card" :class="`pop-card--${from}`" role="dialog"
    tabindex="-1" @keydown.esc.stop="emit('close', true)"
  >
    <slot />
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

defineProps<{
  /** To its left; or above it, over its start or its end. */
  from: 'left' | 'above-start' | 'above-end'
}>()
const emit = defineEmits<{ close: [back: boolean] }>()
const card = ref<HTMLElement | null>(null)
onMounted(() => card.value?.focus({ preventScroll: true }))
</script>

<style scoped>
.pop-card { box-sizing: border-box; width: 336px; padding: 18px 20px; border-radius: var(--nk-r-card); border: 1px solid var(--nk-line); background: var(--nk-surface-solid); color: var(--nk-ink); box-shadow: var(--nk-shadow-2); text-align: start; white-space: normal; cursor: default; -webkit-app-region: no-drag; }
.pop-card:focus { outline: none; }
.pop-card::before { content: ""; position: absolute; width: 10px; height: 10px; border: 1px solid var(--nk-line); border-width: 0 0 1px 1px; background: var(--nk-surface-solid); transform: rotate(45deg); }
.pop-card--left::before { left: -6px; top: 18px; }
.pop-card:is(.pop-card--above-start, .pop-card--above-end)::before { top: -6px; rotate: 90deg; }
.pop-card--above-start::before { left: var(--tip, 26px); }
.pop-card--above-end::before { right: 22px; }
</style>
