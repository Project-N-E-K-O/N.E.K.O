<template>
  <span class="sheet" :style="{ '--sheet': `var(--nk-cat-${look.color})` }"><NekoIcon :icon="look.icon" /></span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { lookOf } from './files'

/** What kind of file it is, to be told at a glance: its picture on a ground of its color. */
const props = defineProps<{ name: string }>()
const look = computed(() => lookOf(props.name))
</script>

<style scoped>
.sheet { display: grid; place-items: center; width: var(--sheet-size, 36px); height: var(--sheet-size, 36px); border-radius: var(--nk-r-row); background: color-mix(in srgb, var(--sheet) 15%, transparent); color: var(--sheet); }
.sheet > .nk-icon { width: 58%; height: 58%; }
</style>
