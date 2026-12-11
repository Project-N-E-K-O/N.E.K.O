<template>
  <span
    class="figure placeholder"
    :class="{
      lead: leader,
      'figure--lead': leader,
      ghost: look === 'unborn',
      working: ['working', 'landing', 'resolving'].includes(look) && !dragging,
      lifted: dragging,
    }"
    :data-avatar="avatar"
    :style="size ? { width: `${size}px`, height: `${size}px` } : undefined"
    data-fallback="formal"
    aria-hidden="true"
  >
    <img v-if="!failed" :src="fallback" alt="" :draggable="false" @error="failed = true" />
    <span v-else class="silhouette">··</span>
  </span>
</template>
<script setup lang="ts">
import { ref } from 'vue'
import fallback from '@/assets/familiars/formal/fallback.png'
import type { CatLook } from '../activity'
defineProps<{ avatar: string; look: CatLook; leader: boolean; dragging?: boolean; size?: number }>()
const failed = ref(false)
</script>
<style scoped>
.figure {
  display: block;
  position: relative;
  width: 42px;
  height: 42px;
  margin: 0 auto;
  pointer-events: none;
}
.lead {
  width: 54px;
  height: 54px;
}
img {
  display: block;
  width: 100%;
  height: 100%;
}
.ghost {
  opacity: 0.55;
}
.working {
  animation: fallback-work 2s ease-in-out infinite;
}
.lifted {
  transform: translateY(-8%) scale(0.94, 1.12);
}
.silhouette {
  position: absolute;
  inset: 28% 12% 6%;
  border-radius: 45%;
  background: var(--nk-surface-solid);
  border: 1px solid var(--nk-line);
  color: var(--nk-ink-2);
  text-align: center;
}
@keyframes fallback-work {
  0%,
  100% {
    transform: none;
  }
  45% {
    transform: translateY(-1px);
  }
}
@media (prefers-reduced-motion: reduce) {
  .working {
    animation: none;
  }
}
</style>
