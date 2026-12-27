<template>
  <!-- Her, and one sentence: the same parts as NekoUI.createGuide draws. She is for the eye; what she says is read out. -->
  <aside class="nk-guide" data-nk-avatar="pngtuber" :data-nk-compact="compact ? '' : undefined">
    <div :key="whole" class="nk-bubble nk-guide__bubble nk-surface-enter" :data-nk-action="action ? '' : undefined" aria-live="polite" data-testid="her-word">
      <SaidText class="nk-guide__say" :text="say" />
      <button v-if="action" type="button" class="nk-btn nk-btn--primary nk-btn--sm nk-guide__action" data-testid="her-action" @click="emit('act')"><span>{{ action }}</span></button>
    </div>
    <span class="nk-guide__pet"><img :src="her" alt="" draggable="false" decoding="async"></span>
  </aside>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useMediaQuery } from '@vueuse/core'
import her from '@/assets/agency/yui-chibi.webp'
import SaidText from './SaidText.vue'
import { piecesOf } from '../strong'
import type { Said } from '../words'

/** `say`: with what matters most in it standing out (`Words.said`). `small`: a media query; where it holds there is no room for her, and only what she says stays. */
const props = withDefaults(defineProps<{ say: string | readonly Said[]; action?: string; small?: string }>(), { action: '', small: 'not all' })
const emit = defineEmits<{ act: [] }>()
const compact = useMediaQuery(() => props.small)
const whole = computed(() => piecesOf(props.say).map((piece) => piece.text).join(''))
</script>
