<template>
  <div class="nk-code" :class="{ 'nk-code--wrap': wrap }">
    <pre class="nk-code__body" :style="max ? { maxHeight: `${max}px` } : undefined" tabindex="0"><template v-if="pieces"><span v-for="(piece, index) in pieces" :key="index" :class="piece.class">{{ piece.text }}</span></template><template v-else>{{ text }}</template></pre>
    <slot />
  </div>
</template>

<script setup lang="ts">
import { shallowRef, watch } from 'vue'
import { highlight } from '../journal/highlight'
import type { CodePiece } from '../journal/highlight'

/** Code, or what a command printed: in colors where its language is known, plain until those are there. */
const props = withDefaults(defineProps<{ text: string; lang?: string; wrap?: boolean; max?: number }>(), { lang: '', wrap: false, max: 0 })
const pieces = shallowRef<CodePiece[] | null>(null)
let turn = 0
watch(() => [props.text, props.lang] as const, async ([text, lang]) => {
  const mine = ++turn
  if (!lang) { pieces.value = null; return }
  const found = await highlight(text, lang)
  // Code that is still being written: the last colors stay until the next are there, unless they are of other text.
  if (mine === turn) pieces.value = found
}, { immediate: true })
watch(() => props.text, (now, before) => { if (!now.startsWith(before ?? '')) pieces.value = null }, { flush: 'sync' })
</script>
