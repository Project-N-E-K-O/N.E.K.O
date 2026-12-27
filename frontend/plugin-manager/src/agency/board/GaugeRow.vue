<template>
  <!-- How much of something is used up; where it comes back after a while, also where an even pace would stand now. -->
  <div class="gauge">
    <p class="gauge__line"><span class="gauge__name" @pointerenter="titleWhenCut">{{ label }}</span><span class="gauge__value"><strong>{{ value }}</strong><template v-if="beside">{{ beside }}</template></span></p>
    <span class="nk-gauge" :data-tone="tone === 'plain' ? undefined : tone" :style="style" role="img" :aria-label="`${label} ${value}${beside}`">
      <i class="nk-gauge__fill" /><i v-if="pace !== null" class="nk-gauge__pace" />
    </span>
    <p v-if="said" class="gauge__said">{{ said }}</p>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { titleWhenCut } from '@/utils/cutTitle'
import { toneOf } from './numbers'

const props = withDefaults(defineProps<{ label: string; value: string; beside?: string; share: number; pace?: number | null; said?: string; /** It is running out, whatever the share is. */ nearly?: boolean }>(), { beside: '', pace: null, said: '', nearly: false })
const tone = computed(() => (props.nearly && toneOf(props.share) === 'plain' ? 'high' : toneOf(props.share)))
const style = computed(() => ({
  '--p': `${Math.min(100, props.share * 100)}%`, '--p-inv': String(props.share > 0.005 ? 1 / Math.min(1, props.share) : 200),
  ...(props.pace !== null && { '--pace': `${props.pace * 100}%` }),
}))
</script>

<style scoped>
.gauge { display: grid; row-gap: 8px; min-width: 0; }
.gauge p { margin: 0; }
.gauge__line { display: flex; align-items: baseline; gap: 12px; min-width: 0; }
.gauge__name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.gauge__value { flex: none; color: var(--nk-ink-2); font: var(--nk-type-value); letter-spacing: 0; }
.gauge__value strong { color: var(--nk-ink); font-weight: 500; }
.gauge__said { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
