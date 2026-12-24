<template>
  <!-- The familiar of a kind, large, on its cushion. For the eye only. -->
  <span class="figure" :class="{ 'figure--away': state === 'away' }" aria-hidden="true">
    <i class="figure__cushion" />
    <img :src="picture" alt="" draggable="false" decoding="async">
    <KindTag :kind="kind" class="figure__tag" />
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import KindTag from './KindTag.vue'
import { figureOf } from '../sprites'
import { poseFor } from '../summon/kindRow'
import type { KindState } from '../summon/kindRow'

/** `--fig` makes it larger or smaller than 300 by 176. */
const props = defineProps<{ kind: string; state: KindState }>()
const picture = computed(() => figureOf(poseFor(props.state)))
</script>

<style scoped>
.figure { position: relative; display: block; width: calc(var(--fig, 1) * 300px); height: calc(var(--fig, 1) * 176px); }
.figure__cushion {
  position: absolute; left: 10%; right: 10%; bottom: 0; height: calc(var(--fig, 1) * 92px); border-radius: 50%;
  background: color-mix(in srgb, var(--nk-lit-a) 16%, transparent); box-shadow: inset 0 0 0 1.5px color-mix(in srgb, var(--nk-lit-a) 55%, transparent);
}
.figure img { position: absolute; left: calc(var(--fig, 1) * 10px); top: calc(var(--fig, 1) * -58px); width: calc(var(--fig, 1) * 280px); user-select: none; filter: drop-shadow(0 6px 6px rgb(43 77 112 / .14)); }
.figure--away img { opacity: .78; }
.figure__tag { position: absolute; right: calc(var(--fig, 1) * 34px); bottom: calc(var(--fig, 1) * 30px); min-width: 38px; height: 24px; padding: 0 6px; border-radius: 8px; font-size: 14.5px; }
</style>
<style>
[data-theme="dark"] .figure__cushion { background: rgb(190 186 255 / .07); box-shadow: inset 0 0 0 1.5px rgb(190 186 255 / .3); }
[data-theme="dark"] .figure img { filter: none; }
</style>
