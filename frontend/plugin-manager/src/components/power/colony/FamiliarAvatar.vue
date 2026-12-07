<template>
  <Figure v-bind="props" />
</template>

<script lang="ts">
let loadedFigure: (typeof import('./figure/FamiliarFigure.vue'))['default'] | undefined
</script>

<script setup lang="ts">
import { defineAsyncComponent, defineComponent, h } from 'vue'
import type { CatLook } from './activity'
import ColonyFigure from './ColonyFigure.vue'

const props = defineProps<{
  avatar: string
  look: CatLook
  leader: boolean
  dragging?: boolean
  lean?: number
}>()
const Fallback = defineComponent(
  () => () =>
    h(ColonyFigure, {
      avatar: props.avatar,
      look: props.look === 'landing' || props.look === 'resolving' ? 'working' : props.look,
      leader: props.leader,
      style: {
        display: 'block',
        margin: '0 auto',
        ...(props.look === 'unborn' ? { opacity: 0.45, filter: 'grayscale(1)' } : {}),
      },
    })
)
const Figure =
  loadedFigure ??
  defineAsyncComponent({
    loader: async () => {
      const module = await import('./figure/FamiliarFigure.vue')
      loadedFigure = module.default
      return loadedFigure
    },
    loadingComponent: Fallback,
    errorComponent: Fallback,
    delay: 0,
    timeout: 15000,
  })
</script>
