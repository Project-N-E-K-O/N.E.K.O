<template>
  <!-- Her, and one sentence: the same parts as NekoUI.createGuide draws. She is for the eye; what she says is read out. -->
  <aside class="nk-guide" data-nk-avatar="pngtuber" :data-nk-compact="compact ? '' : undefined">
    <div :key="whole" class="nk-bubble nk-guide__bubble nk-surface-enter" :data-nk-action="action ? '' : undefined" aria-live="polite" data-testid="her-word">
      <span class="nk-guide__say"><template v-for="(piece, at) in pieces" :key="at"><strong v-if="piece.strong">{{ piece.text }}</strong><template v-else>{{ piece.text }}</template></template></span>
      <button v-if="action" type="button" class="nk-btn nk-btn--primary nk-btn--sm nk-guide__action" data-testid="her-action" @click="emit('act')"><span>{{ action }}</span></button>
    </div>
    <span class="nk-guide__pet"><img :src="her" alt="" draggable="false" decoding="async"></span>
  </aside>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useMediaQuery } from '@vueuse/core'
import her from '@/assets/agency/yui-chibi.webp'
import type { Said } from '../words'

/** `say`: with what matters most in it standing out (`Words.said`). `small`: a media query; where it holds there is no room for her, and only what she says stays. */
const props = withDefaults(defineProps<{ say: string | readonly Said[]; action?: string; small?: string }>(), { action: '', small: 'not all' })
const emit = defineEmits<{ act: [] }>()
const compact = useMediaQuery(() => props.small)
const pieces = computed<readonly Said[]>(() => (typeof props.say === 'string' ? [{ text: props.say, strong: false }] : props.say))
const whole = computed(() => pieces.value.map((piece) => piece.text).join(''))
</script>

<style scoped>
/* Bold, as the owner asked for in what she says: at 500 it cannot be told from the rest, and the font of her voice has one weight. */
.nk-guide__say strong { font-weight: 600; }
</style>
