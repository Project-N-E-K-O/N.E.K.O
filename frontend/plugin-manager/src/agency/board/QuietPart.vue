<template>
  <!-- A part of the overview in one quiet line; what is in it opens under the line. -->
  <section class="quiet">
    <button type="button" class="quiet__head" :aria-expanded="open" @click="open = !open">
      <span class="quiet__mark"><NekoIcon :icon="icon" class="quiet__icon" /><NekoIcon :icon="iconChevRight" class="quiet__chev" /></span>
      <span class="quiet__name">{{ title }}</span>
      <span class="quiet__said" :data-tone="tone === 'plain' ? undefined : tone"><i v-if="tone !== 'plain'" class="quiet__dot" />{{ said }}</span>
    </button>
    <FoldBox :open="open"><div class="quiet__body"><slot /></div></FoldBox>
  </section>
</template>

<script setup lang="ts">
import { iconChevRight } from 'virtual:neko-icons'
import type { NekoIconDef } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import FoldBox from '../components/FoldBox.vue'

/** `said`: the shortest there is to say of it. `tone`: whether the user is to look at it. Only then is there any color. */
withDefaults(defineProps<{ icon: NekoIconDef; title: string; said: string; tone?: 'plain' | 'new' | 'warn' }>(), { tone: 'plain' })
const open = defineModel<boolean>('open', { default: false })
</script>

<style scoped>
.quiet { --quiet-ok: color-mix(in oklab, var(--nk-ok) 60%, var(--nk-ink-2)); --quiet-danger: color-mix(in oklab, var(--nk-danger) 60%, var(--nk-ink-2)); }
.quiet__head { display: flex; align-items: center; gap: 10px; width: 100%; min-height: 34px; padding: 0 18px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; text-align: start; color: var(--nk-ink-2); transition: background var(--nk-t-fast) var(--nk-ease); }
.quiet__head:hover { background: var(--nk-primary-soft); }
.quiet__mark { display: grid; flex: none; width: 16px; height: 16px; }
.quiet__mark > .nk-icon { grid-area: 1 / 1; width: 16px; height: 16px; transition: opacity var(--nk-t-fast) var(--nk-ease), rotate var(--nk-t-base) var(--nk-ease); }
.quiet__chev { opacity: 0; scale: .85; }
/* That it opens shows where it is pointed at, and as long as it is open. */
.quiet__head:is(:hover, :focus-visible, [aria-expanded="true"]) .quiet__icon { opacity: 0; }
.quiet__head:is(:hover, :focus-visible, [aria-expanded="true"]) .quiet__chev { opacity: 1; }
.quiet__head[aria-expanded="true"] .quiet__chev { rotate: 90deg; }
.quiet__name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.quiet__said { display: inline-flex; flex: none; align-items: center; gap: 7px; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); font-variant-numeric: tabular-nums; }
.quiet__said[data-tone="warn"] { color: var(--nk-warn); }
.quiet__dot { width: 7px; height: 7px; border-radius: 50%; background: var(--nk-primary); }
[data-tone="warn"] > .quiet__dot { background: var(--nk-boost); }
/* What opens is as quiet as its line: the second ink, and the two colors of added and removed toned down. */
.quiet__body { --nk-ink: var(--nk-ink-2); --nk-ok: var(--quiet-ok); --nk-danger: var(--quiet-danger); padding: 4px 18px 14px 44px; }
@media (prefers-reduced-motion: reduce) { .quiet__head, .quiet__mark > .nk-icon { transition: none; } }
</style>
