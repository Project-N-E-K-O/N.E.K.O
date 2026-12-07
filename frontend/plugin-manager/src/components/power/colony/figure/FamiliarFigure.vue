<template>
  <ColonyFigure
    v-if="!kind || failed"
    :avatar="avatar"
    :look="look === 'landing' || look === 'resolving' ? 'working' : look"
    :leader="leader"
    :style="look === 'unborn' ? { opacity: 0.45, filter: 'grayscale(1)' } : undefined"
  />
  <span
    v-else
    class="figure sprite"
    :class="[
      `figure--${look}`,
      `figure--${kind}`,
      `pose-${pose}`,
      {
        'figure--lead': leader,
        'is-clone': kind === 'shadow',
        'is-held': dragging,
        'is-released': released,
        conflict: look === 'resolving',
        'needs-user': look === 'held' || look === 'unlanded',
      },
    ]"
    :data-avatar="kind"
    :data-role="kind === 'shadow' ? 'boss' : kind"
    :data-delivery="DELIVERY_SYMBOLS[look] ? look : undefined"
    :style="{ '--drag-lean': `${lean}deg`, '--blink-offset': blinkOffset }"
    aria-hidden="true"
  >
    <span class="ground-shadow" />
    <span class="body-motion">
      <span class="visual-stack">
        <img
          :src="ART_LAYERS.base"
          class="shared-halo"
          alt=""
          :draggable="false"
          @error="failed = true"
        />
        <img
          :src="ART_LAYERS.base"
          class="base-image"
          data-layer="base"
          alt=""
          :draggable="false"
          @error="failed = true"
        />
        <span class="face-expression">
          <template v-for="side in ['left', 'right']" :key="side">
            <span class="eye-skin" :class="`eye-${side}`" />
            <span class="eye-ink">
              <img
                :src="ART_LAYERS.base"
                class="eye-open"
                :class="`eye-${side}`"
                alt=""
                :draggable="false"
                @error="failed = true"
              />
              <span class="eye-shut" :class="`eye-${side}`" />
            </span>
          </template>
        </span>
        <span v-for="part in ROLE_PARTS[kind]" :key="part" class="prop-motion" :data-part="part">
          <img
            :src="ART_LAYERS[part]"
            class="accessory"
            :data-layer="part"
            alt=""
            :draggable="false"
            @error="failed = true"
          />
        </span>
      </span>
    </span>
    <span class="fx zz"><i>z</i></span>
    <span class="fx dots"><i>·</i><i>·</i><i>·</i></span>
    <span class="fx parcel">{{ DELIVERY_SYMBOLS[look] }}</span>
    <span class="fx status-pin">+</span>
  </span>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue'
import ColonyFigure from '../ColonyFigure.vue'
import type { CatLook } from '../activity'
import { ART_LAYERS, DELIVERY_SYMBOLS, POSES, ROLE_PARTS } from './familiarArt'
import type { ArtAvatar } from './familiarArt'

const props = withDefaults(
  defineProps<{
    avatar: string
    look: CatLook
    leader: boolean
    dragging?: boolean
    lean?: number
  }>(),
  { dragging: false, lean: 0 }
)
const failed = ref(false)
const blinkOffset = `${-((Array.from(useId()).reduce((sum, char) => sum + char.charCodeAt(0), 0) * 1.37) % 6.8)}s`
const released = ref(false)
let releaseTimer: ReturnType<typeof setTimeout> | undefined
const kind = computed(() =>
  Object.hasOwn(ROLE_PARTS, props.avatar) ? (props.avatar as ArtAvatar) : null
)
const pose = computed(() => (props.dragging || released.value ? 'dragging' : POSES[props.look]))

watch(
  () => props.avatar,
  () => {
    failed.value = false
  }
)
watch(
  () => props.dragging,
  (dragging, wasDragging) => {
    clearTimeout(releaseTimer)
    released.value = !dragging && wasDragging
    if (released.value)
      releaseTimer = setTimeout(() => {
        released.value = false
      }, 650)
  }
)
onBeforeUnmount(() => clearTimeout(releaseTimer))
</script>

<style scoped src="./familiarMotion.css"></style>
