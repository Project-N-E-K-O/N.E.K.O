<template>
  <!-- What a card keeps folded: a head with its name and a line on what is inside, opened by a click.
       Folds one after another are divided by a thin line. -->
  <div class="fold" :data-open="open">
    <button type="button" class="fold__head" :aria-expanded="open" :aria-controls="bodyId" data-fold-head @click="toggle">
      <span class="fold__title">{{ title }}</span>
      <span v-if="hint" class="fold__hint">{{ hint }}</span>
      <span class="fold__arrow" aria-hidden="true" />
    </button>
    <div :id="bodyId" class="fold__body" :inert="!open" :aria-hidden="!open">
      <div class="fold__inner"><slot /></div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, useId, watch } from 'vue'

const props = withDefaults(defineProps<{
  title: string
  hint?: string
  startOpen?: boolean
}>(), { hint: '', startOpen: false })
const emit = defineEmits<{ open: [] }>()

const open = ref(props.startOpen)
const bodyId = useId()
function toggle() {
  open.value = !open.value
}
watch(open, (now) => { if (now) emit('open') })
// A fold with something to look at (it starts open once that is known) opens by itself, and is never shut by itself.
watch(() => props.startOpen, (now) => { if (now) open.value = true })
</script>

<style scoped>
.fold { box-shadow: 0 -1px 0 var(--nk-line); }
.fold__head {
  display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 2px 18px; box-sizing: border-box;
  width: 100%; min-height: 60px; margin: 0; padding: 11px 0; border: 0; border-radius: var(--nk-r-row); background: none;
  color: var(--nk-ink); text-align: left; cursor: pointer; transition: background-color var(--nk-t-fast) ease;
}
.fold__title { grid-column: 1; font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); transition: color var(--nk-t-base) ease; }
.fold__hint { grid-column: 1; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.fold__arrow {
  grid-column: 2; grid-row: 1 / span 2; width: 14px; height: 14px; background: currentColor; color: var(--nk-ink-2); opacity: .7;
  -webkit-mask: var(--nk-caret-mask) center / contain no-repeat; mask: var(--nk-caret-mask) center / contain no-repeat;
  transition: transform var(--nk-t-base) var(--nk-ease), color var(--nk-t-base) ease, opacity var(--nk-t-base) ease;
}
.fold__head:not(:has(> .fold__hint)) > .fold__title { grid-row: 1 / span 2; }
.fold[data-open="true"] > .fold__head > .fold__arrow { transform: rotate(180deg); }
.fold__head:hover > .fold__title { color: var(--nk-hover-ink, var(--nk-primary-ink)); }
.fold__head:hover > .fold__arrow { color: var(--nk-hover-ink, var(--nk-primary-ink)); opacity: 1; }
.fold__head:active { background: var(--nk-primary-soft); }
.fold__head:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: -2px; }

/* Opens to its own height. Side room for the rings around the controls inside, which the fold would cut. */
.fold__body { display: grid; grid-template-rows: 0fr; visibility: hidden; transition: grid-template-rows var(--nk-t-base) var(--nk-ease), visibility 0s var(--nk-t-base); }
.fold[data-open="true"] > .fold__body { grid-template-rows: 1fr; visibility: visible; transition: grid-template-rows var(--nk-t-base) var(--nk-ease), visibility 0s; }
.fold__inner { min-height: 0; overflow: hidden; margin-inline-end: -6px; padding-inline: var(--nk-s-4) 6px; }
.fold__inner::after { content: ""; display: block; height: var(--nk-s-4); }
@media (prefers-reduced-motion: reduce) { .fold__head, .fold__title, .fold__arrow, .fold__body, .fold[data-open="true"] > .fold__body { transition: none; } }
</style>
