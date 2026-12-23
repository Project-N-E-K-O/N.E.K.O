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

const props = defineProps<{ kind: string; state: KindState }>()
const picture = computed(() => figureOf(poseFor(props.state)))
</script>

<style scoped>
.figure { position: relative; display: block; width: 300px; height: 176px; }
.figure__cushion {
  position: absolute; left: 30px; right: 30px; bottom: 0; height: 92px; border-radius: 50%;
  background: color-mix(in srgb, var(--nk-lit-a) 16%, transparent); box-shadow: inset 0 0 0 1.5px color-mix(in srgb, var(--nk-lit-a) 55%, transparent);
}
.figure img { position: absolute; left: 10px; top: -58px; width: 280px; user-select: none; filter: drop-shadow(0 6px 6px rgb(43 77 112 / .14)); }
.figure--away img { opacity: .78; }
.figure__tag { position: absolute; right: 34px; bottom: 30px; min-width: 38px; height: 24px; padding: 0 6px; border-radius: 8px; font-size: 14.5px; }
</style>
<style>
[data-theme="dark"] .figure__cushion { background: rgb(190 186 255 / .07); box-shadow: inset 0 0 0 1.5px rgb(190 186 255 / .3); }
[data-theme="dark"] .figure img { filter: none; }
</style>
