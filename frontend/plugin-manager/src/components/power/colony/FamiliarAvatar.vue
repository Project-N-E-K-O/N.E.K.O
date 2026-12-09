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
const props = defineProps<{
  avatar: string
  profession?: string
  look: CatLook
  leader: boolean
  dragging?: boolean
  lean?: number
  successCue?: string
}>()
const Fallback = defineComponent(() => () => h(FamiliarPlaceholder, props))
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
