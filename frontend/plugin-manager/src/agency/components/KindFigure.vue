<template>
  <!-- The familiar of a kind, large, on its cushion. For the eye only. -->
  <span class="figure" :class="{ 'figure--away': state === 'away' }" aria-hidden="true">
    <i class="figure__cushion" />
    <!-- The same familiar in layers, which moves; its picture until all of them are read, and where they cannot be. -->
    <span v-if="drawn && drawn.pose === pose" class="figure__rig"><component :is="drawn.figure" avatar="general" look="idle" :stands="pose" :leader="false" :size="256" /></span>
    <img v-else :src="picture" alt="" draggable="false" decoding="async">
    <KindTag :kind="kind" class="figure__tag" />
  </span>
</template>

<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import type { Component } from 'vue'
import KindTag from './KindTag.vue'
import { figureOf } from '../sprites'
import type { Pose } from '../sessions/status'
import { poseFor } from '../summon/kindRow'
import type { KindState } from '../summon/kindRow'

/** `--fig` makes it larger or smaller than 300 by 176. */
const props = defineProps<{ kind: string; state: KindState }>()
const pose = computed(() => poseFor(props.state))
const picture = computed(() => figureOf(pose.value))

/** The layered familiar, and the pose its pictures are read for. */
const drawn = shallowRef<{ figure: Component; pose: Pose } | null>(null)
watch(pose, async (wanted) => {
  try {
    const [figure, { familiarRig }] = await Promise.all([
      import('@/components/power/colony/figure/FamiliarFigure.vue'), import('@/components/power/colony/figure/familiarRig'),
    ])
    await Promise.all([...new Set(familiarRig('general', false, wanted, 256).map((layer) => layer.src))].map((src) => {
      const picture = new Image()
      picture.src = src
      return picture.decode()
    }))
    if (wanted === pose.value) drawn.value = { figure: figure.default, pose: wanted }
  } catch {
    // Its picture stands there, as it did meanwhile.
  }
}, { immediate: true })
</script>

<style scoped>
.figure { position: relative; display: block; width: calc(var(--fig, 1) * 300px); height: calc(var(--fig, 1) * 176px); }
.figure__cushion {
  position: absolute; left: 10%; right: 10%; bottom: 0; height: calc(var(--fig, 1) * 92px); border-radius: 50%;
  background: color-mix(in srgb, var(--nk-lit-a) 16%, transparent); box-shadow: inset 0 0 0 1.5px color-mix(in srgb, var(--nk-lit-a) 55%, transparent);
}
.figure > img { position: absolute; left: calc(var(--fig, 1) * 10px); top: calc(var(--fig, 1) * -58px); width: calc(var(--fig, 1) * 280px); user-select: none; filter: drop-shadow(0 6px 6px rgb(43 77 112 / .14)); }
.figure__rig { position: absolute; left: calc(var(--fig, 1) * 22px); top: calc(var(--fig, 1) * -46px); width: 256px; height: 256px; transform: scale(var(--fig, 1)); transform-origin: 0 0; filter: drop-shadow(0 6px 6px rgb(43 77 112 / .14)); }
/* It lies on a cushion, and how it is doing is said in words beside it: neither the ground's shadow nor the marks, only what goes with its sleep. */
.figure__rig :deep(.ground-shadow), .figure__rig :deep(.mark:not(.sleeping, .sleep-z, .spark)) { display: none; }
.figure--away > :is(img, .figure__rig) { opacity: .78; }
.figure__tag { position: absolute; right: calc(var(--fig, 1) * 34px); bottom: calc(var(--fig, 1) * 30px); min-width: 38px; height: 24px; padding: 0 6px; border-radius: 8px; font-size: 14.5px; }
.figure__tag.nk-ktag--mark { --nk-ktag-size: 44px; --nk-ktag-mark: 32px; min-width: 0; height: var(--nk-ktag-size); padding: 0; border-radius: 30%; }
</style>
<style>
[data-theme="dark"] .figure__cushion { background: rgb(190 186 255 / .07); box-shadow: inset 0 0 0 1.5px rgb(190 186 255 / .3); }
[data-theme="dark"] .figure > :is(img, .figure__rig) { filter: none; }
</style>
