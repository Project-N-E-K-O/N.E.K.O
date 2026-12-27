<template>
  <FamiliarPlaceholder
    v-if="failed"
    :avatar="avatar"
    :look="look"
    :leader="leader"
    :dragging="dragging"
    :size="size"
  />
  <span
    v-else
    class="figure sprite"
    :class="[
      `figure--${look}`,
      `pose-${pose}`,
      { 'figure--lead': leader && !size, 'figure--sized': !!size, 'is-clone': clone, 'is-held': dragging, 'is-released': released, 'is-standing': !!stands },
    ]"
    :data-avatar="clone ? 'shadow' : role"
    :data-role="role"
    :data-state="pose"
    :data-delivery="['landing', 'resolving', 'held', 'unlanded'].includes(look) ? look : undefined"
    :style="style"
    aria-hidden="true"
  >
    <span class="visual-stack">
      <span class="rig-canvas">
        <span class="ground-shadow" />
        <span class="body-motion">
          <span
            v-for="layer in moving"
            :key="`${pose}:${layer.key}`"
            class="layer"
            :class="[layer.group, layer.part, layer.className]"
            :style="{ transformOrigin: layer.origin }"
            :data-part="layer.part"
          >
            <img
              :src="layer.src"
              :style="{ transform: layer.matrix, clipPath: layer.clip }"
              :data-layer="layer.part === 'body' ? 'base' : layer.part"
              alt=""
              :draggable="false"
              @error="failedSources.add(layer.src)"
            />
          </span>
        </span>
        <span
          v-for="layer in grounded"
          :key="`${pose}:${layer.key}`"
          class="layer paper"
          :class="layer.part"
          :style="{ transformOrigin: layer.origin }"
          :data-part="layer.part"
        >
          <img
            :src="layer.src"
            :style="{ transform: layer.matrix }"
            alt=""
            :draggable="false"
            @error="failedSources.add(layer.src)"
          />
        </span>
      </span>
    </span>
  </span>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue'
import type { CatLook } from '../activity'
import { POSES, WORK_SECONDS, professionOf } from './familiarArt'
import type { ArtPose } from './familiarArt'
import { familiarRig } from './familiarRig'
import FamiliarPlaceholder from './FamiliarPlaceholder.vue'

const props = withDefaults(
  defineProps<{
    avatar: string
    profession?: string
    look: CatLook
    leader: boolean
    dragging?: boolean
    lean?: number
    successCue?: string
    successEnabled?: boolean
    /** Drawn this many pixels square (the colony's canvas); 42, or 54 for a leader, otherwise. */
    size?: number
    /** How large it is shown on the screen where that differs from `size` (scaled down): its marks are sized for that. */
    shownAt?: number
    /** Drawn in this pose, whatever its look: a picture of one that stands on its own, outside the colony. */
    stands?: ArtPose
  }>(),
  { dragging: false, lean: 0, successCue: '', successEnabled: true }
)
const failedSources = ref(new Set<string>())
const released = ref(false)
const celebrating = ref(false)
let releaseTimer: ReturnType<typeof setTimeout> | undefined
let successTimer: ReturnType<typeof setTimeout> | undefined
let pendingTimer: ReturnType<typeof setTimeout> | undefined
let pendingCue = ''
const phase = `${-((Array.from(useId()).reduce((sum, char) => sum + char.charCodeAt(0), 0) * 1.37) % 6.8)}s`
const clone = computed(() => props.avatar === 'shadow')
const role = computed(() =>
  clone.value
    ? (professionOf(props.profession) ?? 'general')
    : (professionOf(props.avatar) ?? professionOf(props.profession) ?? 'general')
)
const pose = computed(() =>
  props.dragging ? 'dragging' : celebrating.value ? 'success' : (props.stands ?? POSES[props.look])
)
const drawnAt = computed(() => props.size || (props.leader ? 54 : 42))
const layers = computed(() =>
  familiarRig(role.value, clone.value, pose.value, props.shownAt || drawnAt.value)
)
const failed = computed(() => layers.value.some(layer => failedSources.value.has(layer.src)))
const grounded = computed(() =>
  pose.value === 'unlanded' ? layers.value.filter((l) => l.group === 'paper') : []
)
const moving = computed(() =>
  pose.value === 'unlanded' ? layers.value.filter((l) => l.group !== 'paper') : layers.value
)
const style = computed(() => ({
  ...(props.size ? { width: `${props.size}px`, height: `${props.size}px` } : {}),
  '--canvas-scale': drawnAt.value / 256,
  '--drag-lean': `${props.lean}deg`,
  '--phase': phase,
  '--work-period': `${clone.value ? 3.2 : WORK_SECONDS[role.value]}s`,
}))
function stopSuccess() {
  clearTimeout(successTimer)
  clearPendingSuccess()
  celebrating.value = false
}
function clearPendingSuccess() {
  clearTimeout(pendingTimer)
  pendingCue = ''
}
const canCelebrate = () => ['idle', 'working', 'landing', 'resolving'].includes(props.look)
function playPendingSuccess() {
  if (!pendingCue || !props.successEnabled || props.dragging || !canCelebrate()) return
  pendingCue = ''
  clearTimeout(pendingTimer)
  celebrating.value = true
  successTimer = setTimeout(() => {
    celebrating.value = false
  }, 1950)
}
watch(
  () => [props.avatar, props.profession],
  () => {
    failedSources.value.clear()
  }
)
watch(
  () => props.successCue,
  (cue) => {
    // Expiring a pending cue must not cut short an animation already playing.
    if (!cue) {
      clearPendingSuccess()
      return
    }
    stopSuccess()
    if (!props.successEnabled || props.dragging) return
    pendingCue = cue
    pendingTimer = setTimeout(() => { pendingCue = '' }, 2200)
    playPendingSuccess()
  },
  { immediate: true }
)
watch(() => props.successEnabled, enabled => {
  if (!enabled) stopSuccess()
})
watch(
  () => props.look,
  () => {
    if (celebrating.value && !canCelebrate()) stopSuccess()
    else playPendingSuccess()
  }
)
watch(
  () => props.dragging,
  (dragging, wasDragging) => {
    clearTimeout(releaseTimer)
    stopSuccess()
    released.value = !dragging && wasDragging
    if (released.value)
      releaseTimer = setTimeout(() => {
        released.value = false
      }, 480)
  }
)
onBeforeUnmount(() => {
  clearTimeout(releaseTimer)
  clearTimeout(successTimer)
  clearTimeout(pendingTimer)
})
</script>

<style scoped src="./familiarMotion.css"></style>
