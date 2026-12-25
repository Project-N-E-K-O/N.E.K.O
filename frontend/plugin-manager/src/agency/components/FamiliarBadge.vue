<template>
  <!-- For the eye only: its name and how it is doing are said in words beside it. -->
  <span class="nk-fam" :class="[size && `nk-fam--${size}`, moves && `is-${pose}`]" :style="moves ? { '--at': at } : undefined" aria-hidden="true">
    <span class="nk-fam__plate"><img :src="picture" alt="" draggable="false" decoding="async"></span>
    <KindTag :kind="runtime" />
    <span v-if="mark" class="nk-fam__mark" :class="{ 'nk-fam__mark--bad': mark === 'failed' }" :data-mark="mark">
      <NekoIcon :icon="mark === 'failed' ? iconExclaim : iconQuestion" class="nk-icon--bold" />
    </span>
  </span>
</template>

<script setup lang="ts">
import { computed, useId } from 'vue'
import { iconExclaim, iconQuestion } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import KindTag from './KindTag.vue'
import { spriteOf } from '../sprites'
import type { Pose } from '../sessions/status'

/** A familiar's head on its round plate: what it wears tells what it does, how it stands how it is doing. */
const props = withDefaults(defineProps<{
  avatar: string
  preset: string
  runtime: string
  pose: Pose
  /** Above its head: it waits for the user, or something went wrong. */
  mark?: 'waiting' | 'failed' | null
  size?: 'sm' | 'lg' | null
  /** One asleep breathes, and one at work bobs. Only in the list of sessions: heads elsewhere stand still. */
  moves?: boolean
}>(), { mark: null, size: null, moves: false })
const picture = computed(() => spriteOf(props.avatar, props.preset, props.pose))
// Each starts at a moment of its own: a dozen in one list never go in step.
const at = `${(-(Array.from(useId()).reduce((sum, char) => sum + char.charCodeAt(0), 0) * 1.37) % 4.8).toFixed(2)}s`
</script>

<style scoped>
.is-sleeping > .nk-fam__plate > img, .is-working > .nk-fam__plate > img { transform-origin: 50% 84%; animation: head-sleep 4.8s ease-in-out var(--at) infinite; }
.is-working > .nk-fam__plate > img { animation-name: head-work; animation-duration: 2.6s; }
@keyframes head-sleep { 0%, 100% { transform: scale(1.022, .955); } 42%, 50% { transform: scale(.988, 1.045); } }
@keyframes head-work { 0%, 100% { transform: none; } 30% { transform: rotate(-2.4deg); } 65% { transform: translateY(2.5%) scaleY(.97); } }
@media (prefers-reduced-motion: reduce) { .nk-fam__plate > img { animation: none !important; } }
</style>
