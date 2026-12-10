<template>
  <Bubble
    v-bind="props"
    @answer="emit('answer', $event)"
    @more="emit('more')"
    @close="emit('close')"
    @ready="emit('ready')"
  />
</template>

<script lang="ts">
let loadedBubble: (typeof import('./AskBubble.vue'))['default'] | undefined
</script>

<script setup lang="ts">
import { defineAsyncComponent, defineComponent, onBeforeUnmount, onMounted } from 'vue'
import type { BoardAsk } from '@/api/console'
import type { GivenAnswer } from '../ask'

const props = defineProps<{
  ask: BoardAsk
  name: string
  busy: string
  error: string
  below?: boolean
  shift?: number
  room?: number
  place?: string | null
  collapsible?: boolean
}>()
const emit = defineEmits<{
  answer: [given: GivenAnswer]
  more: []
  close: []
  ready: []
  unavailable: [question: string | undefined]
}>()
let disposed = false
const Unavailable = defineComponent({
  setup() {
    onMounted(() => {
      if (!disposed) emit('unavailable', props.ask.id)
    })
    return () => null
  },
})
const Bubble =
  loadedBubble ??
  defineAsyncComponent({
    loader: async () => {
      const module = await import('./AskBubble.vue')
      loadedBubble = module.default
      return loadedBubble
    },
    timeout: 15000,
    errorComponent: Unavailable,
  })
onBeforeUnmount(() => {
  disposed = true
})
</script>
