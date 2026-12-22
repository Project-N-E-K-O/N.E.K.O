<template>
  <!-- For the eye only: its name and how it is doing are said in words beside it. -->
  <span class="nk-fam" :class="size && `nk-fam--${size}`" aria-hidden="true">
    <span class="nk-fam__plate"><img :src="picture" alt="" draggable="false" decoding="async"></span>
    <KindTag :kind="runtime" />
    <span v-if="mark" class="nk-fam__mark" :class="{ 'nk-fam__mark--bad': mark === 'failed' }" :data-mark="mark">
      <NekoIcon :icon="mark === 'failed' ? iconExclaim : iconQuestion" class="nk-icon--bold" />
    </span>
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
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
}>(), { mark: null, size: null })
const picture = computed(() => spriteOf(props.avatar, props.preset, props.pose))
</script>
