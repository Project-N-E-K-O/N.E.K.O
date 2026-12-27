<template>
  <!-- A part of the overview in one quiet line. Opened, it is a card like the one above it. -->
  <section class="quiet" :class="{ 'is-open': open }">
    <button type="button" class="quiet__head" :aria-expanded="open" @click="open = !open">
      <NekoIcon :icon="icon" class="quiet__icon" />
      <span class="quiet__name">{{ title }}</span>
      <span class="quiet__side">
        <slot v-if="open" name="side" /><span v-if="!open || !$slots.side" class="quiet__said" :data-tone="tone === 'plain' ? undefined : tone"><i v-if="tone === 'new'" class="quiet__dot" />{{ said }}</span>
        <NekoIcon :icon="iconChevRight" class="quiet__chev" />
      </span>
    </button>
    <FoldBox :open="open"><div class="quiet__body"><slot /></div></FoldBox>
  </section>
</template>

<script setup lang="ts">
import { iconChevRight } from 'virtual:neko-icons'
import type { NekoIconDef } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import FoldBox from '../components/FoldBox.vue'

/** `said`: the shortest there is to say of it. `tone`: whether the user is to look at it. Closed, only then is there any color. */
withDefaults(defineProps<{ icon: NekoIconDef; title: string; said: string; tone?: 'plain' | 'new' | 'warn' }>(), { tone: 'plain' })
const open = defineModel<boolean>('open', { default: false })
</script>

<style scoped>
.quiet { position: relative; isolation: isolate; transition: margin var(--nk-t-base) var(--nk-ease); }
.quiet::before { content: ""; position: absolute; inset: 0; z-index: -1; border-radius: var(--nk-r-card); background: var(--nk-card); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow); opacity: 0; pointer-events: none; transition: opacity var(--nk-t-base) var(--nk-ease); }
.quiet.is-open { margin-block: 7px; }
.quiet.is-open:first-child { margin-top: 0; }
.quiet.is-open:last-child { margin-bottom: 0; }
.quiet.is-open::before { opacity: 1; }
.quiet__head { display: flex; align-items: center; gap: 10px; width: 100%; min-height: 34px; padding: 0 18px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; text-align: start; color: var(--nk-ink-2); transition: background var(--nk-t-fast) var(--nk-ease), padding var(--nk-t-base) var(--nk-ease); }
.quiet__head:hover { background: var(--nk-primary-soft); }
.quiet__icon { flex: none; width: 16px; height: 16px; transition: margin var(--nk-t-base) var(--nk-ease), opacity var(--nk-t-fast) var(--nk-ease); }
.quiet__name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.quiet__side { display: inline-flex; flex: none; align-items: center; gap: 8px; }
.quiet__said { display: inline-flex; align-items: center; gap: 7px; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); font-variant-numeric: tabular-nums; }
.quiet__said[data-tone="warn"] { color: var(--nk-warn); }
.quiet__dot { width: 7px; height: 7px; border-radius: 50%; background: var(--nk-primary); }
/* That it opens shows where it is pointed at, and as long as it is open. Its place is kept: what stands before it does not move. */
.quiet__chev { width: 13px; height: 13px; stroke-width: 2; color: var(--nk-ink-3); opacity: 0; transition: opacity var(--nk-t-fast) var(--nk-ease), rotate var(--nk-t-base) var(--nk-ease); }
.quiet__head:is(:hover, :focus-visible, [aria-expanded="true"]) .quiet__chev { opacity: 1; }
.is-open .quiet__chev { rotate: 90deg; }
.is-open .quiet__head { padding-block: 10px 6px; border-radius: var(--nk-r-card); }
.is-open .quiet__icon { margin-inline-start: -26px; opacity: 0; }
.is-open .quiet__name { color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.is-open .quiet__said { font: var(--nk-type-value); letter-spacing: 0; }
.quiet__body { padding: 0 18px 16px; }
@media (prefers-reduced-motion: reduce) { .quiet, .quiet::before, .quiet__head, .quiet__icon, .quiet__chev { transition: none; } }
</style>
