<template>
  <!-- Two or three ways of looking at one thing, side by side in a small capsule: the light slides
       from one to the next. -->
  <div ref="bar" class="segment" role="tablist" :aria-label="label">
    <span ref="light" class="segment__light" aria-hidden="true" />
    <button
      v-for="(item, index) in items"
      :id="`${idPrefix}-tab-${item.id}`"
      :key="item.id"
      type="button"
      role="tab"
      class="segment__item"
      :class="{ 'is-current': item.id === modelValue }"
      :aria-selected="item.id === modelValue"
      :aria-controls="`${idPrefix}-panel-${item.id}`"
      :tabindex="item.id === modelValue || (index === 0 && !known) ? 0 : -1"
      :data-segment="item.id"
      @click="choose(item.id)"
      @keydown="onKey"
    >
      <span class="segment__label">{{ item.label }}</span>
      <i v-if="item.mark" class="segment__mark" role="img" :aria-label="item.mark" :title="item.mark" />
    </button>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

export interface SegmentItem {
  id: string
  label: string
  /** Puts a small dot on it; this says what the dot means. */
  mark?: string
}

const props = defineProps<{ items: readonly SegmentItem[]; modelValue: string | null; label: string; idPrefix: string }>()
const emit = defineEmits<{ 'update:modelValue': [id: string] }>()
const bar = ref<HTMLElement | null>(null)
const light = ref<HTMLElement | null>(null)
const known = computed(() => props.items.some((item) => item.id === props.modelValue))

const reducedMotion = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true

function choose(id: string) {
  if (id !== props.modelValue) emit('update:modelValue', id)
}

function onKey(event: KeyboardEvent) {
  const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0
  if (!step) return
  event.preventDefault()
  // From the one the key was pressed on: while it is not known which is looked at, that is not the current one.
  const from = (event.currentTarget as HTMLElement).dataset.segment
  const index = props.items.findIndex((item) => item.id === from)
  const next = props.items[(index + step + props.items.length) % props.items.length]
  if (!next) return
  choose(next.id)
  bar.value?.querySelector<HTMLElement>(`[data-segment="${next.id}"]`)?.focus()
}

function placeLight(instant: boolean) {
  const spot = light.value
  if (!spot) return
  const now = bar.value?.querySelector<HTMLElement>('.segment__item.is-current')
  spot.classList.toggle('is-off', !now)
  if (!now) return
  if (instant) spot.classList.add('is-instant')
  spot.style.width = `${now.offsetWidth}px`
  spot.style.transform = `translateX(${now.offsetLeft}px)`
  if (instant) {
    void spot.offsetWidth
    spot.classList.remove('is-instant')
  }
}

let resized: ResizeObserver | null = null
onMounted(() => {
  placeLight(true)
  if (typeof ResizeObserver === 'function' && bar.value) {
    resized = new ResizeObserver(() => placeLight(true))
    resized.observe(bar.value)
  }
})
onBeforeUnmount(() => resized?.disconnect())
// The first choice known lights up where it is: nothing slides in from the edge.
watch(() => props.modelValue, (_now, before) => { void nextTick(() => placeLight(before === null || reducedMotion())) })
watch(() => props.items.map((item) => `${item.id}:${item.label}`).join('|'), () => { void nextTick(() => placeLight(true)) })
</script>

<style scoped>
.segment {
  position: relative; display: inline-flex; flex: none; gap: 2px; padding: 3px; box-sizing: border-box;
  border: var(--nk-stroke) solid var(--nk-line); border-radius: var(--nk-r-pill); background: var(--nk-surface-sunken);
}
.segment__item {
  position: relative; display: inline-flex; align-items: center; height: 28px; margin: 0; padding: 0 14px; border: 0; border-radius: var(--nk-r-pill);
  background: none; cursor: pointer; white-space: nowrap; color: var(--nk-ink-2); transition: color var(--nk-t-base) var(--nk-ease), background-color var(--nk-t-base) var(--nk-ease);
  /* The indent makes up for the tracking after the last letter: the word sits in the middle. */
  font: 500 var(--nk-fs-sm) / 1 var(--nk-font); letter-spacing: calc(var(--nk-ls, 1) * .12em); text-indent: calc(var(--nk-ls, 1) * .12em);
}
.segment__item:not(.is-current):hover { color: var(--nk-ink); background: var(--nk-primary-soft); }
.segment__item.is-current { color: var(--nk-on-lit); cursor: default; }
.segment__item:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 2px; }
.segment__mark { position: absolute; top: 4px; right: 5px; width: 6px; height: 6px; border-radius: 50%; background: var(--nk-primary); }
.segment__item.is-current .segment__mark { background: currentColor; }
.segment__light {
  position: absolute; left: 0; top: 3px; bottom: 3px; width: 0; border-radius: var(--nk-r-pill); background: var(--nk-lit); box-shadow: var(--nk-lit-glow); pointer-events: none;
  transition: transform var(--nk-t-base) var(--nk-ease), width var(--nk-t-base) var(--nk-ease), opacity var(--nk-t-base) var(--nk-ease);
}
.segment__light.is-off { opacity: 0; }
.segment__light.is-instant { transition: none; }
@media (prefers-reduced-motion: reduce) { .segment__item, .segment__light { transition: none; } }
</style>
