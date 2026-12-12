<template>
  <Figure v-bind="props" />
</template>
<script lang="ts">
let loadedFigure: (typeof import('./figure/FamiliarFigure.vue'))['default'] | undefined
</script>
<script setup lang="ts">
import { defineAsyncComponent, defineComponent, h } from 'vue'
import type { CatLook } from './activity'
import FamiliarPlaceholder from './figure/FamiliarPlaceholder.vue'
const props = withDefaults(defineProps<{
  avatar: string
  profession?: string
  look: CatLook
  leader: boolean
  dragging?: boolean
  lean?: number
  successCue?: string
  successEnabled?: boolean
  /** Drawn this many pixels square, as the colony's canvas does (scaled from there); 42 or 54 otherwise. */
  size?: number
  /** How large it is shown on the screen where that differs from `size` (scaled down): its marks are sized for that. */
  shownAt?: number
}>(), { successEnabled: true })
const Fallback = defineComponent({
  inheritAttrs: false,
  setup: () => () => h(FamiliarPlaceholder, {
    avatar: props.avatar, look: props.look, leader: props.leader, dragging: props.dragging, size: props.size,
  }),
})
const Figure =
  loadedFigure ??
  defineAsyncComponent({
    loader: async () => {
      loadedFigure = (await import('./figure/FamiliarFigure.vue')).default
      return loadedFigure
    },
    loadingComponent: Fallback,
    errorComponent: Fallback,
    delay: 0,
    timeout: 15000,
  })
</script>
