<template>
  <!-- One entry of a list: what it is, one line under it, a state or a time, something at the end.
       Rows sit in one card, divided by thin lines (not a card each). With `clickable` the whole row
       is a button and gets a soft ground on hover. -->
  <component
    :is="clickable ? 'button' : 'div'"
    :type="clickable ? 'button' : undefined"
    class="list-row"
    :class="{ 'list-row--link': clickable, 'list-row--lead': !!$slots.lead }"
    @click="clickable && emit('open')"
  >
    <span v-if="$slots.lead" class="list-row__lead"><slot name="lead" /></span>
    <span class="list-row__main">
      <span class="list-row__title"><slot name="title">{{ title }}</slot></span>
      <span v-if="sub || $slots.sub" class="list-row__sub"><slot name="sub">{{ sub }}</slot></span>
    </span>
    <span v-if="$slots.meta" class="list-row__meta"><slot name="meta" /></span>
    <span v-if="$slots.trail" class="list-row__trail"><slot name="trail" /></span>
  </component>
</template>

<script setup lang="ts">
withDefaults(defineProps<{ title?: string; sub?: string; clickable?: boolean }>(), {
  title: '', sub: '', clickable: false,
})
const emit = defineEmits<{ open: [] }>()
</script>

<style scoped>
.list-row {
  display: grid; grid-template-columns: minmax(0, 1fr) auto auto; align-items: center; gap: var(--nk-s-5);
  width: 100%; min-height: 64px; padding: 12px var(--nk-s-4); box-sizing: border-box; text-align: left;
  background: none; border: 0; border-radius: var(--nk-r-row); color: var(--nk-ink); font: inherit;
}
.list-row--lead { grid-template-columns: auto minmax(0, 1fr) auto auto; }
.list-row + .list-row { box-shadow: 0 -1px 0 var(--nk-line); }
.list-row--link { cursor: pointer; transition: background-color var(--nk-t-base) ease, transform var(--nk-t-fast) var(--nk-ease); }
.list-row--link:hover { background: var(--nk-primary-soft); }
.list-row--link:hover + .list-row { box-shadow: none; }
.list-row--link:active { transform: scale(.995); }
.list-row--link:focus-visible { outline: 2px solid var(--nk-primary); outline-offset: -2px; }
.list-row__lead { display: flex; align-items: center; }
.list-row__main { display: flex; flex-direction: column; min-width: 0; }
.list-row__title { font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.list-row__sub { margin-top: 3px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.list-row__meta { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
.list-row__trail { display: flex; align-items: center; justify-content: flex-end; gap: var(--nk-s-2); color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
@media (prefers-reduced-motion: reduce) { .list-row--link { transition: none; } }
</style>
