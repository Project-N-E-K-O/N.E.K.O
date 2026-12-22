<template>
  <!-- One object of a batch shown side by side (an installed plugin, a plugin of the market).
       The whole card opens it: its name is the link, stretched over the card, so the controls
       in its foot stay real buttons of their own. Pointing anywhere on it scrolls what is cut off
       by an ellipsis in it (data-nk-hover-row, neko-ui.js). -->
  <article class="nk-card console-card" :class="{ 'console-card--busy': busy }" data-nk-hover-row @contextmenu="emit('contextmenu', $event)">
    <div v-if="$slots.corner" class="console-card__corner" aria-hidden="true"><slot name="corner" /></div>
    <h3 class="console-card__name" :class="{ 'console-card__name--latin': LATIN.test(title) }" :title="title">
      <router-link v-if="to" :to="to" class="console-card__open" :aria-label="openLabel" data-card-open>{{ title }}</router-link>
      <button v-else type="button" class="console-card__open" :aria-label="openLabel" data-card-open @click="emit('open')">{{ title }}</button>
    </h3>
    <div v-if="$slots.meta" class="console-card__meta"><slot name="meta" /></div>
    <p v-if="desc" class="console-card__desc">{{ desc }}</p>
    <div v-if="$slots.below" class="console-card__below"><slot name="below" /></div>
    <div class="console-card__foot">
      <slot name="foot" />
    </div>
  </article>
</template>

<script setup lang="ts">
import type { RouteLocationRaw } from 'vue-router'

withDefaults(defineProps<{
  title: string
  /** One line on what it is; left out (no line at all) when there is none. */
  desc?: string
  /** Where the card leads; without it the card emits `open`. */
  to?: RouteLocationRaw
  /** What a screen reader says for the card's link, e.g. "Mail, details". */
  openLabel?: string
  /** Something is under way on it (an install): the card does not lift on hover. */
  busy?: boolean
}>(), { desc: '', to: undefined, openLabel: undefined, busy: false })

const emit = defineEmits<{ open: []; contextmenu: [event: MouseEvent] }>()
/** Names with Latin letters get a tighter tracking than the card title's wide CJK one. */
const LATIN = /[A-Za-z]/
</script>

<style scoped>
/* The card is its own stack: the corner art sits under the words (z -1), the stretched link
   over them (z 0), the controls over the link (z 1). */
.console-card {
  position: relative; display: flex; flex-direction: column; min-width: 0; min-height: 176px; box-sizing: border-box;
  padding: var(--nk-s-5) var(--nk-s-6) var(--nk-s-4);
  overflow: hidden; isolation: isolate;
  outline: var(--nk-stroke, 1px) solid transparent; outline-offset: calc(-1 * var(--nk-stroke, 1px));
  transition: outline-color var(--nk-t-base) ease, filter var(--nk-t-base) ease, transform var(--nk-t-fast) var(--nk-ease);
}
.console-card__corner { position: absolute; inset: 0; z-index: -1; pointer-events: none; }
.console-card:hover:not(.console-card--busy) { outline-color: var(--nk-primary); filter: var(--nk-hover); }
.console-card:has(.console-card__open:active):not(.console-card--busy) { transform: scale(var(--nk-press)); }
/* A card's own outline is not cut by its own overflow: the ring shows around the clipped corner art. */
.console-card:has(.console-card__open:focus-visible) { outline: 2px solid var(--nk-primary-ink); outline-offset: 3px; }

.console-card__name {
  margin: 0; max-width: calc(100% - 56px); min-width: 0; color: var(--nk-ink);
  /* A long name wraps instead of being cut: the name is what tells the cards apart. */
  font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); line-height: 1.4;
  overflow-wrap: anywhere;
}
.console-card__name--latin { letter-spacing: calc(var(--nk-ls, 1) * .05em); }
.console-card__open { all: unset; cursor: pointer; color: inherit; font: inherit; letter-spacing: inherit; }
.console-card__open::after { content: ""; position: absolute; inset: 0; z-index: 0; border-radius: inherit; }
.console-card__open:focus-visible { outline: none; }

.console-card__meta {
  display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 6px; margin-top: 6px; min-width: 0;
  color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track);
}
.console-card__desc {
  margin: var(--nk-s-2) 0 0; max-width: calc(100% - 28px); color: var(--nk-ink-2);
  font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); line-height: 1.7;
  text-wrap: pretty; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
}
.console-card__below { margin-top: var(--nk-s-3); }
.console-card__foot { display: flex; align-items: center; gap: var(--nk-s-3); margin-top: auto; padding-top: var(--nk-s-4); min-height: 32px; }
/* Everything clickable sits above the stretched link. */
.console-card__foot > *,
.console-card__meta :is(a, button),
.console-card__below > * { position: relative; z-index: 1; }

@media (prefers-reduced-motion: reduce) { .console-card { transition: none; } }
</style>
