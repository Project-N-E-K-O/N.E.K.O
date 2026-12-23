<template>
  <!-- One whole in its parts: the bar, and under it in the same order what each part is, how much, and its share. -->
  <div class="parts" :data-hot="hot ?? undefined">
    <div class="nk-split" aria-hidden="true">
      <i v-for="part in drawn" :key="part.key" class="nk-split__part" :class="[`nk-split__part--${part.color}`, { 'is-dim': hot && hot !== part.key }]" :style="{ '--part': part.amount ?? 0 }" @pointerenter="hot = part.key" @pointerleave="hot = null" />
    </div>
    <dl class="parts__rows">
      <div v-for="part in parts" :key="part.key" :class="{ 'is-dim': hot && hot !== part.key }" :data-part="part.key" @pointerenter="hot = part.key" @pointerleave="hot = null">
        <dt><i class="nk-swatch" :class="`nk-split__part--${part.color}`" /><span :title="part.label">{{ part.label }}</span></dt>
        <dd>{{ part.amount === null ? '' : words(part.amount) }}</dd>
        <dd>{{ part.amount === null || !whole ? '' : shareWords(shareOf(part.amount, whole), locale) }}</dd>
      </div>
    </dl>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { amountWords, shareOf, shareWords } from './numbers'

export interface Part { key: string; label: string; color: 'main' | '1' | '2' | '3' | '5' | 'free' | 'kept'; amount: number | null }
/** `amount` null: not read yet, its place is kept. `say`: amounts that are not counted as the models count. */
const props = defineProps<{ parts: readonly Part[]; say?: (amount: number) => string }>()
const { locale } = useI18n()
const hot = ref<string | null>(null)
const drawn = computed(() => props.parts.filter((part) => part.amount))
const whole = computed(() => props.parts.reduce((sum, part) => sum + (part.amount ?? 0), 0))
const words = (amount: number) => props.say?.(amount) ?? amountWords(amount, locale.value)
</script>

<style scoped>
.parts__rows { display: grid; row-gap: 6px; margin: 14px 0 0; }
.parts__rows > div { display: grid; grid-template-columns: minmax(0, 1fr) auto 4em; align-items: center; column-gap: 8px; min-height: 22px; transition: opacity var(--nk-t-fast) var(--nk-ease); }
dt { display: flex; align-items: center; gap: 12px; min-width: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
dt > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
dd { margin: 0; text-align: end; color: var(--nk-ink); font: var(--nk-type-value); font-variant-numeric: tabular-nums; letter-spacing: 0; }
dd:first-of-type { color: var(--nk-ink-2); }
.nk-split__part { transition: opacity var(--nk-t-fast) var(--nk-ease); }
.is-dim { opacity: .4; }
@media (prefers-reduced-motion: reduce) { .parts__rows > div, .nk-split__part { transition: none; } }
</style>
