<template>
  <!-- Tabs over the parts of one thing (a drawer's sections, the two sides of a page). One line slides from the old
       tab to the new. -->
  <div ref="bar" class="section-tabs" role="tablist" :aria-label="label">
    <button
      v-for="(item, index) in items"
      :id="`${idPrefix}-tab-${item.id}`"
      :key="item.id"
      type="button"
      role="tab"
      class="section-tabs__tab"
      :class="{ 'is-current': item.id === modelValue }"
      :aria-selected="item.id === modelValue"
      :aria-controls="panelEach ? `${idPrefix}-panel-${item.id}` : `${idPrefix}-panel`"
      :tabindex="item.id === modelValue || (index === 0 && !known) ? 0 : -1"
      :data-tab="item.id"
      @click="choose(item.id)"
      @keydown="onKey($event)"
    >
      <span>{{ item.label }}</span>
      <span v-if="item.count" class="section-tabs__count">{{ item.count }}</span>
      <i v-if="item.mark" class="section-tabs__mark" role="img" :aria-label="item.mark" :title="item.mark" />
    </button>
    <span ref="ink" class="section-tabs__ink" aria-hidden="true" />
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

export interface SectionTab {
  id: string
  label: string
  count?: number
  /** Puts a small dot on it; this says what the dot means. */
  mark?: string
}

const props = defineProps<{
  items: readonly SectionTab[]
  /** Null while it is not known yet which one is looked at. */
  modelValue: string | null
  label: string
  idPrefix: string
  /** Each tab has a panel of its own (`<prefix>-panel-<id>`), not one for all of them (`<prefix>-panel`). */
  panelEach?: boolean
}>()
const emit = defineEmits<{ 'update:modelValue': [id: string] }>()
const bar = ref<HTMLElement | null>(null)
const ink = ref<HTMLElement | null>(null)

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
  const index = props.items.findIndex((item) => item.id === (event.currentTarget as HTMLElement).dataset.tab)
  const next = props.items[(index + step + props.items.length) % props.items.length]
  if (!next) return
  choose(next.id)
  void nextTick(() => bar.value?.querySelector<HTMLElement>(`[data-tab="${next.id}"]`)?.focus())
}

function placeInk(instant: boolean) {
  const line = ink.value
  const now = bar.value?.querySelector<HTMLElement>('.section-tabs__tab.is-current')
  if (!line) return
  line.classList.toggle('is-off', !now)
  if (!now) return
  if (instant) line.classList.add('is-instant')
  // As wide as its word, whatever room there is around it.
  const inset = parseFloat(getComputedStyle(now).paddingLeft) || 0
  line.style.width = `${Math.max(0, now.offsetWidth - inset * 2)}px`
  line.style.transform = `translateX(${now.offsetLeft + inset}px)`
  if (instant) {
    void line.offsetWidth
    line.classList.remove('is-instant')
  }
}

let resized: ResizeObserver | null = null
onMounted(() => {
  placeInk(true)
  if (typeof ResizeObserver === 'function' && bar.value) {
    resized = new ResizeObserver(() => placeInk(true))
    resized.observe(bar.value)
  }
})
onBeforeUnmount(() => resized?.disconnect())
// The first one known is underlined where it is: nothing slides in from the edge.
watch(() => props.modelValue, (_now, before) => { void nextTick(() => placeInk(before === null || reducedMotion())) })
watch(() => props.items.map((item) => `${item.id}:${item.label}:${item.count ?? ''}`).join('|'), () => {
  void nextTick(() => placeInk(true))
})
</script>

<style scoped>
.section-tabs {
  position: relative; display: flex; gap: var(--nk-s-1); min-width: 0;
  overflow-x: auto; overflow-y: hidden; scrollbar-width: none; box-shadow: inset 0 -1px 0 var(--nk-line);
}
.section-tabs__tab {
  position: relative; flex: none; display: inline-flex; align-items: center; gap: 6px; height: 42px; padding: 0 12px;
  border: 0; border-radius: var(--nk-r-row) var(--nk-r-row) 0 0; background: none; cursor: pointer;
  color: var(--nk-ink-2); font: 500 var(--nk-fs-sm) / 1 var(--nk-font); letter-spacing: calc(var(--nk-ls, 1) * .12em); white-space: nowrap;
  transition: color var(--nk-t-base), background-color var(--nk-t-base);
}
.section-tabs__tab:hover { color: var(--nk-ink); background: var(--nk-primary-soft); }
.section-tabs__tab.is-current { color: var(--nk-ink); }
.section-tabs__tab:focus-visible { outline: 2px solid var(--nk-primary); outline-offset: -2px; }
.section-tabs__mark { position: absolute; top: calc(50% - 13px); right: 4px; width: 6px; height: 6px; border-radius: 50%; background: var(--nk-primary); }
.section-tabs__count { color: var(--nk-ink-3); font: var(--nk-type-value); }
.section-tabs__ink {
  position: absolute; left: 0; bottom: 0; width: 0; height: 3px; border-radius: 3px 3px 0 0;
  background: var(--nk-primary); pointer-events: none;
  transition: transform var(--nk-t-base) var(--nk-ease), width var(--nk-t-base) var(--nk-ease);
}
.section-tabs__ink.is-off { opacity: 0; }
.section-tabs__ink.is-instant { transition: none; }
@media (prefers-reduced-motion: reduce) { .section-tabs__tab, .section-tabs__ink { transition: none; } }
</style>
