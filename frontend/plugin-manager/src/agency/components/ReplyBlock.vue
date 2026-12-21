<template>
  <div ref="box" class="reply"><ProseText :text="text" /></div>
</template>

<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import ProseText from './ProseText'
import { glideOf } from '../glide'

/** What it says. The words being written and the words as they are kept are one and the same block. */
const props = defineProps<{ text: string; draft: boolean }>()
const box = ref<HTMLElement | null>(null)
const EVEN_OUT_MS = 120
// Kept, the text may differ from what was pushed (something was missed): the difference in height is evened out.
watch(() => props.draft, async (draft, before) => {
  const el = box.value
  if (draft || !before || !el) return
  const glide = glideOf(el)
  await nextTick()
  glide({ duration: EVEN_OUT_MS, easing: 'ease-out' }, { overflow: 'clip' })
}, { flush: 'pre' })
</script>
