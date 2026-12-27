<template><span class="left" :class="{ 'left--low': low }" aria-hidden="true"><i :style="{ width: `${left}%` }" /></span></template>

<script setup lang="ts">
/** How much of something is left, as a thin line. The number stands beside it. */
defineProps<{ left: number; low?: boolean }>()
</script>

<style scoped>
.left { display: inline-block; width: var(--left-w, 64px); height: 5px; overflow: hidden; border-radius: 5px; background: color-mix(in srgb, var(--nk-ink-3) 26%, transparent); }
.left i { display: block; height: 100%; border-radius: inherit; background: var(--nk-primary); }
.left--low i { background: var(--nk-dot-warn); }
</style>
