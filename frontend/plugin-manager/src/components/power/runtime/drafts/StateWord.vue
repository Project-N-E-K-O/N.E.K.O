<template><span class="sw" :class="`sw--${tone}`"><i /><span><slot>{{ stateWords(row, long) }}</slot></span></span></template>
<script setup lang="ts">
import { computed } from 'vue'
import type { KindRow } from '@/agency/summon/kindRow'
import { stateOf, toneOf } from '@/agency/summon/kindRow'
import { stateWords } from './draft'
const props = withDefaults(defineProps<{ row: KindRow; long?: boolean }>(), { long: true })
const tone = computed(() => toneOf(stateOf(props.row)))
</script>
<style scoped>
.sw { display: inline-flex; align-items: center; gap: 10px; min-width: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); white-space: nowrap; }
.sw i { flex: none; width: 8px; height: 8px; border-radius: 50%; --d: var(--nk-dot-off); background: var(--d); box-shadow: 0 0 0 3px color-mix(in srgb, var(--d) 22%, transparent); }
.sw--ok i { --d: var(--nk-dot-ok); }
.sw--warn i { --d: var(--nk-dot-warn); }
.sw--warn { color: var(--nk-warn); }
.sw > span { overflow: hidden; text-overflow: ellipsis; }
</style>
