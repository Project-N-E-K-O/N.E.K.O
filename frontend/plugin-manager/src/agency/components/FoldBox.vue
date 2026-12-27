<template>
  <!-- Opens and closes by its height; what is in it is drawn only while some of it can be seen. -->
  <div class="fold" :class="{ 'is-open': wide }" :inert="!open || undefined" @transitionend="settled">
    <div class="fold__in"><slot v-if="drawn" /></div>
  </div>
</template>

<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { motionSuppressed } from '@/motion/runtime'

const props = defineProps<{ open: boolean }>()
const drawn = ref(props.open)
const wide = ref(props.open)
let late: ReturnType<typeof setTimeout> | null = null
function settled(event?: TransitionEvent) {
  if (event && (event.target !== event.currentTarget || event.propertyName !== 'grid-template-rows')) return
  if (late) clearTimeout(late)
  late = null
  if (!props.open) drawn.value = false
}
watch(() => props.open, async (open) => {
  if (late) clearTimeout(late)
  if (open) {
    drawn.value = true
    await nextTick()
    // Drawn closed for one frame, so that it has something to open from.
    if (!motionSuppressed()) await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()))
    if (props.open) wide.value = true
    return
  }
  wide.value = false
  if (motionSuppressed()) settled()
  // Hidden meanwhile, it never says that it is done.
  else late = setTimeout(() => settled(), 700)
})
onBeforeUnmount(() => { if (late) clearTimeout(late) })
</script>

<style scoped>
.fold { display: grid; grid-template-rows: 0fr; opacity: 0; transition: grid-template-rows var(--nk-t-base) var(--nk-ease), opacity var(--nk-t-fast) var(--nk-ease); }
.fold.is-open { grid-template-rows: 1fr; opacity: 1; }
.fold__in { min-width: 0; min-height: 0; overflow: hidden; }
@media (prefers-reduced-motion: reduce) { .fold { transition: none; } }
</style>
