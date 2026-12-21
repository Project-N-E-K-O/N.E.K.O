<template>
  <div ref="box" class="reply"><ProseText :text="text" /></div>
</template>

<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import { motionSuppressed } from '@/motion/runtime'
import ProseText from './ProseText'

/** What it says. The words being written and the words as they are kept are one and the same block. */
const props = defineProps<{ text: string; draft: boolean }>()
const box = ref<HTMLElement | null>(null)
const EVEN_OUT_MS = 120
// Kept, the text may differ from what was pushed (something was missed): the difference in height is evened out.
watch(() => props.draft, async (draft, before) => {
  const el = box.value
  if (draft || !before || !el) return
  const from = el.offsetHeight
  await nextTick()
  const to = el.offsetHeight
  if (Math.abs(to - from) < 2 || motionSuppressed() || !el.animate) return
  el.animate([{ height: `${from}px`, overflow: 'clip' }, { height: `${to}px`, overflow: 'clip' }], { duration: EVEN_OUT_MS, easing: 'ease-out' })
}, { flush: 'pre' })
</script>
