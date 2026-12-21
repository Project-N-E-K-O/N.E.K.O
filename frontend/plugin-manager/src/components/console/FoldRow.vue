<template>
  <!-- A row that opens: what it is, one line on it, and what it holds below. Rows sit together,
       divided by thin lines (no box each). A native `details`: the keys and reading come with it. -->
  <details class="fold-row" :open="open" @toggle="onToggle">
    <summary class="fold-row__head" :data-test="headTest">
      <span class="fold-row__titles">
        <span class="fold-row__title"><slot name="title">{{ title }}</slot></span>
        <span v-if="hint || $slots.hint" class="fold-row__hint"><slot name="hint">{{ hint }}</slot></span>
      </span>
      <span v-if="$slots.meta" class="fold-row__meta"><slot name="meta" /></span>
      <NekoIcon :icon="iconChevDown" class="fold-row__arrow" />
    </summary>
    <div class="fold-row__body"><slot /></div>
  </details>
</template>

<script setup lang="ts">
import { iconChevDown } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'

withDefaults(defineProps<{ title?: string; hint?: string; headTest?: string }>(), {
  title: '', hint: '', headTest: undefined,
})
const open = defineModel<boolean>('open', { default: false })

function onToggle(event: Event) {
  const next = (event.target as HTMLDetailsElement).open
  if (next !== open.value) open.value = next
}
</script>

<style scoped>
.fold-row + .fold-row { border-top: 1px solid var(--nk-line); }
.fold-row__head {
  display: flex; align-items: center; gap: var(--nk-s-4); min-height: 60px; padding: 10px 0; box-sizing: border-box;
  cursor: pointer; list-style: none; color: var(--nk-ink); border-radius: var(--nk-r-row);
}
.fold-row__head::-webkit-details-marker { display: none; }
.fold-row__head:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 2px; }
.fold-row__titles { display: flex; flex-direction: column; gap: 3px; min-width: 0; flex: 1; }
.fold-row__title { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 8px; font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); transition: color var(--nk-t-base) var(--nk-ease); }
.fold-row__hint { color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.fold-row__head:hover .fold-row__title { color: var(--nk-primary-ink); }
.fold-row__meta { flex: none; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.fold-row__arrow { flex: none; width: 18px; height: 18px; color: var(--nk-ink-3); transition: transform var(--nk-t-base) var(--nk-ease); }
.fold-row[open] > .fold-row__head > .fold-row__arrow { transform: rotate(180deg); }
.fold-row__body { padding-bottom: var(--nk-s-5); }

/* Opens and closes smoothly where the browser can animate it; at once where it cannot. */
@supports selector(::details-content) {
  .fold-row { interpolate-size: allow-keywords; }
  .fold-row::details-content {
    block-size: 0; overflow: clip; opacity: 0;
    transition: block-size var(--nk-t-base) var(--nk-ease), opacity var(--nk-t-base) var(--nk-ease), content-visibility var(--nk-t-base) allow-discrete;
  }
  .fold-row[open]::details-content { block-size: auto; opacity: 1; }
}
@media (prefers-reduced-motion: reduce) {
  .fold-row__arrow, .fold-row__title { transition: none; }
  .fold-row::details-content { transition: none; }
}
</style>
